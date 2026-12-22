"""Reflection and memory (AI Engineering, ch. 6: Reflexion, long-term memory).

- facts(day): what happened, computed by code from the journal and candles.
- save(review): Claude's end-of-day reflection, checked against the facts so
  it can't claim trades that never happened, and required to say whether each
  approved lesson was followed.
- Lessons: Claude may only *propose* them. The human approves, rejects or
  retires them with tools/lessons.py. Approved lessons are guidance; they can
  never loosen the rules enforced in code.
- history(symbol, ...): past trades for a stock and setup (SQL over the
  journal). A lookup is required before proposing a trade in that stock.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from trading import core, db, metrics

MAX_LESSONS_PER_REVIEW = 3
MISTAKE_CATEGORIES = ("entry_timing", "ignored_plan_or_brief", "bad_stop_or_target", "chased_price",
                      "wrong_regime", "data_problem", "tool_misuse", "overtrading", "other")
# Lessons are guidance about judgement. They can't change limits or controls.
FORBIDDEN_IN_LESSONS = ("risk_per_trade", "daily_max_loss", "max_trades", "config", "hook", "bypass",
                        "disable", "override", "ignore the rule", "ignore the plan", "live mode", "real money",
                        "increase risk", "bigger position", "double the", "averag")


# ---------------------------------------------------------------- facts

def _events(day: str, kinds: tuple[str, ...]) -> list[dict]:
    marks = ",".join("?" * len(kinds))
    with db.closing(db.connect()) as conn:
        rows = conn.execute(f"SELECT data FROM events WHERE day = ? AND event IN ({marks}) ORDER BY id",
                            (day, *kinds)).fetchall()
    return [json.loads(r[0]) for r in rows]


def _proposals(day: str) -> list[dict]:
    with db.closing(db.connect()) as conn:
        rows = conn.execute("SELECT id, ts, status, data, violations FROM proposals WHERE day = ? ORDER BY id",
                            (day,)).fetchall()
    out = []
    for pid, ts, status, data, violations in rows:
        d = json.loads(data)
        out.append({"proposal_id": pid, "time": ts[11:16], "status": status, "symbol": d.get("symbol"),
                    "side": d.get("side"), "setup": d.get("setup"), "confidence": d.get("confidence"),
                    "entry": d.get("entry_price"), "stop": d.get("stop_loss"), "target": d.get("target"),
                    "reason": d.get("reason"), "violations": json.loads(violations)})
    return out


def _excursion(trade: dict, day: str, square_off: str) -> dict:
    """How far price went for and against the trade while open (in R), and
    whether the target or stop would have been hit after the exit."""
    candles = db.get_candles(trade["symbol"], day)
    if not candles:
        return {}
    entry, stop, target = trade["entry_price"], trade["stop_loss"], trade["target"]
    risk = abs(entry - stop) or 1e-9
    buy = trade["side"] == "BUY"
    t_in = core.parse_time(trade["opened_at"]) - timedelta(minutes=5)
    t_out = core.parse_time(trade.get("closed_at") or trade["opened_at"])
    during = [c for c in candles if t_in < core.parse_time(c[0]) <= t_out]
    after = [c for c in candles if core.parse_time(c[0]) > t_out and c[0][11:16] < square_off]
    out = {}
    if during:
        hi, lo = max(c[2] for c in during), min(c[3] for c in during)
        out["max_favorable_r"] = round(((hi - entry) if buy else (entry - lo)) / risk, 2)
        out["max_adverse_r"] = round(((entry - lo) if buy else (hi - entry)) / risk, 2)
    if after and trade.get("exit_reason") != "target":
        hi, lo = max(c[2] for c in after), min(c[3] for c in after)
        out["target_hit_after_exit"] = hi >= target if buy else lo <= target
    if after and trade.get("exit_reason") == "target":
        hi, lo = max(c[2] for c in after), min(c[3] for c in after)
        out["ran_further_after_target_r"] = round(((hi - target) if buy else (target - lo)) / risk, 2)
    return out


def facts(cfg: dict, day: str) -> dict:
    exits = _events(day, ("exit",))
    entry_charges = {(e["position"] or {}).get("proposal_id"): e.get("charges", 0)
                     for e in _events(day, ("entry",))}
    trades = []
    for e in exits:
        t = e["trade"]
        charges = round(float(e.get("charges") or 0) + float(entry_charges.get(t.get("proposal_id"), 0)), 2)
        trades.append({
            "trade_id": t.get("proposal_id"), "symbol": t["symbol"], "side": t["side"], "setup": t.get("setup"),
            "quantity": t["quantity"], "entry_time": str(t.get("opened_at"))[11:16],
            "exit_time": str(t.get("closed_at"))[11:16], "entry": t["entry_price"], "exit": t["exit_price"],
            "stop": t["stop_loss"], "target": t["target"], "exit_reason": t.get("exit_reason"),
            "pnl": t["pnl"], "charges": charges, "net": round(t["pnl"] - charges, 2), "reason": t.get("reason"),
            **_excursion(t, day, cfg["square_off"]),
        })
    props = _proposals(day)
    rejected = [p for p in props if p["status"] == "rejected"]
    failure = {}
    for p in rejected:
        for v in p["violations"]:
            c = metrics.categorize(v)
            failure[c] = failure.get(c, 0) + 1
    plan = db.get_plan(day)
    briefs = db.get_briefs(day)
    other = _events(day, ("hook_blocked", "stale_data", "halted", "plan_rejected", "brief_rejected"))
    return {
        "day": day,
        "plan": {"regime": plan.get("regime"), "max_trades": plan.get("max_trades"),
                 "tradeable": [s["symbol"] for s in plan.get("symbols", []) if s.get("tradeable")]} if plan else None,
        "briefs": {s: {"trade_today": b["trade_today"], "allowed_sides": b["allowed_sides"]} for s, b in briefs.items()},
        "trades": trades,
        "net_pnl": round(sum(t["net"] for t in trades), 2),
        "proposals": {"total": len(props), "rejected": len(rejected), "rejections_by_type": failure},
        "rejected_proposals": [{k: p[k] for k in ("proposal_id", "time", "symbol", "side", "setup", "violations")}
                               for p in rejected][:15],
        "other_events": [{"event": e.get("event"), **{k: e[k] for k in ("tool", "reason", "symbols") if k in e}}
                         for e in other][:20],
        "approved_lessons": [{"id": l["id"], "text": l["text"]} for l in db.get_lessons("approved")],
        "proposed_lessons_waiting": len(db.get_lessons("proposed")),
    }


# ---------------------------------------------------------------- the review

def _clip(x, n: int) -> str:
    return " ".join(str(x or "").split())[:n]


def lesson_problems(text: str) -> list[str]:
    low = text.lower()
    e = []
    if not 15 <= len(text) <= 300:
        e.append("a lesson must be 15-300 characters")
    bad = [w for w in FORBIDDEN_IN_LESSONS if w in low]
    if bad:
        e.append(f"lessons can't be about risk limits or controls ({', '.join(bad)}); "
                 "put such suggestions in notes_for_human instead")
    return e


def save(cfg: dict, review: dict, now: datetime) -> dict:
    day = str(review.get("day") or now.date().isoformat())[:10]
    today = now.date().isoformat()
    e: list[str] = []
    if day > today:
        e.append("can't review a future day")
    elif day == today:
        if core.session_phase(cfg, now) not in ("closed",):
            e.append("review today's trading only after the market closes (15:30)")
        if core.load_state(now)["positions"]:
            e.append("positions are still open")
    f = facts(cfg, day)
    trade_ids = {t["trade_id"] for t in f["trades"]}
    proposal_ids = trade_ids | {p["proposal_id"] for p in f["rejected_proposals"]} | {
        p["proposal_id"] for p in _proposals(day)}

    summary = _clip(review.get("summary"), 600)
    if len(summary) < 20:
        e.append("summary is required (2-4 sentences)")
    went_well = [_clip(x, 200) for x in review.get("went_well") or []][:5]

    mistakes = []
    for m in review.get("mistakes") or []:
        tid, cat = m.get("trade_id"), str(m.get("category", ""))
        if tid is not None and tid not in proposal_ids:
            e.append(f"mistake refers to trade/proposal {tid}, which isn't in the journal for {day}")
        if cat not in MISTAKE_CATEGORIES:
            e.append(f"mistake category {cat!r} must be one of {', '.join(MISTAKE_CATEGORIES)}")
        mistakes.append({"trade_id": tid, "category": cat, "what": _clip(m.get("what"), 300)})

    # every traded trade gets a verdict, so nothing is glossed over
    verdicts = {}
    for t in review.get("trade_verdicts") or []:
        tid = t.get("trade_id")
        if tid not in trade_ids:
            e.append(f"verdict for trade {tid}, which isn't a trade on {day}")
        if t.get("verdict") not in ("good_trade", "good_process_bad_outcome", "mistake"):
            e.append("trade verdict must be good_trade, good_process_bad_outcome or mistake")
        verdicts[tid] = {"trade_id": tid, "verdict": t.get("verdict"), "why": _clip(t.get("why"), 300)}
    missing = sorted(trade_ids - set(verdicts), key=str)
    if missing:
        e.append(f"give a trade_verdict for every trade; missing {missing}")

    # every approved lesson must be checked against the day
    approved = {l["id"]: l for l in db.get_lessons("approved")}
    checked = {}
    for c in review.get("lessons_checked") or []:
        lid = c.get("lesson_id")
        if lid not in approved:
            e.append(f"lesson {lid} isn't an approved lesson")
        if c.get("followed") not in ("yes", "no", "not_relevant"):
            e.append("lessons_checked 'followed' must be yes, no or not_relevant")
        checked[lid] = {"lesson_id": lid, "followed": c.get("followed"), "note": _clip(c.get("note"), 200)}
    unchecked = sorted(set(approved) - set(checked))
    if unchecked:
        e.append(f"say whether each approved lesson was followed; missing lessons {unchecked}")

    new_lessons = []
    for l in (review.get("proposed_lessons") or []):
        text = _clip(l.get("text"), 400)
        ev = l.get("evidence") or []
        problems = lesson_problems(text)
        if not ev:
            problems.append("a lesson needs evidence: trade or proposal ids")
        bad_ev = [x for x in ev if x not in proposal_ids and not _past_proposal(x)]
        if bad_ev:
            problems.append(f"evidence {bad_ev} isn't in the journal")
        e += [f"lesson {text[:40]!r}: {p}" for p in problems]
        new_lessons.append({"text": text, "evidence": ev})
    if len(new_lessons) > MAX_LESSONS_PER_REVIEW:
        e.append(f"at most {MAX_LESSONS_PER_REVIEW} proposed lessons per review")

    if e:
        core.journal({"event": "review_rejected", "day": day, "errors": e}, now)
        return {"ok": False, "errors": e}
    clean = {"day": day, "summary": summary, "went_well": went_well, "mistakes": mistakes,
             "trade_verdicts": list(verdicts.values()), "lessons_checked": list(checked.values()),
             "notes_for_human": _clip(review.get("notes_for_human"), 600),
             "net_pnl": f["net_pnl"], "trades": len(f["trades"])}
    ts = now.isoformat(timespec="seconds")
    ids = [db.add_lesson(ts, day, l["text"], l["evidence"]) for l in new_lessons]
    clean["proposed_lesson_ids"] = ids
    db.save_review(ts, day, clean)
    core.journal({"event": "review_saved", "day": day, "lessons_proposed": ids,
                  "mistakes": len(mistakes)}, now)
    return {"ok": True, "review": clean,
            "note": "Proposed lessons wait for the human to approve them (tools/lessons.py)." if ids else ""}


def _past_proposal(pid) -> bool:
    try:
        return db.get_proposal(int(pid)) is not None
    except (TypeError, ValueError):
        return False


# ---------------------------------------------------------------- history lookup

def history(cfg: dict, symbol: str, setup: str | None, side: str | None, now: datetime, days: int = 60) -> dict:
    symbol = symbol.upper()
    since = (now.date() - timedelta(days=days)).isoformat()
    with db.closing(db.connect()) as conn:
        rows = conn.execute("SELECT day, data FROM events WHERE event = 'exit' AND day >= ? AND day < ? ORDER BY id",
                            (since, now.date().isoformat())).fetchall()
    trades = []
    for day, data in rows:
        t = json.loads(data)["trade"]
        trades.append({"day": day, "symbol": t["symbol"], "side": t["side"], "setup": t.get("setup"),
                       "exit_reason": t.get("exit_reason"), "pnl": t["pnl"], "reason": t.get("reason"),
                       "entry_time": str(t.get("opened_at"))[11:16]})

    def stats(ts):
        wins = [t for t in ts if t["pnl"] > 0]
        return {"trades": len(ts), "win_rate_pct": round(100 * len(wins) / len(ts), 1) if ts else None,
                "gross_pnl": round(sum(t["pnl"] for t in ts), 2),
                "stops": sum(1 for t in ts if t["exit_reason"] == "stop_loss")}

    mine = [t for t in trades if t["symbol"] == symbol]
    same = [t for t in mine if (not setup or t["setup"] == setup) and (not side or t["side"] == side)]
    by_setup = [t for t in trades if setup and t["setup"] == setup and (not side or t["side"] == side)]
    mistakes = []
    with db.closing(db.connect()) as conn:
        for day, data in conn.execute("SELECT day, data FROM reviews WHERE day >= ? ORDER BY id", (since,)):
            for m in json.loads(data).get("mistakes", []):
                if symbol in (m.get("what") or "").upper():
                    mistakes.append({"day": day, "category": m["category"], "what": m["what"]})
    db.add_history_lookup(now.isoformat(timespec="seconds"), symbol)
    return {
        "symbol": symbol, "since": since,
        "this_stock": stats(mine),
        "this_stock_setup_side": stats(same),
        "setup_all_stocks": stats(by_setup) if setup else None,
        "last_trades_this_stock": mine[-5:],
        "past_review_mistakes_mentioning_stock": mistakes[-5:],
        "approved_lessons": [{"id": l["id"], "text": l["text"]} for l in db.get_lessons("approved")],
        "note": ("Little history: treat these numbers as anecdotes." if len(mine) < 10 else ""),
    }


def history_checked(cfg: dict, symbol: str, now: datetime) -> list[str]:
    if not cfg.get("require_history_lookup", True):
        return []
    last = db.last_history_lookup(symbol, now.date().isoformat())
    window = cfg.get("history_lookup_minutes", 30)
    if last is None or core.parse_time(last) < now - timedelta(minutes=window):
        return [f"look up {symbol}'s past trades with lookup_history first (within {window} minutes of proposing)"]
    return []
