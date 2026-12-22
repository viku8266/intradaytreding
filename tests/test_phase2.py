"""Phase 2: daily plan, trade proposals, strategy checks in code."""
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from trading import core, db, plans, proposals, research, strategies  # noqa: E402

PRE = datetime(2026, 12, 21, 9, 0, tzinfo=core.IST)      # Monday, before the open
NOW = datetime(2026, 12, 21, 10, 0, tzinfo=core.IST)

GOOD_SNAP = {"last_candle_time": "2026-12-21T09:55+05:30", "last_close": 1500.0, "last_candle": "green",
             "vwap": 1495.0, "ema9": 1499.0, "ema21": 1496.0, "rsi14": 60.0, "atr14": 3.0,
             "day_high": 1510.0, "day_low": 1490.0, "low_last3": 1499.5, "high_last3": 1502.0,
             "volume_vs_avg20": 1.2, "trend": "up", "bars_today": 9, "bars_prev_day": 75}

PLAN = {"regime": "trending_up", "market_notes": "test", "max_trades": 3, "symbols": [
    {"symbol": "INFY", "tradeable": True, "allowed_setups": ["trend_pullback"], "sides": "long"},
    {"symbol": "TCS", "tradeable": True, "allowed_setups": ["trend_pullback"], "sides": "both"},
    {"symbol": "SBIN", "tradeable": False, "notes": "results"}]}


@pytest.fixture(autouse=True)
def tmp_state(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADING_STATE_DIR", str(tmp_path / "state"))
    return tmp_path / "state"


@pytest.fixture
def cfg():
    return core.load_config()


def snap(symbol="INFY", **kw):
    return db.add_snapshot(NOW.isoformat(), symbol, {**GOOD_SNAP, **kw})


def prop(sid, **kw):
    p = dict(symbol="INFY", side="BUY", setup="trend_pullback", quantity=6, entry_price=1500.0,
             stop_loss=1496.0, target=1508.0, snapshot_id=sid, confidence="medium",
             reason="trend up, pullback to EMA9 1499, RSI 60, green candle")
    p.update(kw)
    return p


def brief(symbol, trade=True, sides="both", **kw):
    b = {"symbol": symbol, "trade_today": trade, "summary": f"{symbol}: test brief, nothing unusual",
         "allowed_sides": sides,
         "sources_checked": ["https://www.nseindia.com/companies-listing/corporate-filings-announcements"]}
    b.update(kw)
    return b


def with_briefs(cfg):
    for b in (brief("INFY"), brief("TCS"), brief("SBIN", trade=False, summary="SBIN: results today")):
        assert research.save(cfg, b, PRE)["ok"]


def with_plan(cfg, plan=PLAN):
    with_briefs(cfg)
    for sym in ("INFY", "TCS", "SBIN"):            # Phase 5: history looked up before proposing
        db.add_history_lookup(NOW.isoformat(timespec="seconds"), sym)
    r = plans.save(cfg, plan, PRE)
    assert r["ok"], r


def test_no_plan_no_trade(cfg):
    with_briefs(cfg)
    r = proposals.propose(cfg, core.load_state(NOW), prop(snap()), NOW)
    assert not r["ok"] and any("no daily plan" in v for v in r["violations"])


def test_full_flow_propose_execute_once(cfg):
    with_plan(cfg)
    state = core.load_state(NOW)
    r = proposals.propose(cfg, state, prop(snap()), NOW)
    assert r["ok"], r
    out = proposals.execute(cfg, state, r["proposal_id"], NOW.replace(minute=1))
    assert out["ok"] and out["position"]["setup"] == "trend_pullback"
    assert out["position"]["data_as_of"].startswith("2026-12-21T09:55")
    again = proposals.execute(cfg, core.load_state(NOW), r["proposal_id"], NOW.replace(minute=1))
    assert not again["ok"] and "executed" in again["violations"][0]
    kinds = [e["event"] for e in db.load_events()]
    assert kinds[-2:] == ["entry", "entry_rejected"] and "proposal_approved" in kinds


def test_plan_limits_symbols_and_sides(cfg):
    with_plan(cfg)
    s = core.load_state(NOW)
    sell = prop(snap(trend="down", last_candle="red", rsi14=40, high_last3=1500.5),
                side="SELL", stop_loss=1504.0, target=1492.0)
    assert any("not allowed for INFY" in v for v in proposals.propose(cfg, s, sell, NOW)["violations"])
    sb = prop(snap("SBIN"), symbol="SBIN")
    assert any("not tradeable" in v for v in proposals.propose(cfg, s, sb, NOW)["violations"])


def test_strategy_rules_checked_from_snapshot(cfg):
    with_plan(cfg)
    s = core.load_state(NOW)
    cases = {
        "RSI": snap(rsi14=75),
        "trend is": snap(trend="unclear"),
        "not green": snap(last_candle="red"),
        "no pullback": snap(low_last3=1504.0),
        "volume": snap(volume_vs_avg20=0.6),
        "too volatile": snap(day_high=1550.0),
    }
    for needle, sid in cases.items():
        v = proposals.propose(cfg, s, prop(sid), NOW)["violations"]
        assert any(needle in x for x in v), (needle, v)
    v = proposals.propose(cfg, s, prop(snap(), entry_price=1510.0, stop_loss=1506.0, target=1518.0), NOW)["violations"]
    assert any("from the snapshot's last close" in x for x in v)
    v = proposals.propose(cfg, s, prop(snap(), stop_loss=1497.5, target=1505.0), NOW)["violations"]
    assert any("stop is" in x for x in v)
    v = proposals.propose(cfg, s, prop(snap(), target=1504.0), NOW)["violations"]
    assert any("2 x the risk" in x for x in v)


def test_snapshot_must_match_and_be_fresh(cfg):
    with_plan(cfg)
    s = core.load_state(NOW)
    v = proposals.propose(cfg, s, prop(snap("TCS")), NOW)["violations"]
    assert any("is for TCS" in x for x in v)
    v = proposals.propose(cfg, s, prop(snap(last_candle_time="2026-12-21T09:20+05:30")), NOW)["violations"]
    assert any("stale data" in x for x in v)
    v = proposals.propose(cfg, s, prop(999), NOW)["violations"]
    assert any("not found" in x for x in v)


def test_proposal_expires(cfg):
    with_plan(cfg)
    s = core.load_state(NOW)
    pid = proposals.propose(cfg, s, prop(snap()), NOW)["proposal_id"]
    out = proposals.execute(cfg, s, pid, NOW.replace(minute=5))
    assert not out["ok"] and "expired" in out["violations"][0]
    assert db.get_proposal(pid)["status"] == "failed"


def test_plan_max_trades_and_no_trade(cfg):
    with_plan(cfg, {**PLAN, "max_trades": 0})
    v = proposals.propose(cfg, core.load_state(NOW), prop(snap()), NOW)["violations"]
    assert any("plan allows 0 trades" in x for x in v)
    with_plan(cfg, {**PLAN, "regime": "no_trade"})  # still pre-open, any change allowed
    v = proposals.propose(cfg, core.load_state(NOW), prop(snap()), NOW)["violations"]
    assert any("no_trade" in x for x in v)


def test_plan_validation(cfg):
    bad = {"regime": "moon", "max_trades": 9, "symbols": [
        {"symbol": "YESBANK", "tradeable": True, "allowed_setups": ["trend_pullback"]},
        {"symbol": "INFY", "tradeable": True, "allowed_setups": ["breakout"]}]}
    r = plans.save(cfg, bad, PRE)
    assert not r["ok"]
    text = " | ".join(r["errors"])
    for needle in ("regime", "max_trades", "watchlist", "unapproved setups"):
        assert needle in text


def test_plan_only_stricter_after_open(cfg):
    with_plan(cfg)
    looser = {**PLAN, "symbols": [{**PLAN["symbols"][0], "sides": "both"}] + PLAN["symbols"][1:]}
    r = plans.save(cfg, looser, NOW)
    assert not r["ok"] and "widen sides" in r["errors"][0]
    r = plans.save(cfg, {**PLAN, "symbols": PLAN["symbols"][:2] + [{"symbol": "SBIN", "tradeable": True,
                                                                     "allowed_setups": ["trend_pullback"]}]}, NOW)
    assert not r["ok"] and any("tradeable after the open" in e or "not to trade" in e for e in r["errors"])
    stricter = {**PLAN, "max_trades": 1, "symbols": [{"symbol": "INFY", "tradeable": False}]}
    assert plans.save(cfg, stricter, NOW)["ok"]
    assert db.get_plan("2026-12-21")["revision"] == 2


def test_unknown_setup_rejected():
    assert "unknown setup" in strategies.check("breakout", GOOD_SNAP, "BUY", 1500, 1496, 1508)[0]
    assert strategies.check("trend_pullback", GOOD_SNAP, "BUY", 1500, 1496, 1508) == []


def test_hook_blocks_unapproved_enter(tmp_state):
    env = {**os.environ, "TRADING_STATE_DIR": str(tmp_state)}
    r = subprocess.run([sys.executable, str(ROOT / "hooks" / "risk_guard.py")],
                       input=json.dumps({"tool_name": "mcp__paper__enter_trade", "tool_input": {"proposal_id": 42}}),
                       capture_output=True, text=True, env=env)
    assert r.returncode == 2 and "not found" in r.stderr
