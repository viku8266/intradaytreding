#!/usr/bin/env python3
"""PreToolUse hook: the last line of defence, run by Claude Code before tool calls.

- mcp__paper__enter_trade: re-checks the stored proposal (risk rules, daily plan,
  strategy, expiry, not already used); blocks the call if anything fails.
- WebSearch / WebFetch: blocked during market hours (09:15-15:30 on trading days),
  so web content can't feed the trading loop. Research happens before the open.
- mcp__groww__* tools that change orders (place/modify/cancel/...): always blocked.
  This kit is paper-only; read-only Groww tools (quotes, candles) pass through.

Exit code 2 blocks the tool call and shows the reason to Claude.
Any error inside the hook also blocks (fail closed).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

MUTATING = re.compile(r"(place|modify|cancel|create|exit|buy|sell|square|convert|gtt|order_new|new_order)", re.I)
READ_ONLY = re.compile(r"^(get|list|fetch|search|read|show)_", re.I)


def block(msg: str) -> None:
    print(f"BLOCKED by risk_guard: {msg}", file=sys.stderr)
    sys.exit(2)


def main() -> None:
    payload = json.load(sys.stdin)
    name: str = payload.get("tool_name", "")
    tool_input = payload.get("tool_input") or {}

    if name in ("WebSearch", "WebFetch"):
        from trading import core

        cfg = core.load_config()
        phase = core.session_phase(cfg, core.now_ist())
        if cfg.get("block_web_during_market", True) and phase in ("opening", "entry_window", "manage_only", "square_off"):
            block(f"web research is off during market hours (now: {phase}). Do research before 09:15 "
                  "and save it with save_stock_brief.")
        return

    if name.startswith("mcp__groww__"):
        suffix = name[len("mcp__groww__"):]
        if MUTATING.search(suffix) and not READ_ONLY.match(suffix):
            try:
                from trading import core
                core.journal({"event": "hook_blocked", "tool": name, "order": tool_input,
                              "violations": ["real order tools are blocked in PAPER mode"]})
            except Exception:
                pass  # blocking matters more than logging
            block(f"{name} can change real orders. This kit is PAPER-only: use mcp__paper__enter_trade instead.")
        return

    if name == "mcp__paper__enter_trade":
        from trading import core, proposals

        cfg = core.load_config()
        now = core.now_ist()
        _, violations = proposals.executable(cfg, core.load_state(now), tool_input.get("proposal_id"), now)
        if violations:
            core.journal({"event": "hook_blocked", "order": tool_input, "violations": violations}, now)
            block("; ".join(violations))


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:  # fail closed
        block(f"hook error, refusing the call: {e!r}")
