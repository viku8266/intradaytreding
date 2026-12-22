#!/usr/bin/env python3
"""Show a day's review: the facts computed from the journal and Claude's reflection.

    .venv/bin/python tools/review.py [--day 2026-12-21] [--json]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from trading import core, db, review  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--day", default=core.now_ist().date().isoformat())
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    f = review.facts(core.load_config(), a.day)
    r = db.get_review(a.day)
    if a.json:
        print(json.dumps({"facts": f, "review": r}, indent=2))
        return 0
    print(f"Day {a.day}: {len(f['trades'])} trades, net Rs {f['net_pnl']:.2f}; "
          f"{f['proposals']['rejected']}/{f['proposals']['total']} proposals rejected")
    for t in f["trades"]:
        extra = ", ".join(f"{k} {t[k]}" for k in ("max_favorable_r", "max_adverse_r", "target_hit_after_exit",
                                                    "ran_further_after_target_r") if k in t)
        print(f"  #{t['trade_id']} {t['symbol']} {t['side']} {t['entry_time']}-{t['exit_time']} "
              f"{t['exit_reason']} net {t['net']:.2f}" + (f" ({extra})" if extra else ""))
    if not r:
        print("\nNo review saved for this day.")
        return 0
    print(f"\nReview: {r['summary']}")
    for v in r["trade_verdicts"]:
        print(f"  #{v['trade_id']}: {v['verdict']} - {v['why']}")
    for m in r["mistakes"]:
        print(f"  mistake [{m['category']}] {m['what']}")
    for c in r["lessons_checked"]:
        print(f"  lesson #{c['lesson_id']} followed: {c['followed']} {c['note']}")
    if r.get("notes_for_human"):
        print(f"\nFor you: {r['notes_for_human']}")
    if r.get("proposed_lesson_ids"):
        print(f"\nProposed lessons {r['proposed_lesson_ids']}: see tools/lessons.py list --status proposed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
