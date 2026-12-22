"""SQLite journal: every agent event and every tool call, queryable with SQL.

state/agent.db
  events(id, ts, day, event, symbol, data)            -- entries, exits, rejections, blocks
  tool_calls(id, ts, day, session_id, tool_name, input, output, is_error)
  snapshots(id, ts, day, symbol, data)                -- indicator results computed by code
  daily_plans(id, ts, day, revision, data)            -- pre-market plan and its revisions
  proposals(id, ts, day, symbol, status, data, violations, executed_at)
  briefs(id, ts, day, symbol, revision, data)         -- research briefs per stock per day
  candles(symbol, ts, open, high, low, close, volume) -- every candle seen, for replay/backtests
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
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    day TEXT NOT NULL,
    symbol TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS daily_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    day TEXT NOT NULL,
    revision INTEGER NOT NULL,
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS daily_plans_day ON daily_plans(day, revision);
CREATE TABLE IF NOT EXISTS proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    day TEXT NOT NULL,
    symbol TEXT NOT NULL,
    status TEXT NOT NULL,          -- approved | rejected | executed | failed
    data TEXT NOT NULL,
    violations TEXT NOT NULL,
    executed_at TEXT
);
CREATE TABLE IF NOT EXISTS briefs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    day TEXT NOT NULL,
    symbol TEXT NOT NULL,
    revision INTEGER NOT NULL,
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS briefs_day ON briefs(day, symbol, revision);
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    day TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS lessons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    source_day TEXT NOT NULL,
    text TEXT NOT NULL,
    evidence TEXT NOT NULL,
    status TEXT NOT NULL,              -- proposed / approved / rejected / retired
    decided_at TEXT,
    note TEXT
);
CREATE TABLE IF NOT EXISTS history_lookups (
    ts TEXT NOT NULL,
    day TEXT NOT NULL,
    symbol TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS candles (
    symbol TEXT NOT NULL,
    ts TEXT NOT NULL,
    open REAL, high REAL, low REAL, close REAL, volume REAL,
    PRIMARY KEY (symbol, ts)
);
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


# ---------------------------------------------------------------- snapshots

def add_snapshot(ts: str, symbol: str, data: dict) -> int:
    with closing(connect()) as conn, conn:
        cur = conn.execute("INSERT INTO snapshots (ts, day, symbol, data) VALUES (?, ?, ?, ?)",
                           (ts, ts[:10], symbol.upper(), json.dumps(data)))
        return cur.lastrowid


def get_snapshot(snapshot_id: int) -> dict | None:
    with closing(connect()) as conn:
        row = conn.execute("SELECT ts, symbol, data FROM snapshots WHERE id = ?", (snapshot_id,)).fetchone()
    if not row:
        return None
    return {"id": snapshot_id, "ts": row[0], "symbol": row[1], **json.loads(row[2])}


# ---------------------------------------------------------------- daily plans

def get_plan(day: str) -> dict | None:
    with closing(connect()) as conn:
        row = conn.execute("SELECT revision, ts, data FROM daily_plans WHERE day = ? "
                           "ORDER BY revision DESC LIMIT 1", (day,)).fetchone()
    if not row:
        return None
    return {**json.loads(row[2]), "revision": row[0], "saved_at": row[1]}


def save_plan(ts: str, plan: dict) -> int:
    day = ts[:10]
    with closing(connect()) as conn, conn:
        rev = conn.execute("SELECT COALESCE(MAX(revision), 0) + 1 FROM daily_plans WHERE day = ?",
                           (day,)).fetchone()[0]
        conn.execute("INSERT INTO daily_plans (ts, day, revision, data) VALUES (?, ?, ?, ?)",
                     (ts, day, rev, json.dumps(plan)))
    return rev


# ---------------------------------------------------------------- proposals

def add_proposal(ts: str, proposal: dict, violations: list[str]) -> int:
    status = "rejected" if violations else "approved"
    with closing(connect()) as conn, conn:
        cur = conn.execute(
            "INSERT INTO proposals (ts, day, symbol, status, data, violations) VALUES (?, ?, ?, ?, ?, ?)",
            (ts, ts[:10], str(proposal.get("symbol", "?")).upper(), status,
             json.dumps(proposal), json.dumps(violations)))
        return cur.lastrowid


def get_proposal(proposal_id: int) -> dict | None:
    with closing(connect()) as conn:
        row = conn.execute("SELECT ts, status, data, violations, executed_at FROM proposals WHERE id = ?",
                           (proposal_id,)).fetchone()
    if not row:
        return None
    return {"id": proposal_id, "ts": row[0], "status": row[1], "proposal": json.loads(row[2]),
            "violations": json.loads(row[3]), "executed_at": row[4]}


def set_proposal_status(proposal_id: int, status: str, ts: str | None = None, violations=None) -> None:
    with closing(connect()) as conn, conn:
        if violations is not None:
            conn.execute("UPDATE proposals SET status = ?, executed_at = ?, violations = ? WHERE id = ?",
                         (status, ts, json.dumps(violations), proposal_id))
        else:
            conn.execute("UPDATE proposals SET status = ?, executed_at = ? WHERE id = ?",
                         (status, ts, proposal_id))


# ---------------------------------------------------------------- briefs

def save_brief(ts: str, symbol: str, brief: dict) -> int:
    day, symbol = ts[:10], symbol.upper()
    with closing(connect()) as conn, conn:
        rev = conn.execute("SELECT COALESCE(MAX(revision), 0) + 1 FROM briefs WHERE day = ? AND symbol = ?",
                           (day, symbol)).fetchone()[0]
        conn.execute("INSERT INTO briefs (ts, day, symbol, revision, data) VALUES (?, ?, ?, ?, ?)",
                     (ts, day, symbol, rev, json.dumps(brief)))
    return rev


def get_briefs(day: str) -> dict[str, dict]:
    """Latest brief per symbol for the day."""
    with closing(connect()) as conn:
        rows = conn.execute(
            "SELECT b.symbol, b.revision, b.ts, b.data FROM briefs b JOIN "
            "(SELECT symbol, MAX(revision) r FROM briefs WHERE day = ? GROUP BY symbol) m "
            "ON b.symbol = m.symbol AND b.revision = m.r WHERE b.day = ?", (day, day)).fetchall()
    return {sym: {**json.loads(data), "revision": rev, "saved_at": ts} for sym, rev, ts, data in rows}


# ---------------------------------------------------------------- candles

def record_candles(symbol: str, bars: list[tuple]) -> int:
    """bars: (iso_ts, open, high, low, close, volume). Existing rows are updated."""
    rows = [(symbol.upper(), *b) for b in bars if b and b[0]]
    if not rows:
        return 0
    with closing(connect()) as conn, conn:
        conn.executemany("INSERT OR REPLACE INTO candles (symbol, ts, open, high, low, close, volume) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    return len(rows)


def get_candles(symbol: str, day: str) -> list[tuple]:
    with closing(connect()) as conn:
        return conn.execute("SELECT ts, open, high, low, close, volume FROM candles "
                            "WHERE symbol = ? AND substr(ts, 1, 10) = ? ORDER BY ts",
                            (symbol.upper(), day)).fetchall()


# ---------------------------------------------------------------- reflection and memory

def save_review(ts: str, day: str, review: dict) -> int:
    with closing(connect()) as conn, conn:
        return conn.execute("INSERT INTO reviews (ts, day, data) VALUES (?, ?, ?)",
                            (ts, day, json.dumps(review))).lastrowid


def get_review(day: str) -> dict | None:
    with closing(connect()) as conn:
        row = conn.execute("SELECT ts, data FROM reviews WHERE day = ? ORDER BY id DESC LIMIT 1", (day,)).fetchone()
    return {**json.loads(row[1]), "saved_at": row[0]} if row else None


def add_lesson(ts: str, source_day: str, text: str, evidence: list) -> int:
    with closing(connect()) as conn, conn:
        return conn.execute("INSERT INTO lessons (ts, source_day, text, evidence, status) VALUES (?, ?, ?, ?, 'proposed')",
                            (ts, source_day, text, json.dumps(evidence))).lastrowid


def get_lessons(status: str | None = None) -> list[dict]:
    q = "SELECT id, ts, source_day, text, evidence, status, decided_at, note FROM lessons"
    args: tuple = ()
    if status:
        q += " WHERE status = ?"
        args = (status,)
    with closing(connect()) as conn:
        rows = conn.execute(q + " ORDER BY id", args).fetchall()
    return [{"id": r[0], "ts": r[1], "source_day": r[2], "text": r[3], "evidence": json.loads(r[4]),
             "status": r[5], "decided_at": r[6], "note": r[7]} for r in rows]


def set_lesson_status(lesson_id: int, status: str, ts: str, note: str | None = None) -> bool:
    with closing(connect()) as conn, conn:
        cur = conn.execute("UPDATE lessons SET status = ?, decided_at = ?, note = ? WHERE id = ?",
                           (status, ts, note, lesson_id))
        return cur.rowcount == 1


def add_history_lookup(ts: str, symbol: str) -> None:
    with closing(connect()) as conn, conn:
        conn.execute("INSERT INTO history_lookups (ts, day, symbol) VALUES (?, ?, ?)", (ts, ts[:10], symbol.upper()))


def last_history_lookup(symbol: str, day: str) -> str | None:
    with closing(connect()) as conn:
        row = conn.execute("SELECT MAX(ts) FROM history_lookups WHERE day = ? AND symbol = ?",
                           (day, symbol.upper())).fetchone()
    return row[0] if row else None
