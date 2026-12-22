#!/usr/bin/env python3
"""Import historical 5-minute candles from a CSV file into state/agent.db.

    .venv/bin/python tools/import_candles.py candles.csv [--symbol INFY]

CSV columns (header row, names case-insensitive): symbol (unless --symbol is
given), timestamp (ISO text, or epoch seconds/milliseconds; no zone = IST),
open, high, low, close, volume.
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from trading import core, db  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv")
    ap.add_argument("--symbol")
    a = ap.parse_args()
    by_sym: dict[str, list] = {}
    bad = 0
    with open(a.csv, newline="") as f:
        for row in csv.DictReader(f):
            row = {k.strip().lower(): v for k, v in row.items() if k}
            sym = (a.symbol or row.get("symbol") or "").upper().strip()
            t = core.parse_time(row.get("timestamp") or row.get("time") or row.get("datetime") or row.get("date"))
            try:
                vals = [float(row[k]) for k in ("open", "high", "low", "close", "volume")]
            except (KeyError, TypeError, ValueError):
                vals = None
            if not sym or t is None or vals is None:
                bad += 1
                continue
            by_sym.setdefault(sym, []).append((t.isoformat(timespec="minutes"), *vals))
    total = sum(db.record_candles(s, rows) for s, rows in by_sym.items())
    print(f"Imported {total} candles for {', '.join(sorted(by_sym)) or 'nothing'}; skipped {bad} bad rows.")
    return 0 if total else 1


if __name__ == "__main__":
    sys.exit(main())
