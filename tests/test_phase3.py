"""Phase 3: research briefs, their effect on plan and proposals, web block, candle recording."""
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from trading import core, db, indicators, plans, proposals, research  # noqa: E402

PRE = datetime(2026, 12, 21, 9, 0, tzinfo=core.IST)
NOW = datetime(2026, 12, 21, 10, 0, tzinfo=core.IST)
NSE = "https://www.nseindia.com/companies-listing/corporate-filings-announcements"


@pytest.fixture(autouse=True)
def tmp_state(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADING_STATE_DIR", str(tmp_path / "state"))
    return tmp_path / "state"


@pytest.fixture
def cfg():
    return core.load_config()


def brief(**kw):
    b = {"symbol": "INFY", "trade_today": True, "summary": "IT sector firm, no company events this week",
         "events": [{"type": "results", "date": "2027-01-14", "source": NSE}],
         "news": [{"headline": "Peer wins large deal", "sentiment": "positive", "published": "2026-12-20",
                   "source": "https://economictimes.indiatimes.com/tech/story.cms"}],
         "levels": {"prev_high": 1512, "prev_low": 1488, "prev_close": 1500},
         "gap_pct": 0.4, "allowed_sides": "long", "sources_checked": [NSE]}
    b.update(kw)
    return b


def test_valid_brief_saved(cfg):
    r = research.save(cfg, brief(), PRE)
    assert r["ok"] and r["revision"] == 1
    got = db.get_briefs("2026-12-21")["INFY"]
    assert got["trade_today"] and got["news"][0]["sentiment"] == "positive"


@pytest.mark.parametrize("change,needle", [
    ({"sources_checked": []}, "sources_checked"),
    ({"news": [{"headline": "Rumour", "sentiment": "positive", "source": "https://randomblog.example/x"}]},
     "not in research_domains"),
    ({"news": [{"headline": "No link", "sentiment": "positive"}]}, "not a web link"),
    ({"events": [{"type": "results", "date": "2026-12-21", "source": NSE}]}, "results"),
    ({"flags": {"asm": True}}, "surveillance"),
    ({"gap_pct": -2.6}, "gapped"),
    ({"symbol": "YESBANK"}, "watchlist"),
    ({"summary": ""}, "summary"),
    ({"events": [{"type": "party", "date": "2027-01-01", "source": NSE}]}, "event type"),
])
def test_brief_rules(cfg, change, needle):
    r = research.save(cfg, brief(**change), PRE)
    assert not r["ok"] and any(needle in e for e in r["errors"]), r


def test_event_today_ok_when_not_trading(cfg):
    r = research.save(cfg, brief(trade_today=False, events=[{"type": "results", "date": "2026-12-21", "source": NSE}]), PRE)
    assert r["ok"]


def test_subdomains_allowed(cfg):
    assert research.source_ok(cfg, "https://archives.nseindia.com/a.pdf") is None
    assert research.source_ok(cfg, "https://nseindia.com.evil.example/a") is not None


def test_plan_needs_briefs_and_respects_sides(cfg):
    plan = {"regime": "trending_up", "max_trades": 2, "symbols": [
        {"symbol": "INFY", "tradeable": True, "allowed_setups": ["trend_pullback"], "sides": "both"}]}
    r = plans.save(cfg, plan, PRE)
    assert not r["ok"] and "no research brief" in r["errors"][0]
    research.save(cfg, brief(), PRE)                          # brief allows long only
    r = plans.save(cfg, plan, PRE)
    assert not r["ok"] and "beyond the brief" in r["errors"][0]
    plan["symbols"][0]["sides"] = "long"
    assert plans.save(cfg, plan, PRE)["ok"]


def test_brief_tightened_after_plan_blocks_proposal(cfg):
    research.save(cfg, brief(allowed_sides="both"), PRE)
    plans.save(cfg, {"regime": "trending_up", "max_trades": 2, "symbols": [
        {"symbol": "INFY", "tradeable": True, "allowed_setups": ["trend_pullback"], "sides": "long"}]}, PRE)
    late = NOW.replace(minute=0)
    assert research.save(cfg, brief(trade_today=False, summary="Fresh negative news: stand aside"), late)["ok"]
    sid = db.add_snapshot(NOW.isoformat(), "INFY", {"last_candle_time": "2026-12-21T09:55+05:30"})
    v = proposals.propose(cfg, core.load_state(NOW), dict(
        symbol="INFY", side="BUY", setup="trend_pullback", quantity=1, entry_price=1500, stop_loss=1496,
        target=1508, snapshot_id=sid, confidence="low", reason="testing the brief block"), NOW)["violations"]
    assert any("brief says not to trade" in x for x in v)
    # and it can't be switched back on during the session
    r = research.save(cfg, brief(), NOW)
    assert not r["ok"] and "after the open" in r["errors"][0]


def _hook(payload, env):
    return subprocess.run([sys.executable, str(ROOT / "hooks" / "risk_guard.py")], input=json.dumps(payload),
                          capture_output=True, text=True, env=env)


def test_web_blocked_only_during_market(tmp_state, tmp_path):
    cfg = core.load_config()
    env = {**os.environ, "TRADING_STATE_DIR": str(tmp_state)}
    phase = core.session_phase(cfg, core.now_ist())
    r = _hook({"tool_name": "WebSearch", "tool_input": {"query": "INFY news"}}, env)
    if phase in ("opening", "entry_window", "manage_only", "square_off"):
        assert r.returncode == 2 and "market hours" in r.stderr
    else:
        assert r.returncode == 0
    # force "market hours" with a config whose session covers the whole day, every day
    always = {**cfg, "market_open": "00:00", "entry_start": "00:01", "entry_end": "23:58",
              "square_off": "23:59", "market_close": "23:59", "holidays": []}
    cfg_file = tmp_path / "always.json"
    cfg_file.write_text(json.dumps(always))
    env["TRADING_CONFIG"] = str(cfg_file)
    if core.now_ist().weekday() < 5:
        r = _hook({"tool_name": "WebFetch", "tool_input": {"url": "https://www.nseindia.com"}}, env)
        assert r.returncode == 2
    always["block_web_during_market"] = False
    cfg_file.write_text(json.dumps(always))
    assert _hook({"tool_name": "WebFetch", "tool_input": {}}, env).returncode == 0


def test_candles_recorded_without_duplicates():
    t0 = int(datetime(2026, 12, 21, 9, 15, tzinfo=core.IST).timestamp())
    candles = [[t0 + i * 300, 100 + i, 101 + i, 99 + i, 100.5 + i, 1000] for i in range(5)]
    rows = indicators.to_rows(candles + [["garbage"]])
    assert len(rows) == 5 and rows[0][0] == "2026-12-21T09:15+05:30"
    db.record_candles("infy", rows)
    db.record_candles("INFY", rows[-2:])            # same candles again
    assert len(db.get_candles("INFY", "2026-12-21")) == 5
