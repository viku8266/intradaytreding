"""Phase 5: history lookup before proposals, end-of-day review, lessons."""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from trading import core, db, metrics, plans, proposals, research, review  # noqa: E402

PRE = datetime(2026, 12, 21, 9, 0, tzinfo=core.IST)
NOW = datetime(2026, 12, 21, 10, 0, tzinfo=core.IST)
AFTER = datetime(2026, 12, 21, 15, 40, tzinfo=core.IST)
NSE = "https://www.nseindia.com/companies-listing/corporate-filings-announcements"
SNAP = {"last_candle_time": "2026-12-21T09:55+05:30", "last_close": 1500.0, "last_candle": "green",
        "vwap": 1495.0, "ema9": 1499.0, "ema21": 1496.0, "rsi14": 60.0, "atr14": 3.0,
        "day_high": 1510.0, "day_low": 1490.0, "low_last3": 1499.5, "high_last3": 1502.0,
        "volume_vs_avg20": 1.2, "trend": "up", "bars_today": 9, "bars_prev_day": 75}


@pytest.fixture(autouse=True)
def tmp_state(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADING_STATE_DIR", str(tmp_path / "state"))
    return tmp_path / "state"


@pytest.fixture
def cfg():
    return core.load_config()


def setup_day(cfg, day_pre=PRE):
    research.save(cfg, {"symbol": "INFY", "trade_today": True, "summary": "INFY: nothing unusual today",
                        "allowed_sides": "long", "sources_checked": [NSE]}, day_pre)
    assert plans.save(cfg, {"regime": "trending_up", "max_trades": 2, "symbols": [
        {"symbol": "INFY", "tradeable": True, "allowed_setups": ["trend_pullback"], "sides": "long"}]}, day_pre)["ok"]


def proposal(now, **kw):
    sid = db.add_snapshot(now.isoformat(), "INFY", {**SNAP, "last_candle_time": (now - timedelta(minutes=5)).isoformat()})
    p = dict(symbol="INFY", side="BUY", setup="trend_pullback", quantity=6, entry_price=1500.0, stop_loss=1496.0,
             target=1508.0, snapshot_id=sid, confidence="medium", reason="trend up, pullback to EMA9, RSI 60")
    p.update(kw)
    return p


def one_winning_trade(cfg):
    """INFY long 10:00, target hit 10:20; candles stored so excursions can be computed."""
    setup_day(cfg)
    r = proposals.propose(cfg, core.load_state(NOW), proposal(NOW), NOW)
    assert not r["ok"] and any("lookup_history" in v for v in r["violations"])
    review.history(cfg, "INFY", "trend_pullback", "BUY", NOW)
    r = proposals.propose(cfg, core.load_state(NOW), proposal(NOW), NOW)
    assert r["ok"], r
    assert proposals.execute(cfg, core.load_state(NOW), r["proposal_id"], NOW.replace(second=30))["ok"]
    t = NOW.replace(minute=20)
    out = core.check_exits(cfg, core.load_state(t), {"INFY": {"ltp": 1508.5, "high": 1509, "low": 1503,
                                                               "as_of": t.isoformat()}}, t)
    base = datetime(2026, 12, 21, 9, 15, tzinfo=core.IST)
    bars = []
    for i in range(70):
        ts = (base + timedelta(minutes=5 * i)).isoformat(timespec="minutes")
        hi = 1512.0 if i == 12 else 1501.0          # 10:15 candle reaches the target; later 1512
        bars.append((ts, 1500.0, hi if i <= 12 else 1513.0 if i == 20 else 1501, 1498.0, 1500.5, 1000))
    db.record_candles("INFY", bars)
    return r["proposal_id"]


def good_review(pid, **kw):
    r = {"summary": "One clean pullback trade in INFY hit its target; no other setups met the rules.",
         "went_well": ["waited for the pullback"], "mistakes": [],
         "trade_verdicts": [{"trade_id": pid, "verdict": "good_trade", "why": "all rules met, target hit"}],
         "lessons_checked": [],
         "proposed_lessons": [{"text": "INFY pullbacks to EMA9 before 10:30 have worked; prefer them over late-day setups.",
                               "evidence": [pid]}]}
    r.update(kw)
    return r


def test_history_lookup_required_and_expires(cfg):
    setup_day(cfg)
    review.history(cfg, "INFY", None, None, NOW - timedelta(minutes=45))
    v = proposals.propose(cfg, core.load_state(NOW), proposal(NOW), NOW)["violations"]
    assert any("lookup_history" in x for x in v)
    assert review.history_checked({**cfg, "require_history_lookup": False}, "INFY", NOW) == []


def test_facts_and_excursions(cfg):
    pid = one_winning_trade(cfg)
    f = review.facts(cfg, "2026-12-21")
    t = f["trades"][0]
    assert t["trade_id"] == pid and t["exit_reason"] == "target" and t["net"] < t["pnl"]
    assert t["max_favorable_r"] >= 2 and "ran_further_after_target_r" in t
    assert f["plan"]["regime"] == "trending_up" and f["briefs"]["INFY"]["trade_today"]
    assert f["proposals"]["rejections_by_type"] == {"planning: skipped history lookup": 1}


def test_review_rules(cfg):
    pid = one_winning_trade(cfg)
    r = review.save(cfg, good_review(pid), NOW.replace(hour=14))
    assert not r["ok"] and "after the market closes" in r["errors"][0]
    r = review.save(cfg, good_review(pid, trade_verdicts=[]), AFTER)
    assert not r["ok"] and "missing" in r["errors"][0]
    bad = good_review(pid, mistakes=[{"trade_id": 999, "category": "chased_price", "what": "chased TCS"}])
    r = review.save(cfg, bad, AFTER)
    assert not r["ok"] and any("999" in e and "isn't in the journal" in e for e in r["errors"])
    sneaky = good_review(pid, proposed_lessons=[{"text": "Increase risk_per_trade to 2% on trending days", "evidence": [pid]}])
    r = review.save(cfg, sneaky, AFTER)
    assert not r["ok"] and any("risk limits or controls" in e for e in r["errors"])
    no_ev = good_review(pid, proposed_lessons=[{"text": "Prefer early-session pullbacks in IT stocks", "evidence": []}])
    assert not review.save(cfg, no_ev, AFTER)["ok"]
    assert [e["event"] for e in db.load_events()].count("review_rejected") == 5


def test_lesson_lifecycle_and_next_day(cfg, tmp_state):
    pid = one_winning_trade(cfg)
    r = review.save(cfg, good_review(pid), AFTER)
    assert r["ok"] and r["review"]["proposed_lesson_ids"] == [1]
    assert db.get_lessons("approved") == []                     # proposed only, not used yet
    # Claude (no terminal) can't approve
    env = {**os.environ, "TRADING_STATE_DIR": str(tmp_state)}
    out = subprocess.run([sys.executable, str(ROOT / "tools" / "lessons.py"), "approve", "1"],
                         capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)
    assert out.returncode == 2 and "terminal" in out.stdout
    db.set_lesson_status(1, "approved", AFTER.isoformat())        # what the human's approve does
    # next day: lesson appears in the history lookup and must be checked in the review
    day2 = AFTER + timedelta(days=1)
    h = review.history(cfg, "INFY", "trend_pullback", "BUY", day2.replace(hour=10))
    assert h["this_stock"]["trades"] == 1 and h["this_stock"]["win_rate_pct"] == 100.0
    assert h["approved_lessons"][0]["id"] == 1
    r = review.save(cfg, {"summary": "No trades today; no setup met the rules in INFY or the others.",
                          "trade_verdicts": [], "lessons_checked": []}, day2)
    assert not r["ok"] and "missing lessons [1]" in r["errors"][0]
    r = review.save(cfg, {"summary": "No trades today; no setup met the rules in INFY or the others.",
                          "lessons_checked": [{"lesson_id": 1, "followed": "not_relevant", "note": "no setups"}]}, day2)
    assert r["ok"]
    m = metrics.evaluate("2026-12-21", "2026-12-22")
    assert m["reflection"]["days_reviewed"] == 2 and m["reflection"]["lessons"] == {"approved": 1}


def test_lessons_cli_list_and_review_cli(cfg, tmp_state):
    pid = one_winning_trade(cfg)
    review.save(cfg, good_review(pid), AFTER)
    env = {**os.environ, "TRADING_STATE_DIR": str(tmp_state)}
    out = subprocess.run([sys.executable, str(ROOT / "tools" / "lessons.py"), "list"], capture_output=True, text=True, env=env)
    assert "#1 [proposed]" in out.stdout
    out = subprocess.run([sys.executable, str(ROOT / "tools" / "review.py"), "--day", "2026-12-21"],
                         capture_output=True, text=True, env=env)
    assert out.returncode == 0 and "good_trade" in out.stdout and "Proposed lessons [1]" in out.stdout


def test_settings_deny_lesson_approval():
    s = json.loads((ROOT / ".claude" / "settings.json").read_text())
    assert any("lessons.py approve" in d for d in s["permissions"]["deny"])
