"""Read-only P&L report and web dashboard for the paper-trading agent.

It only reads the journal (state/agent.db, or state/journal.jsonl if there is
no database yet) and state/paper_state.json; it never writes to state/ and
cannot place or change trades.

    .venv/bin/python dashboard.py --report          # daily P&L table in the terminal
    .venv/bin/python dashboard.py --serve           # dashboard on http://127.0.0.1:8080

Expose it with a Cloudflare tunnel (see README, "Dashboard").
"""
from __future__ import annotations

import argparse
import html
import json
import os
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def state_dir() -> Path:
    return Path(os.environ.get("TRADING_STATE_DIR", ROOT / "state"))


def load_journal(path: Path | None = None) -> list[dict]:
    if path is None:
        db_file = state_dir() / "agent.db"
        if db_file.exists():
            import sqlite3
            try:
                conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)
                try:
                    return [json.loads(r[0]) for r in conn.execute("SELECT data FROM events ORDER BY id")]
                finally:
                    conn.close()
            except sqlite3.Error:
                pass  # fall back to the JSONL copy
    path = path or state_dir() / "journal.jsonl"
    if not path.exists():
        return []
    events = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue  # skip a half-written line rather than fail
    return events


def load_state() -> dict | None:
    path = state_dir() / "paper_state.json"
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None


def daily_summary(events: list[dict]) -> list[dict]:
    """One row per trading day, oldest first."""
    days: "OrderedDict[str, dict]" = OrderedDict()

    def day(ts: str) -> dict:
        d = ts[:10]
        if d not in days:
            days[d] = {"date": d, "entries": 0, "trades": 0, "wins": 0, "losses": 0,
                       "gross_pnl": 0.0, "charges": 0.0, "rejected": 0, "blocked": 0}
        return days[d]

    for ev in events:
        ts = ev.get("ts", "")
        if len(ts) < 10:
            continue
        row = day(ts)
        kind = ev.get("event")
        if kind == "entry":
            row["entries"] += 1
            row["charges"] += float(ev.get("charges") or 0)
        elif kind == "exit":
            pnl = float((ev.get("trade") or {}).get("pnl") or 0)
            row["trades"] += 1
            row["gross_pnl"] += pnl
            row["charges"] += float(ev.get("charges") or 0)
            if pnl > 0:
                row["wins"] += 1
            elif pnl < 0:
                row["losses"] += 1
        elif kind == "entry_rejected":
            row["rejected"] += 1
        elif kind and "block" in kind:
            row["blocked"] += 1

    cumulative = 0.0
    out = []
    for row in days.values():
        row["gross_pnl"] = round(row["gross_pnl"], 2)
        row["charges"] = round(row["charges"], 2)
        row["net_pnl"] = round(row["gross_pnl"] - row["charges"], 2)
        cumulative += row["net_pnl"]
        row["cumulative_net"] = round(cumulative, 2)
        out.append(row)
    return out


def closed_trades(events: list[dict]) -> list[dict]:
    return [{**ev["trade"], "charges_exit": ev.get("charges")}
            for ev in events if ev.get("event") == "exit" and ev.get("trade")]


def text_report(events: list[dict]) -> str:
    rows = daily_summary(events)
    if not rows:
        return "No paper trades in the journal yet."
    head = f"{'Date':<11}{'Trades':>7}{'W/L':>7}{'Gross':>10}{'Charges':>9}{'Net':>10}{'Cum. net':>10}"
    lines = [head, "-" * len(head)]
    for r in rows:
        lines.append(f"{r['date']:<11}{r['trades']:>7}{str(r['wins']) + '/' + str(r['losses']):>7}"
                     f"{r['gross_pnl']:>10.2f}{r['charges']:>9.2f}{r['net_pnl']:>10.2f}{r['cumulative_net']:>10.2f}")
    total_trades = sum(r["trades"] for r in rows)
    wins = sum(r["wins"] for r in rows)
    worst = min(rows, key=lambda r: r["net_pnl"])
    lines.append("-" * len(head))
    lines.append(f"Total net Rs {rows[-1]['cumulative_net']:.2f} over {len(rows)} day(s), "
                 f"{total_trades} trade(s), win rate "
                 f"{(100 * wins / total_trades if total_trades else 0):.0f}%, "
                 f"worst day {worst['date']} Rs {worst['net_pnl']:.2f}")
    return "\n".join(lines)


# ---------------------------------------------------------------- HTML

def _v(x) -> str:
    return "–" if x is None else str(x)


def _money(v: float) -> str:
    cls = "pos" if v > 0 else "neg" if v < 0 else ""
    return f'<span class="{cls}">{"+" if v > 0 else ""}{v:,.2f}</span>'


def render_html(events: list[dict], state: dict | None) -> str:
    rows = daily_summary(events)
    trades = closed_trades(events)[-30:][::-1]
    total = rows[-1]["cumulative_net"] if rows else 0.0
    n_trades = sum(r["trades"] for r in rows)
    wins = sum(r["wins"] for r in rows)
    worst = min((r["net_pnl"] for r in rows), default=0.0)

    # cumulative net P&L line, inline SVG
    chart = ""
    if rows:
        w, h, pad = 640, 180, 24
        vals = [0.0] + [r["cumulative_net"] for r in rows]
        lo, hi = min(vals + [0]), max(vals + [0])
        span = (hi - lo) or 1
        xs = [pad + i * (w - 2 * pad) / max(1, len(vals) - 1) for i in range(len(vals))]
        y = lambda v: h - pad - (v - lo) * (h - 2 * pad) / span
        pts = " ".join(f"{x:.1f},{y(v):.1f}" for x, v in zip(xs, vals))
        dots = "".join(f'<circle cx="{x:.1f}" cy="{y(v):.1f}" r="3.5"><title>{html.escape(r["date"])}: Rs {v:.2f}</title></circle>'
                       for x, v, r in zip(xs[1:], vals[1:], rows))
        chart = (f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="Cumulative net P&amp;L">'
                 f'<line class="zero" x1="{pad}" x2="{w - pad}" y1="{y(0):.1f}" y2="{y(0):.1f}"/>'
                 f'<polyline points="{pts}"/>{dots}</svg>')

    open_html = ""
    if state:
        pos = state.get("positions") or {}
        status = ("HALTED: " + html.escape(str(state.get("halt_reason")))) if state.get("halted") else "Running"
        open_list = ", ".join(f"{html.escape(s)} {html.escape(p['side'])} {p['quantity']} @ {p['entry_price']} "
                              f"(SL {p['stop_loss']}, T {p['target']})" for s, p in pos.items()) or "none"
        open_html = (f'<p class="muted">State for {html.escape(str(state.get("date")))}: {status}. '
                     f'Trades today {state.get("trades_today", 0)}. Open: {open_list}</p>')

    day_rows = "".join(
        f"<tr><td>{html.escape(r['date'])}</td><td>{r['trades']}</td><td>{r['wins']}/{r['losses']}</td>"
        f"<td>{_money(r['gross_pnl'])}</td><td>{r['charges']:,.2f}</td><td>{_money(r['net_pnl'])}</td>"
        f"<td>{_money(r['cumulative_net'])}</td></tr>" for r in rows[::-1]) or \
        '<tr><td colspan="7" class="muted">No trades yet.</td></tr>'
    trade_rows = "".join(
        f"<tr><td>{html.escape(str(t.get('closed_at', ''))[:16].replace('T', ' '))}</td>"
        f"<td>{html.escape(str(t.get('symbol')))}</td><td>{html.escape(str(t.get('side')))}</td>"
        f"<td>{_v(t.get('quantity'))}</td><td>{_v(t.get('entry_price'))}</td><td>{_v(t.get('exit_price'))}</td>"
        f"<td>{html.escape(_v(t.get('exit_reason')))}</td><td>{_money(float(t.get('pnl') or 0))}</td>"
        f"<td class=\"reason\">{html.escape(str(t.get('reason', '')))}</td></tr>" for t in trades) or \
        '<tr><td colspan="9" class="muted">No closed trades yet.</td></tr>'

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="60">
<title>Paper trading P&amp;L</title>
<style>
:root {{ --bg:#f7f7f5; --card:#fff; --fg:#1d1d1b; --muted:#6b6b66; --line:#e3e3de; --pos:#137a3a; --neg:#b3261e; --accent:#2f5bd3; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#141413; --card:#1e1e1c; --fg:#ececea; --muted:#9b9b95; --line:#33332f; --pos:#4cc47a; --neg:#f2817a; --accent:#7f9ef5; }} }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--bg); color:var(--fg); font:15px/1.45 system-ui,-apple-system,Segoe UI,sans-serif; }}
main {{ max-width:1000px; margin:0 auto; padding:24px 16px 48px; }}
h1 {{ font-size:22px; margin:0 0 4px; }} h2 {{ font-size:16px; margin:28px 0 10px; }}
.muted {{ color:var(--muted); }}
.tiles {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:12px; margin-top:16px; }}
.tile {{ background:var(--card); border:1px solid var(--line); border-radius:10px; padding:12px 14px; }}
.tile b {{ display:block; font-size:22px; font-variant-numeric:tabular-nums; }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:10px; padding:12px; overflow-x:auto; }}
table {{ border-collapse:collapse; width:100%; font-variant-numeric:tabular-nums; }}
th,td {{ text-align:right; padding:7px 8px; border-bottom:1px solid var(--line); white-space:nowrap; }}
th:first-child,td:first-child,td.reason {{ text-align:left; }} td.reason {{ white-space:normal; min-width:220px; color:var(--muted); font-size:13px; }}
th {{ color:var(--muted); font-weight:600; font-size:13px; }}
.pos {{ color:var(--pos); }} .neg {{ color:var(--neg); }}
svg {{ width:100%; height:auto; }} polyline {{ fill:none; stroke:var(--accent); stroke-width:2.5; }}
circle {{ fill:var(--accent); }} line.zero {{ stroke:var(--line); stroke-dasharray:4 4; }}
</style></head><body><main>
<h1>Paper trading P&amp;L</h1>
<p class="muted">PAPER mode only. No real orders. Refreshes every minute.</p>
<div class="tiles">
  <div class="tile"><span class="muted">Total net P&amp;L (Rs)</span><b>{_money(total)}</b></div>
  <div class="tile"><span class="muted">Trading days</span><b>{len(rows)}</b></div>
  <div class="tile"><span class="muted">Trades / win rate</span><b>{n_trades} / {(100 * wins / n_trades if n_trades else 0):.0f}%</b></div>
  <div class="tile"><span class="muted">Worst day (Rs)</span><b>{_money(worst)}</b></div>
</div>
{open_html}
<h2>Cumulative net P&amp;L</h2>
<div class="card">{chart or '<p class="muted">Chart appears after the first trading day.</p>'}</div>
<h2>Daily report</h2>
<div class="card"><table>
<tr><th>Date</th><th>Trades</th><th>W/L</th><th>Gross</th><th>Charges</th><th>Net</th><th>Cumulative</th></tr>
{day_rows}</table></div>
<h2>Recent closed trades</h2>
<div class="card"><table>
<tr><th>Closed (IST)</th><th>Symbol</th><th>Side</th><th>Qty</th><th>Entry</th><th>Exit</th><th>Exit reason</th><th>P&amp;L</th><th style="text-align:left">Entry reason</th></tr>
{trade_rows}</table></div>
</main></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.split("?")[0] == "/api/daily":
            body = json.dumps(daily_summary(load_journal()), indent=2).encode()
            ctype = "application/json"
        elif self.path.split("?")[0] in ("/", "/index.html"):
            body = render_html(load_journal(), load_state()).encode()
            ctype = "text/html; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # read-only dashboard
        self.send_error(405)

    def log_message(self, *args):
        pass


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--report", action="store_true", help="print the daily P&L table")
    ap.add_argument("--serve", action="store_true", help="serve the dashboard")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    args = ap.parse_args()
    if args.serve:
        print(f"Dashboard on http://{args.host}:{args.port}  (Ctrl-C to stop)")
        ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()
    else:
        print(text_report(load_journal()))


if __name__ == "__main__":
    main()
