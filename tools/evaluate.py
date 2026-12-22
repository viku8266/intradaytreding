#!/usr/bin/env python3
"""Failure-mode report for the agent over a date range, from state/agent.db.

    .venv/bin/python tools/evaluate.py                         # today
    .venv/bin/python tools/evaluate.py --from 2026-12-01 --to 2026-12-31 [--json]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from trading import core, metrics  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    today = core.now_ist().date().isoformat()
    ap.add_argument("--from", dest="start", default=today)
    ap.add_argument("--to", dest="end", default=today)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    r = metrics.evaluate(a.start, a.end)
    print(json.dumps(r, indent=2) if a.json else metrics.text_report(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
