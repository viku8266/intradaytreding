#!/usr/bin/env python3
"""Replay a recorded trading day through the agent with a simulated clock.

    .venv/bin/python tools/replay.py --day 2026-12-21
    .venv/bin/python tools/replay.py --day 2026-12-21 --dry-run      # show the steps only

It copies that day's (and the previous day's) recorded candles into a fresh
replay folder, starts the clock at the plan time, then for every 5-minute step
runs one agent cycle (`claude -p ...` with the replay MCP servers) and moves
the clock on. The stand-in `groww` server only serves candles that had finished
by the simulated time. Research briefs aren't required in a replay (there's no
web history), so the plan is made from market data alone.

Cost: about 70 agent runs per day replayed (one per cycle), on your Claude plan.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DEFAULT_AGENT = "claude -p {prompt} --mcp-config {mcp_config} --strict-mcp-config"
PLAN_PROMPT = ("This is a REPLAY of {day} with a simulated clock. Web research is not available and "
               "research briefs are not required. Make today's plan per CLAUDE.md section A, using "
               "the groww tools for candles.")
CYCLE_PROMPT = "This is a REPLAY of {day}. Run one trading cycle per CLAUDE.md section B."


def setup(day: str, symbols: list[str], source_db: Path, out: Path, force: bool) -> dict:
    from trading import core

    if out.exists():
        if not force:
            raise SystemExit(f"{out} exists; use --force to replace it")
        shutil.rmtree(out)
    out.mkdir(parents=True)
    src = sqlite3.connect(f"file:{source_db}?mode=ro", uri=True)
    prev = src.execute("SELECT MAX(substr(ts, 1, 10)) FROM candles WHERE substr(ts, 1, 10) < ?", (day,)).fetchone()[0]
    days = [d for d in (prev, day) if d]
    marks = ",".join("?" * len(symbols))
    dmarks = ",".join("?" * len(days))
    rows = src.execute(f"SELECT symbol, ts, open, high, low, close, volume FROM candles WHERE symbol IN ({marks}) "
                       f"AND substr(ts, 1, 10) IN ({dmarks})", [*symbols, *days]).fetchall()
    src.close()
    if not any(r[1].startswith(day) for r in rows):
        raise SystemExit(f"no recorded candles for {day} in {source_db}")

    os.environ["TRADING_STATE_DIR"] = str(out)
    from trading import db
    with db.closing(db.connect()) as conn, conn:
        conn.executemany("INSERT OR REPLACE INTO candles VALUES (?, ?, ?, ?, ?, ?, ?)", rows)

    cfg = core.load_config()
    cfg.update({"require_briefs": False, "mode": "PAPER"})
    (out / "config.json").write_text(json.dumps(cfg, indent=2))
    mcp = {"mcpServers": {
        "paper": {"command": sys.executable, "args": [str(ROOT / "paper_server.py")]},
        "groww": {"command": sys.executable, "args": [str(ROOT / "replay_server.py")]}}}
    (out / "replay.mcp.json").write_text(json.dumps(mcp, indent=2))
    return {"previous_day": prev, "candles": len(rows), "config": cfg}


def run(args) -> int:
    out = Path(args.out or ROOT / "state_replay" / args.day).resolve()
    from trading import core

    cfg0 = core.load_config()
    symbols = [s.upper() for s in (args.symbols.split(",") if args.symbols else cfg0["watchlist"])]
    if "NIFTY" not in symbols:
        symbols.append("NIFTY")
    info = setup(args.day, symbols, Path(args.source_db).resolve(), out, args.force)
    clock = out / "clock"
    env = {**os.environ, "TRADING_STATE_DIR": str(out), "TRADING_CONFIG": str(out / "config.json"),
           "TRADING_CLOCK_FILE": str(clock)}

    def at(hhmm: str) -> datetime:
        h, m = map(int, hhmm.split(":"))
        return datetime.fromisoformat(args.day).replace(hour=h, minute=m, tzinfo=core.IST)

    steps = [(at(args.plan_at), PLAN_PROMPT.format(day=args.day))]
    t, end = at(args.first_cycle), at(args.end)
    while t <= end:
        steps.append((t, CYCLE_PROMPT.format(day=args.day)))
        t += timedelta(minutes=args.step)
    if args.max_steps:
        steps = steps[: args.max_steps]

    print(f"Replay {args.day}: {len(steps)} steps, previous day {info['previous_day']}, "
          f"{info['candles']} candles, folder {out}")
    log = (out / "transcript.log").open("a")
    for when, prompt in steps:
        clock.write_text(when.isoformat())
        cmd = [part.replace("{prompt}", prompt).replace("{mcp_config}", str(out / "replay.mcp.json"))
               for part in shlex.split(args.agent_cmd)]
        if args.dry_run:
            print(when.strftime("%H:%M"), shlex.join(cmd))
            continue
        res = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=args.timeout)
        log.write(f"\n===== {when.isoformat()} (exit {res.returncode})\n{res.stdout}\n{res.stderr}")
        log.flush()
        print(when.strftime("%H:%M"), (res.stdout.strip().splitlines() or ["(no output)"])[-1][:150])
    log.close()
    if args.dry_run:
        return 0

    from trading import metrics
    print("\n" + metrics.text_report(metrics.evaluate(args.day, args.day)))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--day", required=True, help="trading day to replay, YYYY-MM-DD")
    ap.add_argument("--symbols", help="comma-separated (default: watchlist); NIFTY is always added")
    ap.add_argument("--source-db", default=str(ROOT / "state" / "agent.db"), help="where the recorded candles are")
    ap.add_argument("--out", help="replay folder (default state_replay/<day>)")
    ap.add_argument("--force", action="store_true", help="replace an existing replay folder")
    ap.add_argument("--plan-at", default="09:05")
    ap.add_argument("--first-cycle", default="09:30")
    ap.add_argument("--end", default="15:15")
    ap.add_argument("--step", type=int, default=5, help="minutes between cycles")
    ap.add_argument("--max-steps", type=int, help="stop after this many steps (for a quick try)")
    ap.add_argument("--agent-cmd", default=DEFAULT_AGENT,
                    help="command per step; {prompt} and {mcp_config} are filled in")
    ap.add_argument("--timeout", type=int, default=600, help="seconds per agent run")
    ap.add_argument("--dry-run", action="store_true")
    return run(ap.parse_args())


if __name__ == "__main__":
    sys.exit(main())
