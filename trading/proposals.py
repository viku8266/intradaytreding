"""Plan -> check -> execute for trades.

Claude proposes a trade; the code checks it against the risk rules, today's
plan and the strategy rules (using the stored indicator snapshot); only an
approved, unexpired, unused proposal can be executed, with exactly the numbers
that were checked.
"""
from __future__ import annotations

from datetime import datetime

from trading import core, db, plans, research, review, strategies

CONFIDENCE = ("low", "medium", "high")


def _num(proposal: dict) -> tuple[dict, list[str]]:
    try:
        return {
            "symbol": str(proposal["symbol"]).upper().strip(),
            "side": str(proposal["side"]).upper().strip(),
            "setup": str(proposal["setup"]).strip(),
            "quantity": int(proposal["quantity"]),
            "entry_price": float(proposal["entry_price"]),
            "stop_loss": float(proposal["stop_loss"]),
            "target": float(proposal["target"]),
            "snapshot_id": int(proposal["snapshot_id"]),
            "confidence": str(proposal.get("confidence", "")).lower().strip(),
            "reason": str(proposal.get("reason", "")).strip()[:500],
        }, []
    except (KeyError, TypeError, ValueError) as e:
        return {}, [f"proposal is missing or has a bad field: {e}"]


def check(cfg: dict, state: dict, proposal: dict, now: datetime) -> tuple[dict, list[str]]:
    p, v = _num(proposal)
    if v:
        return p, v
    if p["confidence"] not in CONFIDENCE:
        v.append("confidence must be low, medium or high")
    if len(p["reason"]) < 10:
        v.append("give a reason naming the indicator values used")

    snap = db.get_snapshot(p["snapshot_id"])
    if snap is None:
        return p, v + [f"snapshot {p['snapshot_id']} not found; call compute_indicators for {p['symbol']}"]
    if snap["symbol"] != p["symbol"]:
        v.append(f"snapshot {snap['id']} is for {snap['symbol']}, not {p['symbol']}")
    if snap.get("error"):
        v.append(f"snapshot has an error: {snap['error']}")
    p["data_as_of"] = snap.get("last_candle_time")

    order = {k: p[k] for k in ("symbol", "side", "quantity", "entry_price", "stop_loss", "target",
                               "reason", "data_as_of")}
    v += core.check_entry(cfg, state, order, now)
    v += plans.allows(db.get_plan(now.date().isoformat()), p["symbol"], p["side"], p["setup"])
    v += research.allows(cfg, db.get_briefs(now.date().isoformat()), p["symbol"], p["side"])
    v += review.history_checked(cfg, p["symbol"], now)
    plan = db.get_plan(now.date().isoformat())
    if plan and state["trades_today"] >= plan["max_trades"]:
        v.append(f"today's plan allows {plan['max_trades']} trades")
    if not snap.get("error"):
        v += strategies.check(p["setup"], snap, p["side"], p["entry_price"], p["stop_loss"], p["target"], cfg)
    return p, v


def propose(cfg: dict, state: dict, proposal: dict, now: datetime) -> dict:
    p, v = check(cfg, state, proposal, now)
    ts = now.isoformat(timespec="seconds")
    pid = db.add_proposal(ts, p or proposal, v)
    core.journal({"event": "proposal_rejected" if v else "proposal_approved", "proposal_id": pid,
                  "symbol": (p or proposal).get("symbol"), "proposal": p or proposal, "violations": v}, now)
    if v:
        return {"ok": False, "proposal_id": pid, "violations": v}
    return {"ok": True, "proposal_id": pid, "expires_in_minutes": cfg.get("proposal_ttl_minutes", 3),
            "next": f"call enter_trade(proposal_id={pid})"}


def executable(cfg: dict, state: dict, proposal_id, now: datetime) -> tuple[dict | None, list[str]]:
    """Re-check a stored proposal just before execution."""
    try:
        rec = db.get_proposal(int(proposal_id))
    except (TypeError, ValueError):
        rec = None
    if rec is None:
        return None, [f"proposal {proposal_id!r} not found"]
    if rec["status"] != "approved":
        return rec, [f"proposal {rec['id']} is {rec['status']}, not approved"]
    age = (now - core.parse_time(rec["ts"])).total_seconds() / 60
    if age > cfg.get("proposal_ttl_minutes", 3):
        return rec, [f"proposal {rec['id']} expired ({age:.0f} min old); propose again with fresh data"]
    _, v = check(cfg, state, rec["proposal"], now)
    return rec, v


def execute(cfg: dict, state: dict, proposal_id, now: datetime) -> dict:
    rec, v = executable(cfg, state, proposal_id, now)
    ts = now.isoformat(timespec="seconds")
    if v:
        if rec and rec["status"] == "approved":
            db.set_proposal_status(rec["id"], "failed", ts, v)
        core.journal({"event": "entry_rejected", "proposal_id": proposal_id, "violations": v}, now)
        return {"ok": False, "violations": v}
    p = rec["proposal"]
    order = {k: p[k] for k in ("symbol", "side", "quantity", "entry_price", "stop_loss", "target",
                               "reason", "data_as_of")}
    order["setup"], order["proposal_id"] = p["setup"], rec["id"]
    result = core.enter_trade(cfg, state, order, now)
    db.set_proposal_status(rec["id"], "executed" if result.get("ok") else "failed", ts,
                           None if result.get("ok") else result.get("violations"))
    return {**result, "proposal_id": rec["id"]}
