#!/usr/bin/env python3
"""Review the lessons Claude proposes. Only you decide; Claude can't run approve
or reject (denied in .claude/settings.json, and this needs a real terminal).

    .venv/bin/python tools/lessons.py list [--status proposed|approved|rejected|retired]
    .venv/bin/python tools/lessons.py approve 3 [--note "..."]
    .venv/bin/python tools/lessons.py reject 3 [--note "..."]
    .venv/bin/python tools/lessons.py retire 3 [--note "no longer true"]

Approved lessons are shown to Claude before every trade proposal and checked in
each end-of-day review. Keep the list short (about 10): retire old ones.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from trading import core, db, review  # noqa: E402

MOVES = {"approve": ("proposed", "approved"), "reject": ("proposed", "rejected"), "retire": ("approved", "retired")}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=["list", *MOVES])
    ap.add_argument("lesson_id", nargs="?", type=int)
    ap.add_argument("--status")
    ap.add_argument("--note")
    a = ap.parse_args()
    if a.action == "list":
        lessons = db.get_lessons(a.status)
        if not lessons:
            print("No lessons.")
        for l in lessons:
            print(f"#{l['id']} [{l['status']}] from {l['source_day']}: {l['text']}")
            print(f"     evidence: {l['evidence']}" + (f"; note: {l['note']}" if l["note"] else ""))
        return 0
    if a.lesson_id is None:
        ap.error("give the lesson id")
    need, to = MOVES[a.action]
    lesson = next((l for l in db.get_lessons() if l["id"] == a.lesson_id), None)
    if lesson is None:
        print(f"No lesson #{a.lesson_id}.")
        return 1
    if lesson["status"] != need:
        print(f"Lesson #{a.lesson_id} is {lesson['status']}; can only {a.action} a {need} lesson.")
        return 1
    if to == "approved" and review.lesson_problems(lesson["text"]):
        print("Refused: " + "; ".join(review.lesson_problems(lesson["text"])))
        return 1
    if not sys.stdin.isatty():
        print("Refused: run this yourself in a terminal (it asks you to confirm).")
        return 2
    print(f"#{lesson['id']}: {lesson['text']}")
    if input(f"Type {a.lesson_id} to {a.action} it: ").strip() != str(a.lesson_id):
        print("Not changed.")
        return 1
    now = core.now_ist()
    db.set_lesson_status(a.lesson_id, to, now.isoformat(timespec="seconds"), a.note)
    core.journal({"event": f"lesson_{to}", "lesson_id": a.lesson_id}, now)
    print(f"Lesson #{a.lesson_id} is now {to}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
