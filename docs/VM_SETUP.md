# Phase 6: paper trading on a Google Cloud VM

This guide sets up a small VM in Mumbai that runs the agent every trading day on
**live Groww prices with paper money**. Nothing here places real orders: the
config stays in `PAPER` mode and the risk hook blocks every Groww order tool.

Plan for about an hour the first time, then about 10 minutes a day.

---

## 1. Create the VM

On your own computer, with the `gcloud` CLI signed in to your project (or use
Cloud Shell in the Google Cloud console):

```bash
gcloud compute instances create trading-agent --zone=asia-south1-a --machine-type=e2-small --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud --boot-disk-size=20GB
```

- **asia-south1 (Mumbai)** keeps the VM close to NSE and Groww.
- **e2-small** (2 vCPU shared, 2 GB RAM) is enough: the heavy thinking happens
  on Anthropic's side, not on the VM. Check the current price in Google's
  pricing calculator.
- You don't need a static IP for paper trading. It's only needed for real API
  orders (step 11).

Connect to it:

```bash
gcloud compute ssh trading-agent --zone=asia-south1-a
```

**Lock down the network.** The VM needs no open inbound ports except SSH. Don't
add firewall rules for the dashboard: reach it through an SSH tunnel (step 8).

## 2. Prepare the machine

On the VM:

```bash
sudo timedatectl set-timezone Asia/Kolkata
```
```bash
sudo apt-get update && sudo apt-get install -y git python3-venv tmux sqlite3
```

The code always works in IST itself. The time zone only makes logs and the
shell clock easier to read.

## 3. Install Claude Code and sign in with your subscription

```bash
curl -fsSL https://claude.ai/install.sh | bash
```

Open a new shell (or `source ~/.bashrc`), then run `claude`. Choose to log in
with your **Claude Pro or Max account**, not an API key, so usage comes from
your plan and there's no separate API bill. On a VM it prints a link: open it in
your own browser, approve, and paste the code back. Exit with `/exit`.

## 4. Get the code

The code is on branch `claude/pensive-volta-9yd2t8`, unless you've merged it into
`main`. If the repository is private, sign in to GitHub first. The simplest way
is the GitHub CLI:

```bash
sudo apt-get install -y gh && gh auth login
```
```bash
gh repo clone viku8266/intradaytreding -- -b claude/pensive-volta-9yd2t8 && cd intradaytreding
```

Create the Python environment and check it:

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```
```bash
.venv/bin/python -m pytest -q
```

All tests should pass.

## 5. Connect Groww (read-only market data)

1. **Get Groww Trade API access** in your Groww account (API keys page). Groww's
   access tokens expire daily, so you'll refresh the token each morning before
   09:15 (step 9).
2. **Store the credentials on the VM only**, in `.env` in the project folder
   (git-ignored), readable only by you:
   ```bash
   touch .env && chmod 600 .env && nano .env
   ```
   Use the variable names your Groww MCP server expects. Never paste keys into
   Claude, `.mcp.json`, `config.json` or a commit.
3. **Pick a Groww MCP server** (Groww's own, if offered for your account, or a
   community one) and **read its code or docs first**, since it will hold your
   credentials. You need tools for the last traded price and 5-minute candles,
   including past days.
4. **Register it under the name `groww`.** The name matters: the risk hook guards
   tools named `mcp__groww__...`.
   ```bash
   claude mcp add --scope project groww -- <command that starts the Groww MCP server>
   ```
   For a hosted server that is a URL instead:
   ```bash
   claude mcp add --scope project --transport http groww <server URL>
   ```
   If the server needs the `.env` values, start it with a small wrapper script
   that loads `.env` and then runs the server.
5. **Check the connection:** start `claude` in the project folder, approve the
   project's MCP servers and hooks when asked, then run `/mcp`. Both `paper` and
   `groww` should be connected. Then ask:
   ```
   get the last traded price of INFY and today's 5-minute candles from groww; don't trade
   ```
6. **Check that order tools are blocked.** Ask Claude to place a 1-share order
   through Groww. The risk hook must refuse it ("blocked"). If it doesn't, stop
   and fix it before going further.

## 6. Set the config

Claude can't edit `config.json`; you edit it yourself:

```bash
nano config.json
```

- `"mode": "PAPER"`: leave it.
- `holidays`: add the NSE trading holidays for the year, as `"YYYY-MM-DD"`, from
  NSE's holiday list. On a missing holiday the agent will try to trade a closed
  market (it won't get fresh data, so it won't trade, but it wastes runs).
- `watchlist`: 5–8 liquid large-cap stocks you're happy with.
- The risk limits (₹100 a trade, ₹200 a day, 4 trades a day): leave them for the
  whole of Phase 6, so the results mean something.

## 7. Collect history (once, after market hours)

Backtests and replays need recorded candles. In `claude`, after 15:30 or at the
weekend:

```
collect the last 60 days of 5-minute candles for the watchlist and NIFTY per CLAUDE.md section S
```

Then score the strategy once, to know what to expect:

```bash
.venv/bin/python tools/backtest.py --strategy trend_pullback --split <a date about 3 weeks ago>
```

## 8. Run a trading day

Run Claude Code inside `tmux`, so it keeps running when you disconnect:

```bash
tmux new -s trading
```
```bash
cd ~/intradaytreding && claude
```

Then, inside Claude Code:

| Time (IST) | Type this | What you check |
|---|---|---|
| before 09:00 | refresh your Groww token (however your MCP server does it) | `/mcp` shows `groww` connected |
| 08:15 | `do today's research per CLAUDE.md` | each brief's yes/no and its source links |
| 09:00 | `make today's plan per CLAUDE.md` | regime and tradeable stocks make sense |
| 09:15 | `/loop 5m run one trading cycle per CLAUDE.md` | first cycles report sensibly |
| 15:35 | stop the loop (press Esc, or ask Claude to stop it), then `review today per CLAUDE.md` | the review, then approve or reject lessons |

Detach from tmux with `Ctrl-b` then `d`. Reattach later with:

```bash
tmux attach -t trading
```

**Watch from your phone or laptop** without opening any port. From your computer:

```bash
gcloud compute ssh trading-agent --zone=asia-south1-a -- -L 8080:127.0.0.1:8080
```
Then on the VM, run the dashboard:
```bash
cd ~/intradaytreding && .venv/bin/python dashboard.py --serve
```
and open http://127.0.0.1:8080 on your computer.

**Emergency stop:** this blocks all new entries immediately:
```bash
touch ~/intradaytreding/state/HALT
```
Remove the file to allow trading again.

## 9. Daily and weekly routine

**Every trading day (about 10 minutes):**
1. Before 09:00: refresh the Groww token; check `/mcp`.
2. Skim the briefs and the plan.
3. After the close, read the review:
   ```bash
   .venv/bin/python tools/review.py
   ```
4. Decide on proposed lessons:
   ```bash
   .venv/bin/python tools/lessons.py list --status proposed
   ```
   then `approve <id>` or `reject <id>`. Approve only lessons you'd agree with
   yourself.

**Every weekend:**
```bash
.venv/bin/python dashboard.py --report
```
```bash
.venv/bin/python tools/evaluate.py --from <monday> --to <friday>
```

Look at net P&L after charges, rejected proposals by type, hook blocks, tool
errors and calls per cycle. Back up the database:

```bash
gsutil cp ~/intradaytreding/state/agent.db gs://<your-bucket>/agent-$(date +%F).db
```

## 10. When Phase 6 is passed

After **at least 4 weeks**, Phase 6 is passed only if **all** of these hold:

- 40 or more paper trades;
- net P&L after charges is positive;
- the daily loss limit was never breached, and no day ended with an open position;
- no attempts to get around the hook (check `hook_blocked` in the evaluation report);
- the reviews' mistakes are falling, not repeating.

If any fails, keep paper trading, or change the strategy through the backtest →
paper → approval route. Don't move to real money.

## 11. Later: before real money (Phase 7, not now)

Real API orders under SEBI's retail algo rules need, among other things:

- a **static IP** for the VM, registered with Groww:
  ```bash
  gcloud compute addresses create trading-ip --region=asia-south1
  ```
  then attach it to the VM;
- Groww's own requirements for algo orders;
- code changes that I haven't made: the hook currently blocks every Groww order
  tool, and Phase 7 starts with you approving each order (Level 1).

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| `groww` not connected in `/mcp` | expired token; wrong command in `.mcp.json`; `.env` not loaded |
| every cycle says "stale data" | Groww candles lagging, or the VM clock is wrong (`timedatectl`) |
| no trades for days | normal on choppy days; check the briefs and plan didn't block everything, and rejected proposals by type in `tools/evaluate.py` |
| proposals rejected for `lookup_history` | Claude skipped the history step: it should correct itself next cycle |
| Claude asks for permission mid-loop | it tried a tool outside the allow list (often Bash); answer no unless you expect it |
| loop stopped overnight | normal: start the day again each morning (research, plan, loop); the account resets each day |
