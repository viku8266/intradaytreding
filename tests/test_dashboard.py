import json

import dashboard

EVENTS = [
    {"ts": "2026-12-21T10:05:00+05:30", "event": "entry", "charges": 12.5,
     "position": {"symbol": "SBIN", "side": "BUY", "quantity": 10}},
    {"ts": "2026-12-21T11:00:00+05:30", "event": "exit", "charges": 12.6,
     "trade": {"symbol": "SBIN", "side": "BUY", "quantity": 10, "entry_price": 800,
               "exit_price": 812, "pnl": 120.0, "exit_reason": "target",
               "closed_at": "2026-12-21T11:00:00+05:30", "reason": "<b>pullback</b>"}},
    {"ts": "2026-12-22T09:40:00+05:30", "event": "entry_rejected", "violations": ["x"]},
    {"ts": "2026-12-22T10:00:00+05:30", "event": "entry", "charges": 10},
    {"ts": "2026-12-22T10:30:00+05:30", "event": "exit", "charges": 10,
     "trade": {"symbol": "INFY", "side": "SELL", "pnl": -80.0}},
]


def test_daily_summary():
    rows = dashboard.daily_summary(EVENTS)
    assert [r["date"] for r in rows] == ["2026-12-21", "2026-12-22"]
    assert rows[0]["net_pnl"] == round(120 - 25.1, 2)
    assert rows[0]["wins"] == 1 and rows[1]["losses"] == 1 and rows[1]["rejected"] == 1
    assert rows[1]["cumulative_net"] == round(94.9 - 100, 2)


def test_journal_skips_bad_lines(tmp_path):
    p = tmp_path / "journal.jsonl"
    p.write_text(json.dumps(EVENTS[0]) + "\n{broken\n\n")
    assert len(dashboard.load_journal(p)) == 1


def test_html_escapes_and_renders():
    page = dashboard.render_html(EVENTS, None)
    assert "<b>pullback</b>" not in page and "&lt;b&gt;pullback" in page
    assert "Daily report" in page
    assert "No paper trades" in dashboard.text_report([])
