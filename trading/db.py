"""SQLite journal: every agent event and every tool call, queryable with SQL.

state/agent.db
  events(id, ts, day, event, symbol, data)            -- entries, exits, rejections, blocks
  tool_calls(id, ts, day, session_id, tool_name, input, output, is_error)
"""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

MAX_OUTPUT_CHARS = 4000

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    day TEXT NOT NULL,
    event TEXT NOT NULL,
    symbol TEXT,
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_day ON events(day);
CREATE INDEX IF NOT EXISTS events_symbol ON events(symbol, day);
CREATE TABLE IF NOT EXISTS tool_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    day TEXT NOT NULL,
    session_id TEXT,
    tool_name TEXT NOT NULL,
    input TEXT,
    output TEXT,
    is_error INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS tool_calls_day ON tool_calls(day, tool_name);
"""


def db_path() -> Path:
    base = Path(os.environ.get("TRADING_STATE_DIR", Path(__file__).resolve().parent.parent / "state"))
    return base / "agent.db"


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    return conn


def _symbol_of(event: dict) -> str | None:
    for key in ("position", "trade", "order"):
        sub = event.get(key)
        if isinstance(sub, dict) and sub.get("symbol"):
            return str(sub["symbol"]).upper()
    return event.get("symbol")


def add_event(event: dict) -> None:
    """event must have "ts" (ISO, IST) and "event"."""
    with closing(connect()) as conn, conn:
        conn.execute(
            "INSERT INTO events (ts, day, event, symbol, data) VALUES (?, ?, ?, ?, ?)",
            (event["ts"], event["ts"][:10], event["event"], _symbol_of(event), json.dumps(event)),
        )


def add_tool_call(ts: str, session_id: str | None, tool_name: str, tool_input, output, is_error: bool) -> None:
    out = output if isinstance(output, str) else json.dumps(output, default=str)
    if out is not None and len(out) > MAX_OUTPUT_CHARS:
        out = out[:MAX_OUTPUT_CHARS] + f"... [{len(out) - MAX_OUTPUT_CHARS} chars cut]"
    with closing(connect()) as conn, conn:
        conn.execute(
            "INSERT INTO tool_calls (ts, day, session_id, tool_name, input, output, is_error) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (ts, ts[:10], session_id, tool_name, json.dumps(tool_input, default=str), out, int(bool(is_error))),
        )


def load_events(path: Path | None = None) -> list[dict]:
    path = path or db_path()
    if not path.exists():
        return []
    with closing(connect(path)) as conn:
        rows = conn.execute("SELECT data FROM events ORDER BY id").fetchall()
    return [json.loads(r[0]) for r in rows]


def tool_call_stats(day: str, path: Path | None = None) -> list[dict]:
    """Calls and errors per tool for one day (for evaluating tool use)."""
    path = path or db_path()
    if not path.exists():
        return []
    with closing(connect(path)) as conn:
        rows = conn.execute(
            "SELECT tool_name, COUNT(*), SUM(is_error) FROM tool_calls WHERE day = ? "
            "GROUP BY tool_name ORDER BY COUNT(*) DESC", (day,)).fetchall()
    return [{"tool": t, "calls": c, "errors": e or 0} for t, c, e in rows]
