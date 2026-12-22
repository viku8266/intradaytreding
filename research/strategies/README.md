# Draft strategies

Claude (or you) can write candidate strategies here as `<name>.py` and
backtest them with `tools/backtest.py --strategy <name>` or the `run_backtest`
tool. **Drafts can never trade.** The trading code only loads strategies built
into `trading/strategies.py`, and only those listed in `approved_strategies` in
`config.json`.

A draft defines two functions that take the indicator snapshot from
`compute_indicators` (fields: `last_close`, `last_candle`, `vwap`, `ema9`,
`ema21`, `rsi14`, `atr14`, `day_high`, `day_low`, `low_last3`, `high_last3`,
`opening_range_high`, `opening_range_low`, `volume_vs_avg20`, `trend`, ...):

```python
def signal(snap: dict, sides: str) -> dict | None:
    """Return {"side": "BUY"|"SELL", "entry": float, "stop": float, "target": float} or None."""

def check(snap: dict, side: str, entry: float, stop: float, target: float) -> list[str]:
    """Return the list of rules this trade breaks (empty = valid)."""
```

## Path to approval

1. Write the draft with exact rules. Vague ideas don't count.
2. Backtest it on enough recorded days with a split date. Judge it on
   **out-of-sample** net P&L after charges, worst day and number of trades
   (at least 30).
3. If it holds up, you copy it into `trading/strategies.py` and run it in
   paper mode by adding its name to `approved_strategies`.
4. After a few weeks of paper results, decide whether to keep it.
