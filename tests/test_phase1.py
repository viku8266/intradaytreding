"""Phase 1: SQLite journal, tool-call logging, data freshness, previous-day seeding."""
import json
import os
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from trading import core, db, indicators  # noqa: E402

NOW = datetime(2026, 12, 21, 10, 0, tzinfo=core.IST)


@pytest.fixture(autouse=True)
def tmp_state(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADING_STATE_DIR", str(tmp_path / "state"))
    return tmp_path / "state"


@pytest.fixture
def cfg():
    return core.load_config()


def order(**kw):
    o = dict(symbol="INFY", side="BUY", quantity=5, entry_price=1500.0, stop_loss=1485.0,
             target=1530.0, reason="t", data_as_of="2026-12-21T09:55:00+05:30")
    o.update(kw)
    return o


@pytest.mark.parametrize("value,ok", [
    ("2026-12-21T09:55:00+05:30", True),
    ("2026-12-21 09:52:00", True),                 # no zone -> IST
    (int(datetime(2026, 12, 21, 9, 58, tzinfo=core.IST).timestamp()), True),         # epoch s
    (int(datetime(2026, 12, 21, 9, 58, tzinfo=core.IST).timestamp() * 1000), True),  # epoch ms
    ("2026-12-21T04:25:00Z", True),                # 09:55 IST in UTC
    ("2026-12-21T09:30:00+05:30", False),          # 30 min old
    ("2026-12-21T10:30:00+05:30", False),          # future
    (None, False),
    ("yesterday", False),
])
def test_data_freshness(cfg, value, ok):
    assert (core.data_age_problem(cfg, value, NOW) is None) == ok


def test_entry_refused_on_stale_data(cfg):
    s = core.load_state(NOW)
    v = core.check_entry(cfg, s, order(data_as_of="2026-12-21T09:20:00+05:30"), NOW)
    assert any("stale data" in x for x in v)
    v = core.check_entry(cfg, s, {k: val for k, val in order().items() if k != "data_as_of"}, NOW)
    assert any("stale data" in x for x in v)


def test_exits_skip_stale_symbols(cfg):
    s = core.load_state(NOW)
    assert core.enter_trade(cfg, s, order(), NOW)["ok"]
    r = core.check_exits(cfg, s, {"INFY": {"ltp": 1480, "as_of": "2026-12-21T09:00:00+05:30"}}, NOW)
    assert r["actions"] == [] and "INFY" in r["stale_data"] and "INFY" in r["open_positions"]


def test_events_go_to_sqlite_and_jsonl(cfg, tmp_state):
    s = core.load_state(NOW)
    core.enter_trade(cfg, s, order(), NOW)
    core.check_exits(cfg, s, {"INFY": {"ltp": 1531, "as_of": "2026-12-21T09:58:00+05:30"}}, NOW)
    events = db.load_events()
    assert [e["event"] for e in events] == ["entry", "exit"]
    with sqlite3.connect(tmp_state / "agent.db") as conn:
        assert conn.execute("SELECT symbol FROM events WHERE event='exit'").fetchone()[0] == "INFY"
    assert len((tmp_state / "journal.jsonl").read_text().splitlines()) == 2

    import dashboard
    assert dashboard.daily_summary(dashboard.load_journal())[0]["trades"] == 1


def _hook(script, payload, env):
    return subprocess.run([sys.executable, str(ROOT / "hooks" / script)], input=json.dumps(payload),
                          capture_output=True, text=True, env=env)


def test_tool_call_logging_hook(tmp_state):
    env = {**os.environ, "TRADING_STATE_DIR": str(tmp_state)}
    r = _hook("log_tool_call.py", {"session_id": "s1", "tool_name": "mcp__groww__get_ltp",
                                   "tool_input": {"symbol": "INFY"}, "tool_response": {"ltp": 1500}}, env)
    assert r.returncode == 0
    _hook("log_tool_call.py", {"tool_name": "mcp__paper__enter_trade", "tool_input": {},
                               "tool_response": {"ok": False, "violations": ["x"]}}, env)
    _hook("log_tool_call.py", {"tool_name": "Bash", "tool_input": {}, "tool_response": "y" * 10000}, env)
    assert _hook("log_tool_call.py", "not json at all", env).returncode == 0   # never blocks
    rows = sqlite3.connect(tmp_state / "agent.db").execute(
        "SELECT tool_name, input, is_error, length(output) FROM tool_calls ORDER BY id").fetchall()
    assert rows[0][:3] == ("mcp__groww__get_ltp", '{"symbol": "INFY"}', 0)
    assert rows[1][2] == 1
    assert rows[2][3] < 4100
    day = rows and sqlite3.connect(tmp_state / "agent.db").execute("SELECT day FROM tool_calls").fetchone()[0]
    assert {"tool": "mcp__groww__get_ltp", "calls": 1, "errors": 0} in db.tool_call_stats(day)


def test_blocked_groww_order_is_journaled(tmp_state):
    env = {**os.environ, "TRADING_STATE_DIR": str(tmp_state)}
    r = _hook("risk_guard.py", {"tool_name": "mcp__groww__place_order", "tool_input": {"qty": 1}}, env)
    assert r.returncode == 2
    assert db.load_events()[-1]["event"] == "hook_blocked"


def _candles(n, start=1500.0, step=1.0, t0=0):
    out, p = [], start
    for i in range(n):
        o, c = p, p + step * (1 if i % 4 else -0.5)
        out.append([t0 + i * 300, o, max(o, c) + 0.5, min(o, c) - 0.5, c, 1000 + i])
        p = c
    return out


def test_previous_day_seeds_indicators_early():
    t_prev = int(datetime(2026, 12, 21, 9, 15, tzinfo=core.IST).timestamp())
    t_today = int(datetime(2026, 12, 22, 9, 15, tzinfo=core.IST).timestamp())
    prev = _candles(75, t0=t_prev)                          # previous day, full session
    today = _candles(3, start=prev[-1][4], t0=t_today)      # 09:15, 09:20, 09:25
    early = indicators.summarize(today, prev)
    assert "error" not in early
    assert early["ema21"] is not None and early["bars_today"] == 3 and early["bars_prev_day"] == 75
    assert early["last_candle_time"].startswith("2026-12-22T09:25")
    # VWAP and day range come from today only
    assert early["day_low"] >= min(c[3] for c in today)
    assert "error" in indicators.summarize(today)           # without the previous day: not enough
    assert "error" in indicators.summarize(today[:2], prev) # need 3 candles today
