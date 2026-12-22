"""The pre-market daily plan: regime, which stocks may be traded today, which
setups and sides. Once the market opens, revisions may only make it stricter.

Plan format:
{
  "regime": "trending_up" | "trending_down" | "range" | "volatile" | "event_day" | "no_trade",
  "market_notes": "NIFTY gap +0.3%, IT strong ...",
  "max_trades": 3,
  "symbols": [
    {"symbol": "INFY", "tradeable": true, "allowed_setups": ["trend_pullback"],
     "sides": "long" | "short" | "both", "notes": "prev high 1512, low 1488"},
    {"symbol": "SBIN", "tradeable": false, "notes": "results today"}
  ]
}
"""
from __future__ import annotations

from datetime import datetime

from trading import core, db, research, strategies

REGIMES = ("trending_up", "trending_down", "range", "volatile", "event_day", "no_trade")
SIDES = ("long", "short", "both")
_SIDE_SETS = {"long": {"BUY"}, "short": {"SELL"}, "both": {"BUY", "SELL"}}


def normalize(cfg: dict, plan: dict) -> tuple[dict, list[str]]:
    errors: list[str] = []
    regime = str(plan.get("regime", "")).strip()
    if regime not in REGIMES:
        errors.append(f"regime must be one of {', '.join(REGIMES)}")
    try:
        max_trades = int(plan.get("max_trades", cfg["max_trades_per_day"]))
    except (TypeError, ValueError):
        max_trades, _ = 0, errors.append("max_trades must be a whole number")
    if not 0 <= max_trades <= cfg["max_trades_per_day"]:
        errors.append(f"max_trades must be 0-{cfg['max_trades_per_day']}")
    symbols, seen = [], set()
    for item in plan.get("symbols") or []:
        sym = str(item.get("symbol", "")).upper().strip()
        if not sym or sym in seen:
            errors.append(f"symbol {sym!r} is empty or listed twice")
            continue
        seen.add(sym)
        if cfg.get("watchlist") and sym not in cfg["watchlist"]:
            errors.append(f"{sym} is not in the watchlist")
        tradeable = bool(item.get("tradeable"))
        setups = [str(s) for s in (item.get("allowed_setups") or [])] if tradeable else []
        bad = [s for s in setups if s not in strategies.approved(cfg)]
        if bad:
            errors.append(f"{sym}: unknown or unapproved setups {bad}; approved: {strategies.approved(cfg)}")
        if tradeable and not setups:
            errors.append(f"{sym}: tradeable symbols need at least one allowed setup")
        sides = str(item.get("sides", "both")) if tradeable else "none"
        if tradeable and sides not in SIDES:
            errors.append(f"{sym}: sides must be long, short or both")
        symbols.append({"symbol": sym, "tradeable": tradeable, "allowed_setups": setups,
                        "sides": sides, "notes": str(item.get("notes", ""))[:500]})
    if not symbols:
        errors.append("plan needs at least one symbol (tradeable or not)")
    clean = {"regime": regime, "market_notes": str(plan.get("market_notes", ""))[:1000],
             "max_trades": max_trades, "symbols": symbols}
    return clean, errors


def looser_than(new: dict, old: dict) -> list[str]:
    """Ways in which `new` allows more than `old` (forbidden after the open)."""
    out: list[str] = []
    if old["regime"] == "no_trade" and new["regime"] != "no_trade":
        out.append("can't leave no_trade after the open")
    if new["max_trades"] > old["max_trades"]:
        out.append("can't raise max_trades after the open")
    old_syms = {s["symbol"]: s for s in old["symbols"]}
    for s in new["symbols"]:
        if not s["tradeable"]:
            continue
        o = old_syms.get(s["symbol"])
        if not o or not o["tradeable"]:
            out.append(f"can't make {s['symbol']} tradeable after the open")
            continue
        if set(s["allowed_setups"]) - set(o["allowed_setups"]):
            out.append(f"can't add setups for {s['symbol']} after the open")
        if _SIDE_SETS[s["sides"]] - _SIDE_SETS[o["sides"]]:
            out.append(f"can't widen sides for {s['symbol']} after the open")
    return out


def save(cfg: dict, plan: dict, now: datetime) -> dict:
    clean, errors = normalize(cfg, plan)
    day = now.date().isoformat()
    if not errors:
        briefs = db.get_briefs(day)
        for s in clean["symbols"]:
            if not s["tradeable"]:
                continue
            errors += research.allows(cfg, briefs, s["symbol"])
            b = briefs.get(s["symbol"])
            if b and b["trade_today"] and not research.sides_within(s["sides"], b["allowed_sides"]):
                errors.append(f"{s['symbol']}: plan sides {s['sides']} go beyond the brief's {b['allowed_sides']}")
    old = db.get_plan(day)
    phase = core.session_phase(cfg, now)
    if not errors and old and phase not in ("pre_open", "closed"):
        errors = looser_than(clean, old)
    if errors:
        core.journal({"event": "plan_rejected", "errors": errors}, now)
        return {"ok": False, "errors": errors}
    rev = db.save_plan(now.isoformat(timespec="seconds"), clean)
    core.journal({"event": "plan_saved", "revision": rev, "regime": clean["regime"],
                  "tradeable": [s["symbol"] for s in clean["symbols"] if s["tradeable"]]}, now)
    return {"ok": True, "revision": rev, "plan": clean}


def allows(plan: dict | None, symbol: str, side: str, setup: str) -> list[str]:
    if plan is None:
        return ["no daily plan for today; save one with save_daily_plan first"]
    if plan["regime"] == "no_trade":
        return ["today's plan says no_trade"]
    s = next((x for x in plan["symbols"] if x["symbol"] == symbol), None)
    if s is None or not s["tradeable"]:
        return [f"{symbol} is not tradeable in today's plan"]
    out = []
    if setup not in s["allowed_setups"]:
        out.append(f"setup {setup} is not allowed for {symbol} today")
    if side not in _SIDE_SETS[s["sides"]]:
        out.append(f"{side} is not allowed for {symbol} today (sides: {s['sides']})")
    return out
