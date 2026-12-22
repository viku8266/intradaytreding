import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from trading import core, indicators  # noqa: E402

MON_1000 = datetime(2026, 12, 21, 10, 0, tzinfo=core.IST)   # Monday
MON_1512 = datetime(2026, 12, 21, 15, 12, tzinfo=core.IST)
SAT_1000 = datetime(2026, 12, 19, 10, 0, tzinfo=core.IST)
FRESH = "2026-12-21T09:55:00+05:30"


@pytest.fixture(autouse=True)
def tmp_state(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADING_STATE_DIR", str(tmp_path / "state"))


@pytest.fixture
def cfg():
    return core.load_config()


def order(**kw):
    o = dict(symbol="INFY", side="BUY", quantity=5, entry_price=1500.0,
             stop_loss=1485.0, target=1530.0, reason="test",
             data_as_of="2026-12-21T09:55:00+05:30")
    o.update(kw)
    return o


def test_phases(cfg):
    assert core.session_phase(cfg, MON_1000) == "entry_window"
    assert core.session_phase(cfg, MON_1512) == "square_off"
    assert core.session_phase(cfg, SAT_1000) == "closed"
    assert core.session_phase(cfg, MON_1000.replace(hour=9, minute=17)) == "opening"


def test_size_position_respects_risk_and_value(cfg):
    s = core.load_state(MON_1000)
    r = core.size_position(cfg, s, 1500.0, 1485.0)   # Rs 15 risk/share
    assert r["quantity"] == 6                        # both 100/15 and 10000/1500 round down to 6
    assert r["limited_by"] in ("risk_per_trade", "max_position_value")
    r = core.size_position(cfg, s, 200.0, 190.0)     # Rs 10 risk/share
    assert r["quantity"] == 10 and r["risk_if_stopped"] <= 100


def test_valid_entry_and_rule_violations(cfg):
    s = core.load_state(MON_1000)
    assert core.check_entry(cfg, s, order(), MON_1000) == []
    assert any("stop_loss < entry_price" in v for v in core.check_entry(cfg, s, order(stop_loss=1510), MON_1000))
    assert any("above Rs 100" in v for v in core.check_entry(cfg, s, order(quantity=6, stop_loss=1480), MON_1000))
    assert any("position value" in v for v in core.check_entry(cfg, s, order(quantity=7, stop_loss=1499), MON_1000))
    assert any("entries only" in v for v in core.check_entry(cfg, s, order(), SAT_1000))
    assert any("watchlist" in v for v in core.check_entry(cfg, s, order(symbol="YESBANK"), MON_1000))
    assert any("reward/risk" in v for v in core.check_entry(cfg, s, order(target=1505), MON_1000))


def test_paper_trade_stop_loss_and_halt(cfg):
    s = core.load_state(MON_1000)
    assert core.enter_trade(cfg, s, order(), MON_1000)["ok"]
    assert not core.enter_trade(cfg, s, order(symbol="TCS"), MON_1000)["ok"]  # max 1 open
    r = core.check_exits(cfg, s, {"INFY": {"ltp": 1490, "high": 1502, "low": 1484, "as_of": FRESH}}, MON_1000)
    trade = r["actions"][0]["trade"]
    assert trade["exit_reason"] == "stop_loss" and trade["exit_price"] == 1485.0
    assert trade["pnl"] == -75.0
    s2 = core.load_state(MON_1000)                    # persisted
    assert s2["positions"] == {} and s2["trades_today"] == 1 and s2["charges"] > 0


def test_short_target_and_square_off(cfg):
    s = core.load_state(MON_1000)
    assert core.enter_trade(cfg, s, order(side="SELL", stop_loss=1515.0, target=1470.0), MON_1000)["ok"]
    r = core.check_exits(cfg, s, {"INFY": {"ltp": 1480, "high": 1490, "low": 1469, "as_of": FRESH}}, MON_1000)
    assert r["actions"][0]["trade"]["exit_reason"] == "target"
    assert r["actions"][0]["trade"]["pnl"] == 150.0

    s = core.load_state(MON_1000)
    assert core.enter_trade(cfg, s, order(symbol="TCS"), MON_1000)["ok"]
    r = core.check_exits(cfg, s, {"TCS": {"ltp": 1503, "as_of": "2026-12-21T15:10:00+05:30"}}, MON_1512)
    assert r["actions"][0]["trade"]["exit_reason"] == "square_off"


def test_daily_loss_limit_halts(cfg):
    s = core.load_state(MON_1000)
    for sym in ["INFY", "TCS", "SBIN"]:
        if s["halted"]:
            break
        res = core.enter_trade(cfg, s, order(symbol=sym), MON_1000)
        if not res["ok"]:
            break
        core.check_exits(cfg, s, {sym: {"ltp": 1484, "as_of": FRESH}}, MON_1000)
    s = core.load_state(MON_1000)
    # can never lose much more than the limit, and must stop trading at it
    assert core.net_pnl(s) >= -cfg["daily_max_loss"] - 5
    assert core.check_entry(cfg, s, order(symbol="LT"), MON_1000) != []


def test_indicators_trend_up():
    candles = [[i, 100 + i, 101 + i, 99.5 + i, 100.6 + i, 1000 + 10 * i] for i in range(30)]
    out = indicators.summarize(candles)
    assert out["trend"] == "up" and out["ema9"] > out["ema21"] and out["rsi14"] > 50
    assert indicators.summarize(candles[:3])["error"]


def run_hook(payload):
    return subprocess.run([sys.executable, str(ROOT / "hooks" / "risk_guard.py")],
                          input=json.dumps(payload), capture_output=True, text=True)


def test_hook_blocks_real_orders_allows_reads():
    r = run_hook({"tool_name": "mcp__groww__place_order", "tool_input": {"quantity": 1}})
    assert r.returncode == 2 and "PAPER-only" in r.stderr
    assert run_hook({"tool_name": "mcp__groww__cancel_order", "tool_input": {}}).returncode == 2
    assert run_hook({"tool_name": "mcp__groww__get_ltp", "tool_input": {}}).returncode == 0
    assert run_hook({"tool_name": "mcp__groww__get_order_list", "tool_input": {}}).returncode == 0


def test_hook_checks_paper_entries_and_logs_blocks():
    r = run_hook({"tool_name": "mcp__paper__enter_trade", "tool_input": order(stop_loss=1600)})
    assert r.returncode == 2 and "BLOCKED" in r.stderr
    r = run_hook({"tool_name": "mcp__paper__enter_trade", "tool_input": {"symbol": "INFY"}})
    assert r.returncode == 2
