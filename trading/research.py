"""Research stage: one brief per watchlist stock per day, built before the open
from web research. Briefs feed the daily plan; web content never reaches an
order directly.

Brief format (see CLAUDE.md, section R):
{
  "symbol": "INFY",
  "trade_today": true,
  "summary": "IT sector strong after peer deal win; no events this week",
  "events": [{"type": "results", "date": "2027-01-14", "source": "https://www.nseindia.com/..."}],
  "flags": {"asm": false, "gsm": false, "fno_ban": false},
  "news": [{"headline": "...", "sentiment": "positive", "published": "2026-12-21",
            "source": "https://economictimes.indiatimes.com/..."}],
  "levels": {"prev_high": 1512, "prev_low": 1488, "prev_close": 1500},
  "gap_pct": 0.4,
  "allowed_sides": "long",
  "sources_checked": ["https://www.nseindia.com/companies-listing/corporate-filings-announcements"]
}
"""
from __future__ import annotations

from datetime import date, datetime
from urllib.parse import urlparse

from trading import core, db

EVENT_TYPES = ("results", "board_meeting", "agm", "ex_dividend", "split", "bonus", "rights",
               "buyback", "merger", "other")
# Company events on these days make price moves too wild for small stops.
BLOCKING_EVENTS = ("results", "board_meeting", "agm", "ex_dividend", "split", "bonus", "rights", "merger")
SENTIMENTS = ("positive", "negative", "neutral")
FLAGS = ("asm", "gsm", "fno_ban")
SIDES = ("long", "short", "both")
_SIDE_SETS = {"long": {"BUY"}, "short": {"SELL"}, "both": {"BUY", "SELL"}}


def source_ok(cfg: dict, url: str) -> str | None:
    """None if the URL is from an approved research site, else the reason."""
    try:
        u = urlparse(str(url))
    except ValueError:
        return f"bad URL {url!r}"
    if u.scheme not in ("http", "https") or not u.hostname:
        return f"source {url!r} is not a web link"
    host = u.hostname.lower()
    allowed = cfg.get("research_domains", [])
    if not any(host == d or host.endswith("." + d) for d in allowed):
        return f"source {host} is not in research_domains"
    return None


def _date(value) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _clip(x, n: int) -> str:
    return " ".join(str(x or "").split())[:n]


def normalize(cfg: dict, brief: dict, today: date) -> tuple[dict, list[str]]:
    e: list[str] = []
    sym = str(brief.get("symbol", "")).upper().strip()
    if cfg.get("watchlist") and sym not in cfg["watchlist"]:
        e.append(f"{sym or '?'} is not in the watchlist")
    if not isinstance(brief.get("trade_today"), bool):
        e.append("trade_today must be true or false")
    trade = bool(brief.get("trade_today"))
    summary = _clip(brief.get("summary"), 400)
    if len(summary) < 10:
        e.append("summary is required (one or two sentences)")

    events = []
    for ev in brief.get("events") or []:
        t, d = str(ev.get("type", "")), _date(ev.get("date"))
        if t not in EVENT_TYPES:
            e.append(f"event type {t!r} must be one of {', '.join(EVENT_TYPES)}")
        if d is None:
            e.append(f"event {t} needs a date YYYY-MM-DD")
        bad = source_ok(cfg, ev.get("source"))
        if bad:
            e.append(f"event {t}: {bad}")
        events.append({"type": t, "date": d.isoformat() if d else None, "source": str(ev.get("source")),
                       "note": _clip(ev.get("note"), 200)})

    news = []
    for n in brief.get("news") or []:
        s = str(n.get("sentiment", "")).lower()
        if s not in SENTIMENTS:
            e.append(f"news sentiment must be one of {', '.join(SENTIMENTS)}")
        bad = source_ok(cfg, n.get("source"))
        if bad:
            e.append(f"news: {bad}")
        if not _clip(n.get("headline"), 10):
            e.append("news item needs a headline")
        pub = _date(n.get("published"))
        news.append({"headline": _clip(n.get("headline"), 200), "sentiment": s,
                     "published": pub.isoformat() if pub else None, "source": str(n.get("source"))})

    flags = {f: bool((brief.get("flags") or {}).get(f, False)) for f in FLAGS}
    checked = [str(u) for u in (brief.get("sources_checked") or [])]
    if not checked:
        e.append("sources_checked must list at least one page you looked at")
    for u in checked:
        bad = source_ok(cfg, u)
        if bad:
            e.append(f"sources_checked: {bad}")

    gap = brief.get("gap_pct")
    try:
        gap = None if gap is None else round(float(gap), 2)
    except (TypeError, ValueError):
        e.append("gap_pct must be a number")
        gap = None
    sides = str(brief.get("allowed_sides", "both"))
    if sides not in SIDES:
        e.append("allowed_sides must be long, short or both")

    if trade:
        if any(flags.values()):
            e.append(f"{sym} has surveillance/ban flags {[k for k, v in flags.items() if v]}: trade_today must be false")
        blocking = [ev["type"] for ev in events if ev["date"] == today.isoformat() and ev["type"] in BLOCKING_EVENTS]
        if blocking:
            e.append(f"{sym} has {blocking} today: trade_today must be false")
        if gap is not None and abs(gap) > cfg.get("max_gap_pct", 2.0):
            e.append(f"{sym} gapped {gap}% (max {cfg.get('max_gap_pct', 2.0)}%): trade_today must be false")

    levels = {}
    for k, v in (brief.get("levels") or {}).items():
        try:
            levels[_clip(k, 30)] = float(v)
        except (TypeError, ValueError):
            pass
    clean = {"symbol": sym, "trade_today": trade, "summary": summary, "events": events,
             "flags": flags, "news": news[:10], "levels": levels, "gap_pct": gap,
             "allowed_sides": sides, "sources_checked": checked[:20]}
    return clean, e


def save(cfg: dict, brief: dict, now: datetime) -> dict:
    clean, errors = normalize(cfg, brief, now.date())
    day = now.date().isoformat()
    old = db.get_briefs(day).get(clean["symbol"])
    if not errors and old and core.session_phase(cfg, now) not in ("pre_open", "closed"):
        if clean["trade_today"] and not old["trade_today"]:
            errors.append(f"can't switch {clean['symbol']} to trade_today after the open")
        elif clean["trade_today"] and _SIDE_SETS[clean["allowed_sides"]] - _SIDE_SETS[old["allowed_sides"]]:
            errors.append(f"can't widen allowed_sides for {clean['symbol']} after the open")
    if errors:
        core.journal({"event": "brief_rejected", "symbol": clean["symbol"], "errors": errors}, now)
        return {"ok": False, "errors": errors}
    rev = db.save_brief(now.isoformat(timespec="seconds"), clean["symbol"], clean)
    core.journal({"event": "brief_saved", "symbol": clean["symbol"], "revision": rev,
                  "trade_today": clean["trade_today"], "sources": len(clean["sources_checked"])}, now)
    return {"ok": True, "revision": rev, "brief": clean}


def allows(cfg: dict, briefs: dict[str, dict], symbol: str, side: str | None = None) -> list[str]:
    """Why the briefs don't allow trading this symbol (and side), if they don't."""
    if not cfg.get("require_briefs", True):
        return []
    b = briefs.get(symbol)
    if b is None:
        return [f"no research brief for {symbol} today; save one with save_stock_brief"]
    if not b["trade_today"]:
        return [f"{symbol}'s brief says not to trade today: {b['summary']}"]
    if side and side not in _SIDE_SETS[b["allowed_sides"]]:
        return [f"{symbol}'s brief allows only {b['allowed_sides']}"]
    return []


def sides_within(plan_sides: str, brief_sides: str) -> bool:
    return _SIDE_SETS[plan_sides] <= _SIDE_SETS[brief_sides]
