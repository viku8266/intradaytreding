#!/usr/bin/env python3
"""Backtest a strategy on recorded candles (state/agent.db).

    .venv/bin/python tools/backtest.py --strategy trend_pullback
    .venv/bin/python tools/backtest.py --strategy trend_pullback --symbols INFY,TCS \\
        --from 2026-10-01 --to 2026-12-31 --split 2026-12-01 --trades
    .venv/bin/python tools/backtest.py --strategy my_draft     # research/strategies/my_draft.py
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from trading import backtest, core  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--strategy", required=True)
    ap.add_argument("--symbols", help="comma-separated (default: watchlist)")
    ap.add_argument("--from", dest="start")
    ap.add_argument("--to", dest="end")
    ap.add_argument("--split", help="first out-of-sample day, YYYY-MM-DD")
    ap.add_argument("--sides", default="both", choices=["long", "short", "both"])
    ap.add_argument("--trades", action="store_true", help="list every trade")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    cfg = core.load_config()
    syms = a.symbols.split(",") if a.symbols else cfg["watchlist"]
    r = backtest.run(cfg, a.strategy, syms, a.start, a.end, a.split, a.sides)
    if a.json:
        print(json.dumps(r, indent=2))
        return 0
    print(backtest.text_report(r))
    if a.trades and r.get("trades"):
        print(f"\n{'Day':<11}{'Sym':<10}{'Side':<5}{'In':>6}{'Out':>6}{'Qty':>5}{'Entry':>10}{'Exit':>10}  {'Why':<11}{'Net':>9}")
        for t in r["trades"]:
            print(f"{t['day']:<11}{t['symbol']:<10}{t['side']:<5}{t['entry_time']:>6}{t['exit_time']:>6}{t['quantity']:>5}"
                  f"{t['entry']:>10.2f}{t['exit']:>10.2f}  {t['exit_reason']:<11}{t['net']:>9.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
