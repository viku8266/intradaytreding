"""Config, state, risk rules and the paper broker.

Used by both the MCP server (paper_server.py) and the PreToolUse hook
(hooks/risk_guard.py), so the same rules are enforced in two places.
"""
from __future__ import annotations

import json
import math
import os
import tempfile
from datetime import datetime, time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from trading import db

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parent.parent


def config_path() -> Path:
    return Path(os.environ.get("TRADING_CONFIG", ROOT / "config.json"))


def state_dir() -> Path:
    return Path(os.environ.get("TRADING_STATE_DIR", ROOT / "state"))


def load_config() -> dict:
    return json.loads(config_path().read_text())


def now_ist() -> datetime:
    """Current IST time, or the simulated time during a replay.

    When TRADING_CLOCK_FILE is set (by tools/replay.py), the time is read from
    that file, so the paper server, hooks and replay data server agree on "now"."""
    clock = os.environ.get("TRADING_CLOCK_FILE")
    if clock:
        t = datetime.fromisoformat(Path(clock).read_text().strip())
        return t if t.tzinfo else t.replace(tzinfo=IST)
    return datetime.now(IST)


def _hhmm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


def parse_time(value: Any) -> datetime | None:
    """Parse a candle/quote time: epoch seconds or milliseconds, or ISO text.
    Times without a zone are taken as IST."""
    if value is None or value == "":
        return None
    try:
        if isinstance(value, (int, float)) or str(value).replace(".", "", 1).isdigit():
            x = float(value)
            if x > 1e11:  # milliseconds
                x /= 1000
            return datetime.fromtimestamp(x, IST)
        t = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00").replace(" ", "T"))
        return t if t.tzinfo else t.replace(tzinfo=IST)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def data_age_problem(cfg: dict, as_of: Any, now: datetime) -> str | None:
    """None if the data time is fresh enough, otherwise why it is not."""
    t = parse_time(as_of)
    if t is None:
        return f"data time missing or unreadable ({as_of!r})"
    age_min = (now - t).total_seconds() / 60
    if age_min < -2:
        return f"data time {t.isoformat(timespec='minutes')} is in the future"
    if age_min > cfg.get("max_data_age_minutes", 10):
        return f"data is {age_min:.0f} min old (max {cfg.get('max_data_age_minutes', 10)})"
    return None


# ---------------------------------------------------------------- session

def session_phase(cfg: dict, now: datetime) -> str:
    """closed | pre_open | opening | entry_window | manage_only | square_off"""
    if now.weekday() >= 5 or now.date().isoformat() in cfg.get("holidays", []):
        return "closed"
    t = now.time()
    if t < _hhmm(cfg["market_open"]):
        return "pre_open"
    if t < _hhmm(cfg["entry_start"]):
        return "opening"
    if t < _hhmm(cfg["entry_end"]):
        return "entry_window"
    if t < _hhmm(cfg["square_off"]):
        return "manage_only"
    if t < _hhmm(cfg["market_close"]):
        return "square_off"
    return "closed"


# ---------------------------------------------------------------- state

def _fresh_state(day: str) -> dict:
    return {
        "date": day,
        "realized_pnl": 0.0,
        "charges": 0.0,
        "trades_today": 0,
        "positions": {},
        "closed": [],
        "halted": False,
        "halt_reason": None,
    }


def load_state(now: datetime | None = None) -> dict:
    now = now or now_ist()
    day = now.date().isoformat()
    path = state_dir() / "paper_state.json"
    if path.exists():
        state = json.loads(path.read_text())
        if state.get("date") == day:
            return state
        if state.get("positions"):
            fresh = _fresh_state(day)
            fresh["positions"] = state["positions"]
            fresh["halted"] = True
            fresh["halt_reason"] = (
                f"Positions left open from {state.get('date')}. Check them and "
                "clear state/paper_state.json by hand before trading again."
            )
            return fresh
    return _fresh_state(day)


def save_state(state: dict) -> None:
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
    with os.fdopen(fd, "w") as f:
        json.dump(state, f, indent=2)
    os.replace(tmp, d / "paper_state.json")


def journal(event: dict, now: datetime | None = None) -> None:
    """Record an event in SQLite (state/agent.db) and in state/journal.jsonl."""
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    rec = {"ts": (now or now_ist()).isoformat(timespec="seconds"), **event}
    db.add_event(rec)
    with open(d / "journal.jsonl", "a") as f:
        f.write(json.dumps(rec) + "\n")


def kill_switch_on() -> bool:
    return (state_dir() / "HALT").exists()


# ---------------------------------------------------------------- money

def order_charges(cfg: dict, value: float) -> float:
    """Rough per-order cost: brokerage plus statutory charges."""
    brokerage = min(cfg["brokerage_per_order"], value * cfg["brokerage_pct"] / 100)
    return round(brokerage + value * cfg["statutory_pct"] / 100, 2)


def position_risk(p: dict) -> float:
    return p["quantity"] * abs(p["entry_price"] - p["stop_loss"])


def net_pnl(state: dict) -> float:
    return state["realized_pnl"] - state["charges"]


def loss_room(cfg: dict, state: dict) -> float:
    """How much more could be lost today if every open stop is hit."""
    open_risk = sum(position_risk(p) for p in state["positions"].values())
    return cfg["daily_max_loss"] + net_pnl(state) - open_risk


def size_position(cfg: dict, state: dict, entry: float, stop: float) -> dict:
    dist = abs(entry - stop)
    if entry <= 0 or dist <= 0:
        return {"quantity": 0, "error": "entry and stop must be positive and different"}
    per_trade = cfg["capital"] * cfg["risk_per_trade_pct"] / 100
    exposure = sum(p["quantity"] * p["entry_price"] for p in state["positions"].values())
    limits = {
        "risk_per_trade": math.floor(per_trade / dist),
        "max_position_value": math.floor(cfg["max_position_value"] / entry),
        "max_total_exposure": math.floor(max(0.0, cfg["max_total_exposure"] - exposure) / entry),
        # leave room for round-trip charges
        "daily_loss_room": math.floor(
            max(0.0, loss_room(cfg, state) - 2 * order_charges(cfg, cfg["max_position_value"])) / dist
        ),
    }
    qty = max(0, min(limits.values()))
    return {
        "quantity": qty,
        "limited_by": min(limits, key=limits.get),
        "risk_if_stopped": round(qty * dist, 2),
        "position_value": round(qty * entry, 2),
        "limits": limits,
    }


# ---------------------------------------------------------------- risk check

def check_entry(cfg: dict, state: dict, order: dict, now: datetime) -> list[str]:
    """Return a list of rule violations; empty means the entry is allowed."""
    v: list[str] = []
    try:
        symbol = str(order["symbol"]).upper().strip()
        side = str(order["side"]).upper().strip()
        qty = int(order["quantity"])
        entry = float(order["entry_price"])
        stop = float(order["stop_loss"])
        target = float(order["target"])
    except (KeyError, TypeError, ValueError) as e:
        return [f"order is missing or has a bad field: {e}"]

    if cfg.get("mode") != "PAPER":
        v.append("only PAPER mode is supported by this kit")
    stale = data_age_problem(cfg, order.get("data_as_of"), now)
    if stale:
        v.append(f"stale data: {stale}; fetch fresh candles and pass the latest candle time as data_as_of")
    if kill_switch_on():
        v.append("kill switch is on (state/HALT exists)")
    if state.get("halted"):
        v.append(f"trading halted for today: {state.get('halt_reason')}")
    phase = session_phase(cfg, now)
    if phase != "entry_window":
        v.append(f"new entries only between {cfg['entry_start']} and {cfg['entry_end']} IST on trading days (now: {phase})")
    if cfg.get("watchlist") and symbol not in cfg["watchlist"]:
        v.append(f"{symbol} is not in the watchlist")
    if side not in ("BUY", "SELL"):
        v.append("side must be BUY or SELL")
        return v
    if qty < 1 or entry <= 0 or stop <= 0 or target <= 0:
        v.append("quantity and prices must be positive")
        return v
    if side == "BUY" and not (stop < entry < target):
        v.append("for BUY: stop_loss < entry_price < target")
        return v
    if side == "SELL" and not (target < entry < stop):
        v.append("for SELL: target < entry_price < stop_loss")
        return v

    dist = abs(entry - stop)
    risk = qty * dist
    value = qty * entry
    per_trade = cfg["capital"] * cfg["risk_per_trade_pct"] / 100
    exposure = sum(p["quantity"] * p["entry_price"] for p in state["positions"].values())
    round_trip = 2 * order_charges(cfg, value)

    if symbol in state["positions"]:
        v.append(f"already holding {symbol}")
    if state["trades_today"] >= cfg["max_trades_per_day"]:
        v.append(f"max {cfg['max_trades_per_day']} trades per day reached")
    if len(state["positions"]) >= cfg["max_open_positions"]:
        v.append(f"max {cfg['max_open_positions']} open positions reached")
    if dist / entry * 100 < cfg["min_stop_pct"]:
        v.append(f"stop is closer than {cfg['min_stop_pct']}% of price; too tight")
    if risk > per_trade + 0.01:
        v.append(f"risk Rs {risk:.2f} is above Rs {per_trade:.2f} per trade")
    if value > cfg["max_position_value"] + 0.01:
        v.append(f"position value Rs {value:.2f} is above Rs {cfg['max_position_value']}")
    if exposure + value > cfg["max_total_exposure"] + 0.01:
        v.append(f"total exposure would be Rs {exposure + value:.2f}, above Rs {cfg['max_total_exposure']}")
    if risk + round_trip > loss_room(cfg, state) + 0.01:
        v.append(
            f"worst case would breach the daily loss limit of Rs {cfg['daily_max_loss']} "
            f"(room left Rs {loss_room(cfg, state):.2f})"
        )
    if abs(target - entry) / dist < cfg["min_reward_risk"]:
        v.append(f"reward/risk below {cfg['min_reward_risk']}")
    return v


# ---------------------------------------------------------------- paper broker

def enter_trade(cfg: dict, state: dict, order: dict, now: datetime) -> dict:
    violations = check_entry(cfg, state, order, now)
    if violations:
        journal({"event": "entry_rejected", "order": order, "violations": violations}, now)
        return {"ok": False, "violations": violations}
    symbol = str(order["symbol"]).upper().strip()
    pos = {
        "symbol": symbol,
        "side": str(order["side"]).upper().strip(),
        "quantity": int(order["quantity"]),
        "entry_price": float(order["entry_price"]),
        "stop_loss": float(order["stop_loss"]),
        "target": float(order["target"]),
        "reason": order.get("reason", ""),
        "data_as_of": str(order.get("data_as_of")),
        "setup": order.get("setup"),
        "proposal_id": order.get("proposal_id"),
        "opened_at": now.isoformat(timespec="seconds"),
    }
    charges = order_charges(cfg, pos["quantity"] * pos["entry_price"])
    state["charges"] = round(state["charges"] + charges, 2)
    state["trades_today"] += 1
    state["positions"][symbol] = pos
    save_state(state)
    journal({"event": "entry", "position": pos, "charges": charges}, now)
    return {"ok": True, "position": pos, "charges": charges}


def close_position(cfg: dict, state: dict, symbol: str, price: float, reason: str, now: datetime) -> dict:
    symbol = symbol.upper().strip()
    pos = state["positions"].pop(symbol, None)
    if pos is None:
        return {"ok": False, "error": f"no open position in {symbol}"}
    sign = 1 if pos["side"] == "BUY" else -1
    pnl = round(sign * (price - pos["entry_price"]) * pos["quantity"], 2)
    charges = order_charges(cfg, pos["quantity"] * price)
    state["realized_pnl"] = round(state["realized_pnl"] + pnl, 2)
    state["charges"] = round(state["charges"] + charges, 2)
    closed = {**pos, "exit_price": price, "pnl": pnl, "exit_reason": reason,
              "closed_at": now.isoformat(timespec="seconds")}
    state["closed"].append(closed)
    if net_pnl(state) <= -cfg["daily_max_loss"]:
        state["halted"] = True
        state["halt_reason"] = f"daily loss limit Rs {cfg['daily_max_loss']} reached"
    save_state(state)
    journal({"event": "exit", "trade": closed, "charges": charges}, now)
    return {"ok": True, "trade": closed, "charges": charges, "net_pnl_today": round(net_pnl(state), 2)}


def check_exits(cfg: dict, state: dict, market: dict[str, Any], now: datetime) -> dict:
    """Close positions whose stop or target was touched, and square off late in the day.

    market: {symbol: {"ltp": float, "high": float?, "low": float?, "as_of": time}}
    where high/low cover the candles since the last check and as_of is the time of
    the latest candle or quote. Symbols with stale or undated data are left alone
    and reported. If a bar touches both stop and target, the stop is assumed first.
    """
    phase = session_phase(cfg, now)
    actions, missing, stale = [], [], {}
    market = {k.upper(): v for k, v in (market or {}).items()}
    for symbol, pos in list(state["positions"].items()):
        m = market.get(symbol)
        if not m or m.get("ltp") is None:
            missing.append(symbol)
            continue
        problem = data_age_problem(cfg, m.get("as_of"), now)
        if problem:
            stale[symbol] = problem
            continue
        ltp = float(m["ltp"])
        high = float(m.get("high") or ltp)
        low = float(m.get("low") or ltp)
        stop, target = pos["stop_loss"], pos["target"]
        if pos["side"] == "BUY":
            if low <= stop or ltp <= stop:
                actions.append(close_position(cfg, state, symbol, min(stop, ltp), "stop_loss", now))
            elif high >= target:
                actions.append(close_position(cfg, state, symbol, target, "target", now))
            elif phase in ("square_off", "closed"):
                actions.append(close_position(cfg, state, symbol, ltp, "square_off", now))
        else:
            if high >= stop or ltp >= stop:
                actions.append(close_position(cfg, state, symbol, max(stop, ltp), "stop_loss", now))
            elif low <= target:
                actions.append(close_position(cfg, state, symbol, target, "target", now))
            elif phase in ("square_off", "closed"):
                actions.append(close_position(cfg, state, symbol, ltp, "square_off", now))
    if stale:
        journal({"event": "stale_data", "symbols": stale}, now)
    return {"actions": actions, "missing_prices_for": missing, "stale_data": stale, "phase": phase,
            "open_positions": list(state["positions"].keys())}


def account_summary(cfg: dict, state: dict, now: datetime) -> dict:
    open_risk = sum(position_risk(p) for p in state["positions"].values())
    return {
        "mode": cfg.get("mode"),
        "time_ist": now.strftime("%Y-%m-%d %H:%M"),
        "phase": session_phase(cfg, now),
        "capital": cfg["capital"],
        "realized_pnl": state["realized_pnl"],
        "charges": state["charges"],
        "net_pnl_today": round(net_pnl(state), 2),
        "open_positions": state["positions"],
        "open_risk": round(open_risk, 2),
        "loss_room_left": round(loss_room(cfg, state), 2),
        "trades_today": state["trades_today"],
        "trades_left": max(0, cfg["max_trades_per_day"] - state["trades_today"]),
        "halted": state["halted"] or kill_switch_on(),
        "halt_reason": state["halt_reason"] or ("kill switch file state/HALT" if kill_switch_on() else None),
        "watchlist": cfg.get("watchlist", []),
    }
