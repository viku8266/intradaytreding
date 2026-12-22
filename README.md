# Intraday paper-trading agent (Claude Code + Groww MCP)

Claude Code is the decision maker. Groww's MCP server supplies market data. A
local **paper broker** simulates the trades, and code-level risk rules decide
what is allowed. **This kit cannot place real orders**: a hook blocks every
Groww tool that could place, modify or cancel one.

```
08:15  "do today's research"  →  web research → one brief per stock with sources (save_stock_brief)
09:00  "make today's plan"     →  regime + tradeable stocks, setups, sides, within the briefs (save_daily_plan)
/loop 5m  →  Claude Code reads CLAUDE.md
               ├─ groww MCP  (read-only: prices, 5-min candles)
               ├─ paper MCP  (account, indicators → snapshot, daily plan,
               │              lookup_history → propose_trade → enter_trade(proposal_id), exits)
               ├─ hooks/risk_guard.py  (blocks real orders; re-checks the proposal before entry)
               └─ hooks/log_tool_call.py (records every tool call)
15:35  "review today"         →  verdict per trade, mistakes, lessons checked; proposes lessons you approve
           →  state/paper_state.json, state/agent.db (SQLite), state/journal.jsonl
```

**Plan → check → execute.** Claude never enters a trade directly. It proposes
one, and the code checks it against the risk rules, **today's plan** (is the
stock tradeable, is the side and setup allowed, trade budget), and the
**strategy rules in `trading/strategies.py`**, recomputed from the stored
indicator snapshot rather than from numbers Claude typed. Only an approved
proposal can be executed, once, within 3 minutes, with exactly the checked numbers.

## Risk rules (`config.json`)

| Rule | Value |
|---|---|
| Capital | Rs 10,000 |
| Max loss per trade (stop hit) | 1% = Rs 100 |
| Daily loss limit (then halts for the day) | Rs 200 |
| Max trades per day / open at once | 4 / 1 |
| Max position value (no leverage) | Rs 10,000 |
| Minimum reward : risk | 1.5 |
| New entries | 09:20–15:00 IST |
| Square-off | from 15:10 IST |

These rules are checked twice: in the paper broker and again in the hook. Claude
is also blocked from editing `config.json`, `hooks/`, `trading/`, `state/` and
the Claude settings. To change a rule, edit `config.json` yourself.

## Setup (on your Google Cloud VM or laptop)

For a full step-by-step Google Cloud VM setup and daily routine for paper
trading on live prices, see [docs/VM_SETUP.md](docs/VM_SETUP.md).

1. Clone this repository onto the machine and go into it:
   ```bash
   git clone https://github.com/viku8266/intradaytreding.git && cd intradaytreding
   ```
2. Create the Python environment (Python 3.10+):
   ```bash
   python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
   ```
3. Check that everything works:
   ```bash
   .venv/bin/python -m pytest -q
   ```
4. **Connect a Groww MCP server for market data.** Groww's API access and the
   MCP server you pick determine the exact command. Read the server's code
   first, since it will hold your Groww credentials. It **must be named `groww`**,
   so its tools show up as `mcp__groww__...` and the hook can guard them:
   ```bash
   claude mcp add --scope project groww -- <command that starts the Groww MCP server>
   ```
   Put API keys in environment variables or a `.env` file (git-ignored), never in
   `.mcp.json` or the repo. It needs tools for the last traded price and
   intraday candles.
5. Add NSE trading holidays to `holidays` in `config.json`.
6. Start Claude Code **from this folder** (inside `tmux` on a VM), approve the
   project's MCP servers and hooks when asked, and run `/mcp` to check that both
   `paper` and `groww` are connected.

## Running a trading day

Before 09:15 IST, refresh your Groww login if the token expired. Then, inside Claude Code:

```
do today's research per CLAUDE.md
```
Check the briefs: each stock's trade-today decision, the reasons and the source
links. Then:
```
make today's plan per CLAUDE.md
```
Check the plan it saves (regime, tradeable stocks, sides). It's in the journal,
or ask Claude to show `get_daily_plan`. Then start the loop:

```
/loop 5m run one trading cycle per CLAUDE.md
```
No briefs or no plan means no trades. After 09:15 briefs and the plan can only be
made stricter, and web search/fetch is blocked until 15:30.

**Research sources.** Briefs may only cite sites in `research_domains` in
`config.json` (NSE, BSE, SEBI and major financial news sites). Add a company's
investor-relations site there yourself if you want it used. Claude can't edit
`config.json`.

**Recorded candles.** Every candle passed to `compute_indicators` is stored in
the `candles` table of `state/agent.db`. Over time that becomes the dataset for
replay testing and backtests (Phase 4).

Leave it running. It stops opening trades at 15:00 and squares off from 15:10.
To leave tmux without stopping it, press `Ctrl-b` then `d`.

**Kill switch:** blocks all new entries immediately:
```bash
touch state/HALT
```
Remove it to allow trading again:
```bash
rm state/HALT
```

**See what happened:**
```bash
cat state/paper_state.json
```
```bash
tail -n 20 state/journal.jsonl
```
Every entry, exit, rejection and blocked call is in the journal, with the reason.

**Query the SQLite journal** (`state/agent.db`). The `events` table holds entries,
exits, rejections, blocks and stale-data skips; `tool_calls` holds every tool call
with its input and output (output cut at 4,000 characters). For example, today's
tool calls per tool:
```bash
sqlite3 state/agent.db "SELECT tool_name, COUNT(*), SUM(is_error) FROM tool_calls WHERE day = date('now','+330 minutes') GROUP BY tool_name"
```

## End-of-day review and lessons (Phase 5)

After 15:30, inside Claude Code:

```
review today per CLAUDE.md
```

Claude reads the facts the code computed: each trade, how far price moved for
and against it, whether the target was hit after a stop-out, and rejected
proposals by type. It gives every trade a verdict, lists mistakes, checks every
approved lesson, and may propose up to 3 new lessons with evidence. Read it with:

```bash
.venv/bin/python tools/review.py --day 2026-12-21
```

**Lessons only count once you approve them**, in your own terminal (Claude is
blocked from running these):

```bash
.venv/bin/python tools/lessons.py list --status proposed
```
```bash
.venv/bin/python tools/lessons.py approve 3
```

Use `reject` for a bad lesson and `retire` for one that's out of date. Approved
lessons are shown to Claude before every trade proposal, through
`lookup_history`, which the code requires within 30 minutes of each proposal.
Lessons are guidance only: they can't change any limit or rule enforced in code.
Keep about 10 at most.

## Testing strategies and the agent (Phase 4)

All of this runs on candles stored in `state/agent.db`. Candles are stored
automatically during trading. To build history faster, ask Claude after market
hours to "collect the last 60 days of candles per CLAUDE.md section S", or
import a CSV:

```bash
.venv/bin/python tools/import_candles.py candles.csv
```

**Backtest a strategy** (fills on the next candle's open, stop counted first if
a candle touches both, charges included):

```bash
.venv/bin/python tools/backtest.py --strategy trend_pullback --split 2026-12-01 --trades
```

**Try a new idea:** ask Claude to write it in `research/strategies/` and
backtest it. Drafts can never trade. A strategy trades only after you copy it
into `trading/strategies.py` and add its name to `approved_strategies` in
`config.json`.

**Replay a recorded day through the agent** with a simulated clock. A stand-in
`groww` server only shows candles that had finished by the simulated time:

```bash
.venv/bin/python tools/replay.py --day 2026-12-21 --dry-run      # list the steps
```
```bash
.venv/bin/python tools/replay.py --day 2026-12-21 --max-steps 5  # quick try
```

A full day is about 70 Claude runs on your plan's usage, so start small.
Results go to `state_replay/<day>/`, not your real journal.

**Failure-mode report** (rejected proposals by type, hook blocks, stale data,
tool errors, tool calls per cycle, research coverage, P&L):

```bash
.venv/bin/python tools/evaluate.py --from 2026-12-01 --to 2026-12-31
```

## Dashboard and daily P&L report

`dashboard.py` only reads the journal (`state/agent.db`, or `state/journal.jsonl`
before the database exists) and `state/paper_state.json`.
It has no way to place or change trades.

Daily P&L table in the terminal (run it after 15:30 each day):
```bash
.venv/bin/python dashboard.py --report
```

Web dashboard (daily table, cumulative P&L chart, recent trades; refreshes every minute).
Start it in its own tmux window:
```bash
.venv/bin/python dashboard.py --serve
```
It listens only on `127.0.0.1:8080`. To open it from your phone, install
`cloudflared` on the VM and start a quick tunnel in another tmux window:
```bash
curl -L -o cloudflared.deb https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64.deb && sudo dpkg -i cloudflared.deb
```
```bash
cloudflared tunnel --url http://127.0.0.1:8080
```
It prints a `https://<random>.trycloudflare.com` link. **Anyone with that link
can see your P&L**, and the link changes every time cloudflared restarts. For a
fixed, login-protected address, use a named tunnel on your own Cloudflare domain
with Cloudflare Access in front of it.

## Known limits of the paper broker

- Stops and targets are checked once per cycle using the candles' high and low,
  so fills are approximations: a stop fills at the stop price or worse, a target
  at exactly the target, and if both were touched the stop is assumed first.
- Charges are rough estimates (`brokerage_*`, `statutory_pct` in `config.json`).
  Check them against Groww's brokerage calculator.
- Each new day starts fresh. If positions were somehow left open overnight, the
  agent halts until you clear `state/paper_state.json` by hand.
- Claude Code plan usage limits can stop the loop mid-day. In paper mode that is
  harmless. Before going live, every entry must place a stop-loss order **at the
  broker**, so positions stay protected if the agent stops.

## Before any real money

Run this in paper mode for several weeks and judge it on **net P&L after charges**
and the worst day, not the best day. Going live needs more work that this kit
deliberately doesn't do yet:
- wiring real orders with a broker-side stop-loss on every entry,
- tracking live positions and P&L from the broker instead of the paper state,
- registering the VM's static IP with Groww (SEBI retail algo rules).
