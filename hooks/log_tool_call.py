#!/usr/bin/env python3
"""PostToolUse hook: records every tool call (name, input, output, error flag)
in state/agent.db, table tool_calls, so each trading cycle can be rebuilt later.

It never blocks anything: any problem is swallowed and the hook exits 0.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _is_error(response) -> bool:
    if isinstance(response, dict):
        if response.get("is_error") or response.get("isError") or response.get("error"):
            return True
        if response.get("ok") is False:
            return True
    return False


def main() -> None:
    payload = json.load(sys.stdin)
    from trading import core, db

    response = payload.get("tool_response")
    db.add_tool_call(
        ts=core.now_ist().isoformat(timespec="seconds"),
        session_id=payload.get("session_id"),
        tool_name=payload.get("tool_name", "?"),
        tool_input=payload.get("tool_input"),
        output=response,
        is_error=_is_error(response),
    )


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
