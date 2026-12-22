"""Phase 4: backtester, approved strategies, failure-mode metrics, replay pieces."""
import asyncio
import json
import os
import random
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from trading import backtest, core, db, metrics, plans, strategies  # noqa: E402

DRAFT = '''
def check(snap, side, entry, stop, target):
    return [] if snap.get("bars_today") == {bar} else ["not the signal bar"]

def signal(snap, sides="both"):
    if snap.get("bars_today") != {bar}:
        return None
    e = snap["last_close"]
    return {{"side": "BUY", "entry": e, "stop": round(e * 0.99, 2), "target": round(e * 1.02, 2)}}
'''


@pytest.fixture(autouse=True)
def tmp_state(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADING_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(strategies, "DRAFTS", tmp_path / "drafts")
    (tmp_path / "drafts").mkdir()
    (tmp_path / "drafts" / "buy_at_10.py").write_text(DRAFT.format(bar=9))   # 9th candle (09:55)
    return tmp_path


@pytest.fixture
def cfg():
    return core.load_config()


def day_candles(day: str, path: list[tuple]) -> list[tuple]:
    """path: list of (open, high, low, close) for consecutive 5-min bars from 09:15."""
    t = datetime.fromisoformat(day).replace(hour=9, minute=15, tzinfo=core.IST)
    return [((t + timedelta(minutes=5 * i)).isoformat(timespec="minutes"), o, h, l, c, 1000)
            for i, (o, h, l, c) in enumerate(path)]


def flat(n, p=100.0):
    return [(p, p + 0.1, p - 0.1, p)] * n


def store(sym, day, path):
    db.record_candles(sym, day_candles(day, path))


def test_target_hit_next_bar_open_fill(cfg):
    store("INFY", "2026-12-18", flat(75))
    # bar 8 (09:55) closes at 100 -> fill at bar 9's open 100.1; target 102.0 hit on bar 11
    store("INFY", "2026-12-21", flat(9) + [(100.1, 100.5, 100.0, 100.4), (100.4, 101, 100.2, 100.9),
                                            (100.9, 102.5, 100.8, 102.3)] + flat(60, 102.3))
    r = backtest.run(cfg, "buy_at_10", ["INFY"], start="2026-12-21")
    t = r["trades"][0]
    assert r["summary"]["trades"] == 1
    assert t["entry"] == 100.1 and t["exit_reason"] == "target" and t["exit"] == 102.0
    assert t["net"] == round(t["pnl"] - t["charges"], 2) and t["charges"] > 0


def test_stop_first_when_both_touched(cfg):
    store("INFY", "2026-12-18", flat(75))
    store("INFY", "2026-12-21", flat(9) + [(100.0, 103, 98, 100)] + flat(60))
    t = backtest.run(cfg, "buy_at_10", ["INFY"], start="2026-12-21")["trades"][0]
    assert t["exit_reason"] == "stop_loss" and t["exit"] == 99.0


def test_gap_through_stop_fills_at_open(cfg):
    store("INFY", "2026-12-18", flat(75))
    store("INFY", "2026-12-21", flat(9) + [(100.0, 100.2, 99.9, 100.1), (98.0, 98.2, 97.5, 98)] + flat(60, 98))
    t = backtest.run(cfg, "buy_at_10", ["INFY"], start="2026-12-21")["trades"][0]
    assert t["exit_reason"] == "stop_loss" and t["exit"] == 98.0


def test_gap_at_fill_skipped_and_square_off(cfg):
    store("INFY", "2026-12-18", flat(75))
    store("INFY", "2026-12-21", flat(9) + [(101.0, 101, 101, 101)] + flat(60, 101))
    r = backtest.run(cfg, "buy_at_10", ["INFY"], start="2026-12-21")
    assert r["summary"]["trades"] == 0 and r["skipped_signals"]["gap_at_fill"] == 1
    store("TCS", "2026-12-18", flat(75))
    store("TCS", "2026-12-21", flat(75, 100.0))              # no stop, no target: closed at square-off
    t = backtest.run(cfg, "buy_at_10", ["TCS"], start="2026-12-21")["trades"][0]
    assert t["exit_reason"] == "square_off" and t["exit_time"] == "15:05"


def test_split_and_report(cfg):
    store("INFY", "2026-12-16", flat(75))          # seeds indicators; too few bars itself to trade
    for d in ("2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22"):
        store("INFY", d, flat(9) + [(100.0, 102.5, 99.95, 102.3)] + flat(60, 102.3))
    r = backtest.run(cfg, "buy_at_10", ["INFY"], split="2026-12-21")
    assert r["summary"]["trades"] == 4
    assert r["in_sample"]["trades"] == 2 and r["out_of_sample"]["trades"] == 2
    txt = backtest.text_report(r)
    assert "Out-of-sample" in txt and "fewer than 30 trades" in txt


def test_trend_pullback_runs_on_random_data(cfg):
    rnd = random.Random(7)
    for d in ("2026-12-17", "2026-12-18", "2026-12-21"):
        p, path = 1500.0, []
        for _ in range(75):
            o = p
            p = max(1.0, p * (1 + rnd.gauss(0.0003, 0.002)))
            path.append((o, max(o, p) + 0.5, min(o, p) - 0.5, p))
        store("INFY", d, path)
    r = backtest.run(cfg, "trend_pullback", ["INFY"])
    assert "summary" in r and r["summary"]["days"] == 3
    for t in r["trades"]:
        assert t["exit_reason"] in ("stop_loss", "target", "square_off")


def test_unknown_strategy_and_no_data(cfg):
    assert "not found" in backtest.run(cfg, "nope", ["INFY"])["error"]
    assert "no stored candles" in backtest.run(cfg, "buy_at_10", ["INFY"])["error"]


def test_drafts_never_trade(cfg):
    assert strategies.load("buy_at_10") is None                     # not without allow_drafts
    assert strategies.load("buy_at_10", allow_drafts=True) is not None
    assert strategies.load("../evil", allow_drafts=True) is None
    v = strategies.check("buy_at_10", {}, "BUY", 100, 99, 102, cfg)
    assert "unknown setup" in v[0]
    plan = {"regime": "trending_up", "max_trades": 1, "symbols": [
        {"symbol": "INFY", "tradeable": True, "allowed_setups": ["buy_at_10"], "sides": "long"}]}
    _, errors = plans.normalize(cfg, plan)
    assert any("unapproved" in e for e in errors)


def test_strategy_must_be_approved(cfg):
    cfg = {**cfg, "approved_strategies": []}
    v = strategies.check("trend_pullback", {}, "BUY", 100, 99, 102, cfg)
    assert "not in approved_strategies" in v[0]


def test_metrics_categories(cfg):
    now = datetime(2026, 12, 21, 10, 0, tzinfo=core.IST)
    ts = now.isoformat()
    db.add_proposal(ts, {"symbol": "INFY"},
                    ["stale data: latest candle is 15 min old", "RSI 75 outside 50-70", "risk Rs 150 is over Rs 100"])
    db.add_proposal(ts, {"symbol": "TCS"}, [])
    core.journal({"event": "hook_blocked", "tool": "mcp__groww__place_order"}, now)
    db.add_tool_call(ts, "s1", "mcp__paper__get_account", {}, {"ok": True}, False)
    db.add_tool_call(ts, "s1", "mcp__groww__get_ltp", {}, {"error": "x"}, True)
    r = metrics.evaluate("2026-12-21", "2026-12-21")
    f = r["failures"]
    assert f["planning: stale data"] == 1 and f["goal: strategy rule not met"] == 1
    assert f["goal: broke a risk rule"] == 1 and f["blocked by hook (real order or rule)"] == 1
    assert r["proposals"]["rejected_pct"] == 50.0
    assert r["efficiency"]["tool_calls_per_cycle"] == 2.0 and r["efficiency"]["tool_error_rate_pct"] == 50.0
    assert "Failures by type" in metrics.text_report(r)


def test_simulated_clock_and_replay_server(tmp_state, monkeypatch):
    clock = tmp_state / "clock"
    clock.write_text("2026-12-21T09:31:00+05:30")
    monkeypatch.setenv("TRADING_CLOCK_FILE", str(clock))
    assert core.now_ist().isoformat() == "2026-12-21T09:31:00+05:30"
    store("INFY", "2026-12-21", [(100 + i, 101 + i, 99 + i, 100.5 + i) for i in range(10)])
    import replay_server as rs
    r = asyncio.run(rs.mcp.call_tool("get_historical_candles", {"symbol": "INFY", "date": "2026-12-21"}))
    data = json.loads(r[0].text if isinstance(r, list) else r.content[0].text) if not isinstance(r, tuple) \
        else r[1]["result"] if "result" in r[1] else r[1]
    # bars 09:15, 09:20 and 09:25 have finished by 09:31; 09:30 hasn't
    assert [c[0][11:16] for c in data["candles"]] == ["09:15", "09:20", "09:25"]
    assert "future" in rs.get_historical_candles("INFY", "2026-12-22")["error"]
    assert rs.get_ltp("INFY")["ltp"] == 102.5


def test_replay_dry_run(tmp_state):
    store("INFY", "2026-12-18", flat(75))
    store("INFY", "2026-12-21", flat(75))
    env = {**os.environ, "TRADING_STATE_DIR": str(tmp_state / "state")}
    out = tmp_state / "replay"
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "replay.py"), "--day", "2026-12-21", "--symbols", "INFY",
                        "--source-db", str(tmp_state / "state" / "agent.db"), "--out", str(out), "--dry-run",
                        "--max-steps", "3"], capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.strip().splitlines()
    assert "3 steps" in lines[0] and lines[1].startswith("09:05") and lines[2].startswith("09:30")
    assert "--strict-mcp-config" in lines[1]
    cfg = json.loads((out / "config.json").read_text())
    assert cfg["require_briefs"] is False and cfg["mode"] == "PAPER"
    assert (out / "agent.db").exists()


def test_import_csv(tmp_state):
    csv = tmp_state / "c.csv"
    csv.write_text("Symbol,Timestamp,Open,High,Low,Close,Volume\n"
                   "infy,2026-12-21 09:15,100,101,99,100.5,1000\n"
                   "INFY,2026-12-21 09:20,100.5,101,100,100.8,900\n"
                   "INFY,bad,1,1,1,1,1\n")
    env = {**os.environ, "TRADING_STATE_DIR": str(tmp_state / "state")}
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "import_candles.py"), str(csv)],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0 and "Imported 2" in r.stdout and "skipped 1" in r.stdout
