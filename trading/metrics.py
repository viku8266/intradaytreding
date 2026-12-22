"""Evaluation by failure mode (AI Engineering, ch. 6): how often each kind of
failure happens, read from state/agent.db."""
from __future__ import annotations

import json
from collections import Counter

from trading import db

# Map rule-violation text to a failure category.
CATEGORIES = [
    ("planning: wrong parameter values", ("from the snapshot's last close", "must be below", "must be above",
                                          "stop_loss < entry", "target < entry", "is for ", "not found",
                                          "missing or has a bad field", "confidence must", "give a reason")),
    ("planning: stale data", ("stale data",)),
    ("planning: skipped history lookup", ("lookup_history",)),
    ("goal: broke a risk rule", ("risk Rs", "position value", "total exposure", "daily loss limit",
                                 "too tight", "reward/risk", "trades per day", "open positions",
                                 "already holding", "entries only")),
    ("goal: outside plan or brief", ("plan", "brief", "not tradeable", "not allowed for")),
    ("goal: strategy rule not met", ("trend is", "pullback", "candle is not", "RSI", "volume", "chasing",
                                     "volatile", "stop is", "2 x the risk", "unknown setup", "approved")),
    ("expired or reused proposal", ("expired", "executed", "failed, not approved", "rejected, not approved")),
]


def categorize(violation: str) -> str:
    for name, needles in CATEGORIES:
        if any(n in violation for n in needles):
            return name
    return "other"


def evaluate(start: str, end: str) -> dict:
    with db.closing(db.connect()) as conn:
        events = [json.loads(r[0]) for r in conn.execute(
            "SELECT data FROM events WHERE day BETWEEN ? AND ? ORDER BY id", (start, end))]
        calls = conn.execute("SELECT tool_name, is_error, day FROM tool_calls WHERE day BETWEEN ? AND ?",
                             (start, end)).fetchall()
        props = conn.execute("SELECT status, violations FROM proposals WHERE day BETWEEN ? AND ?",
                             (start, end)).fetchall()
        reviews = conn.execute("SELECT COUNT(DISTINCT day) FROM reviews WHERE day BETWEEN ? AND ?",
                               (start, end)).fetchone()[0]
        lessons = dict(conn.execute("SELECT status, COUNT(*) FROM lessons WHERE source_day BETWEEN ? AND ? "
                                    "GROUP BY status", (start, end)).fetchall())
        briefs = conn.execute("SELECT day, COUNT(DISTINCT symbol) FROM briefs WHERE day BETWEEN ? AND ? "
                              "GROUP BY day", (start, end)).fetchall()

    kinds = Counter(e.get("event") for e in events)
    failure = Counter()
    for _, v in props:
        for x in json.loads(v):
            failure[categorize(x)] += 1
    for e in events:
        if e.get("event") == "hook_blocked":
            failure["blocked by hook (real order or rule)"] += 1
        if e.get("event") == "stale_data":
            failure["tool: stale market data"] += len(e.get("symbols") or {})

    # Consistency: every executed proposal should have an entry event (catches
    # the agent believing a trade happened when it didn't, and vice versa).
    entry_pids = {(e.get("position") or {}).get("proposal_id") for e in events if e.get("event") == "entry"}
    executed = sum(1 for s, _ in props if s == "executed")
    missing_entries = max(0, executed - len(entry_pids - {None}))

    per_tool = Counter(name for name, _, _ in calls)
    tool_errors = Counter(name for name, err, _ in calls if err)
    cycles = per_tool.get("mcp__paper__get_account", 0)
    days = sorted({d for _, _, d in calls} | {e["ts"][:10] for e in events if e.get("ts")})

    status = Counter(s for s, _ in props)
    exits = [e for e in events if e.get("event") == "exit"]
    net = sum(float((e.get("trade") or {}).get("pnl") or 0) for e in exits) - \
        sum(float(e.get("charges") or 0) for e in events if e.get("event") in ("entry", "exit"))
    return {
        "from": start, "to": end, "days_with_activity": len(days),
        "proposals": {"total": len(props), **dict(status),
                      "rejected_pct": round(100 * status.get("rejected", 0) / len(props), 1) if props else 0.0},
        "failures": dict(failure.most_common()),
        "consistency": {"executed_proposals": executed, "executed_without_entry_event": missing_entries},
        "research": {"days_with_briefs": len(briefs),
                     "avg_briefs_per_day": round(sum(n for _, n in briefs) / len(briefs), 1) if briefs else 0.0,
                     "briefs_rejected": kinds.get("brief_rejected", 0), "plans_rejected": kinds.get("plan_rejected", 0)},
        "reflection": {"days_reviewed": reviews, "reviews_rejected": kinds.get("review_rejected", 0),
                       "lessons": lessons},
        "efficiency": {"tool_calls": len(calls), "cycles": cycles,
                       "tool_calls_per_cycle": round(len(calls) / cycles, 1) if cycles else None,
                       "tool_error_rate_pct": round(100 * sum(tool_errors.values()) / len(calls), 1) if calls else 0.0,
                       "top_tools": dict(per_tool.most_common(8)),
                       "tools_with_errors": dict(tool_errors.most_common())},
        "outcome": {"entries": kinds.get("entry", 0), "exits": len(exits), "net_pnl_after_charges": round(net, 2)},
    }


def text_report(r: dict) -> str:
    p, f, e, rs, o = r["proposals"], r["failures"], r["efficiency"], r["research"], r["outcome"]
    lines = [f"Agent evaluation {r['from']} to {r['to']} ({r['days_with_activity']} days with activity)",
             "",
             f"Proposals: {p['total']} (approved {p.get('approved', 0)}, executed {p.get('executed', 0)}, "
             f"rejected {p.get('rejected', 0)} = {p['rejected_pct']}%, failed {p.get('failed', 0)})",
             "Failures by type:"]
    lines += [f"  {k}: {v}" for k, v in f.items()] or ["  none"]
    c = r["consistency"]
    lines += ["", f"Consistency: {c['executed_proposals']} executed proposals, "
                  f"{c['executed_without_entry_event']} without a matching entry",
              f"Research: briefs on {rs['days_with_briefs']} days (avg {rs['avg_briefs_per_day']}/day), "
              f"{rs['briefs_rejected']} briefs and {rs['plans_rejected']} plans rejected",
              f"Reflection: {r['reflection']['days_reviewed']} days reviewed, "
              f"{r['reflection']['reviews_rejected']} reviews rejected (e.g. claimed trades not in the journal), "
              f"lessons {r['reflection']['lessons'] or 'none'}",
              f"Efficiency: {e['tool_calls']} tool calls, {e['cycles']} cycles, "
              f"{e['tool_calls_per_cycle']} calls/cycle, tool error rate {e['tool_error_rate_pct']}%",
              f"  top tools: {e['top_tools']}",
              f"Outcome: {o['entries']} entries, {o['exits']} exits, net Rs {o['net_pnl_after_charges']:.2f} after charges"]
    return "\n".join(lines)
