# Plan: building the intraday trading agent

Guided by *AI Engineering*, Chapter 6 (RAG and Agents): an agent is its
environment plus its tools; plans are validated before execution; reflection
improves it; evaluation means measuring each failure mode.

## 1. Agent definition

- **Environment:** NSE intraday trading through Groww, 09:15–15:30 IST.
- **Two stages, kept apart:**

| | Research stage | Trading stage |
|---|---|---|
| When | Before the open and evenings | Every 5 min in market hours |
| Speed | Slow is fine | Must finish well inside 5 min |
| Web access | Yes (web search/fetch) | **No**: news can never trigger an order directly |
| Output | Stock briefs, approved strategy rules | Paper (later real) trades |

### Tool inventory

| Group | Tools | Stage |
|---|---|---|
| Read the environment | Groww LTP, 5-min candles, positions, funds; trade journal | Both |
| Research | Web search/fetch (reliable sources only, source link recorded); events calendar (results, dividends, splits, board meetings); NSE/BSE announcements, F&O ban and ASM/GSM lists; market context (NIFTY/sector trend, India VIX, opening gap); historical candles | Research |
| Capability extension | Indicators, position sizing, market calendar/holidays, **backtest** | Both |
| Write actions | `enter_trade`, `exit_trade` (paper now), always behind the risk hook | Trading |

Keep the trading loop short (3–6 tool calls per cycle): errors compound over
steps (95% per step ≈ 60% over 10). Anything that can be code stays code.

## 2. Plan → check → execute

1. **Plan (Claude):** a trade proposal in a fixed format: symbol, side, entry,
   stop, target, setup checks passed, confidence, and the brief it relies on.
2. **Check (code, optionally a second Claude as reviewer):** risk rules
   (`core.check_entry` + hook), entry price = latest Groww price, candles fresh,
   stock marked tradeable in today's brief, setup allowed by the approved strategy.
3. **Execute:** paper broker now, real broker later.

**Automation levels:** 0 = paper, automatic · 1 = real orders, each approved
by a human · 2 = real orders automatic within hard limits.

## 3. Planning at two levels

- **Pre-market (~09:00):** regime classification (trending / range-bound /
  volatile / event or expiry day), watchlist, key levels, trade budget.
  "No trade today" is a valid result.
- **Intraday cycles:** short plans inside the daily plan; parallel watchlist
  fetch, if-branches for exit/entry, repeat every 5 minutes.

### Stock brief (one per stock, every morning)

```
INFY — 22 Dec
Trade today: YES
Events: none (results 14 Jan)
News: sector positive (source: link)
Levels: prev-day high 1512, low 1488; gap +0.4%
Regime: trending up with NIFTY IT
Allowed setups: trend pullback (long only)
```

Stocks with results, surveillance flags or F&O ban that day are marked NO.

## 4. Strategy creation pipeline

1. **Propose:** Claude writes exact, codeable rules (entry, stop, target,
   filters). Vague ideas are rejected.
2. **Backtest:** months of 5-minute data, after charges; validate on data the
   idea was not built from.
3. **Paper trade:** a few weeks on live prices.
4. **Human approval:** only then added to the approved strategy file the
   trading loop reads. Claude never switches strategies on its own.

## 5. Reflection

- **Per cycle (ReAct):** log reasoning → tool call → result for every action.
- **End of day (Reflexion):** grade each trade and each "no trade"; write
  lessons to `lessons.md`. Lessons are suggestions for the human; they never
  change `config.json`, the risk code or the approved strategies by themselves.

## 6. Memory and retrieval

- **Short-term (context):** compact account summary and today's brief, not
  long histories.
- **Long-term:** trade journal in SQLite. Before an entry, query it (RAG over
  tabular data), e.g. results of similar setups on this stock in the last 30
  days. SQL/keyword search first; embeddings only if they clearly help.
- **Structured state** (positions, P&L) lives in files and the database, never
  only in the model's memory.
- **Web content** is treated as untrusted data (rumours, stale news, prompt
  injection): it informs briefs, which are reviewed, and never orders.

## 7. Tool selection

Keep the inventory small, log call counts and failure rates per tool, remove
tools that don't help, merge tools always called together (e.g. candles +
indicators → `scan_watchlist`).

## 8. Evaluation (by failure mode)

| Failure type | Measure |
|---|---|
| Planning: wrong tool / parameters | malformed calls; entry ≠ latest price; stop on wrong side |
| Goal: rules broken | risk-hook rejections (should fall over time) |
| Reflection error | claimed trades/exits missing from the journal |
| Tool failure | stale/missing Groww data, API errors, broken research sources |
| Research quality | briefs with missing sources; trades taken on event days |
| Efficiency | tool calls, tokens, seconds per cycle |
| Outcome | net P&L after charges, worst day, win rate, avg win vs avg loss |

**Replay harness:** record real days of candles and replay them through the
agent with a simulated clock, to score changes in an evening.

## 9. Phases

| Phase | Work | Done when |
|---|---|---|
| **0** ✅ | Paper kit: risk rules, hook, paper broker, `CLAUDE.md` | built |
| **1** ✅ Foundations | Log every tool call with parameters (PostToolUse hook); data-freshness checks; journal → SQLite; fix no-trades-before-11:00 | every cycle reconstructable from logs |
| **2** ✅ Plan, check, execute | Trade-proposal format and checks; pre-market planner and regime classifier | proposals checked before any order |
| **3** ✅ Research stage | Research tools (web, events, announcements, market context, historical candles); daily stock briefs; trading loop reads briefs | briefs produced each morning with sources; NO stocks skipped |
| **4** ✅ Strategy pipeline + evaluation | Backtest tool, replay harness, failure-mode metrics, strategy proposal → backtest → paper → approval | strategies scored on 20+ recorded days after charges (tools built; needs recorded data) |
| **5** ✅ Reflection and memory | End-of-day review, `lessons.md`, journal lookups before entries | lessons in reviews; hard rules unchanged |
| **6** Paper on live data | 4+ weeks on the Google Cloud VM ([setup guide](docs/VM_SETUP.md)) | 40+ trades, positive net after charges, daily limit never breached, no hook-bypass attempts |
| **7** Real money | Level 1 with broker-side stop-loss on every entry, static IP registered; then Level 2 | Level 1 clean for 2+ weeks |
