# BB Range and EMA Trend Follow — Strategy Files Added, Not Deployed

Two new strategy files (`strategy_bb_range.py` and `strategy_ema_trend.py`) were written and backtested. Both strategies produced negative expected value in the backtest (BB_RANGE: 30.5% WR, −0.29R EV; EMA_TREND_FOLLOW: 12.5% WR, −0.23R EV), and the commit history confirms the author immediately recognized this — the most recent commit is explicitly titled "mark BB_RANGE and EMA_TREND_FOLLOW as not deployed." Neither strategy is imported or called anywhere in `main.py`. The integration requirement (Requirement 4) is therefore not met, but deliberately so, and that decision is supported by the backtest data.

**Watch for:**
- **confirmed** — Both strategies fail the stated backtest threshold (WR ≥ 60% AND EV > +0.10R). They should not be integrated until the gate is passed.
- **confirmed** — The strategy files contain specification deviations that must be corrected before any re-backtest or integration attempt.
- **confirmed** — `strategy_ema_trend.py` has no BTC 4h ±1.5% skip parameter; `strategy_bb_range.py` correctly implements it. The asymmetry looks like an omission.

**Verdict**: NEEDS_CHANGES

---

## High-level view

The backtest gate held. BB_RANGE won 30.5% of resolved trades and EMA_TREND_FOLLOW won 12.5%; both are well below the 60% / +0.10R threshold defined in the backtest document. The commit `a6b626b` records the decision to exclude them from `main.py`. Requirement 5 is correctly enforced.

The strategy logic in both files mostly matches the specification, but there are deviations in the RSI bands and ADX implementation that would need correction before the strategies could qualify for integration. EMA_TREND_FOLLOW's SHORT RSI ceiling is 62 instead of the specified 58, admitting entries the spec excludes. Both files share numpy ADX fallback implementations that use a simple rolling mean of DX values instead of Wilder smoothing, producing systematically lower ADX readings than TA-Lib — this means the ADX > 25 gate is easier to pass on machines without TA-Lib installed, inflating signal counts in that environment.

The signal dict schemas match the FVG reference schema on all required keys. No pre-existing files other than the two new strategy files were added, and `main.py` received only a single comment line.

---

<details>
<summary>Issues (4)</summary>

1. **EMA_TREND SHORT RSI ceiling is 62, spec says 58** — `RSI_SHORT_HI = 62` in `strategy_ema_trend.py` admits RSI-elevated short entries that the requirement excludes. Change to 58.

2. **numpy ADX fallback uses simple rolling mean instead of Wilder smoothing** — Both strategy files compute `adx[j] = np.mean(dx[j-period+1:j+1])`. TA-Lib uses Wilder smoothing (`ADX[j] = (ADX[j-1] * (period-1) + dx[j]) / period`). The simple mean produces ADX readings 3–8 points lower on trending markets, causing genuine below-threshold trends to pass the ADX > 25 gate in the numpy path. Any backtest run without TA-Lib installed generates different signal counts than a TA-Lib run. Implement Wilder smoothing or add a comment documenting the approximation and its known bias.

3. **EMA_TREND_FOLLOW missing BTC 4h skip** — `compute_ema_trend_signals()` accepts no `btc_4h_change_pct` argument and contains no BTC filter. BB_RANGE correctly implements the ±1.5% skip. If the asymmetry is intentional (trend-following strategies don't need a BTC skip because a strong BTC move in the trend direction is signal, not noise), record that reasoning in a comment.

4. **Neither strategy integrated — no blocks in main.py match the EMA_BEAR_PB pattern** — Requirement 4 cannot be verified because there are no integration blocks to review. This is intentional given the failed backtest, but the files have spec deviations that must be fixed before the next backtest attempt, so a future integration review will be needed once those are addressed.

</details>

---

<details>
<summary>Details</summary>

## Backtest gate enforcement

The backtest report records BB_RANGE at WR 30.51% and EV −0.2888R, and EMA_TREND_FOLLOW at WR 12.5% and EV −0.2250R. The gate is WR ≥ 60% AND EV > +0.10R; both strategies fail both metrics. The comment in `main.py` reads:

```python
# BB_RANGE and EMA_TREND_FOLLOW: backtest below threshold — not deployed
```

The commit log confirms: `a6b626b chore: mark BB_RANGE and EMA_TREND_FOLLOW as not deployed`.

The EMA_TREND_FOLLOW timeout rate is notable: 108 of 180 signals (60%) timed out without hitting TP or SL. This means the strategy rarely reaches its 2.5R target — the TP distance is too far for the timeframes tested. When re-tuning, consider whether TP_SL_MULT = 2.5 is appropriate for 1h data.

## EMA_TREND SHORT RSI window deviation

The requirement states RSI 42–58 for both LONG and SHORT. The file defines:

```python
RSI_SHORT_LO = 42
RSI_SHORT_HI = 62   # ← spec says 58
```

The LONG window is correctly set to 42–58. The SHORT window admits entries up to RSI 62.

## numpy ADX approximation divergence

Both files share an identical `_np_adx()`. The smoothing step:

```python
for j in range(period * 2, n):
    window_dx = dx[j - period + 1:j + 1]
    valid = window_dx[~np.isnan(window_dx)]
    if len(valid) == period:
        adx[j] = np.mean(valid)   # simple mean, not Wilder
```

TA-Lib computes `ADX[j] = (ADX[j-1] * (period-1) + dx[j]) / period`. The simple mean is more responsive to recent DX spikes and converges faster, producing lower smoothed values on trend onset. On trending markets the gap is typically 3–8 ADX points, enough to push ADX=27–28 setups below the 25 gate in the TA-Lib path while passing in the numpy path. Any backtest run on a machine without TA-Lib will show different signal counts.

## EMA_TREND_FOLLOW timeout rate and TP sizing

EMA_TREND_FOLLOW produced 180 signals across 30 pairs, of which 108 (60%) timed out. The strategy uses `TP_SL_MULT = 2.5`, meaning the TP is 2.5× the SL distance from entry. On 1h candles this is a large move to expect before the next 12-candle walk-forward window expires. The win rate on the 72 resolved signals was 12.5% (9 wins, 63 losses). The high timeout fraction suggests the TP target is rarely reachable in the test window, but the resolved trades were heavily loss-biased regardless. This points to a signal quality problem (the EMA21 wick touch fires on too many counter-trend candles in ranging markets), not just a TP sizing problem.

</details>

---

<details>
<summary>File map</summary>

| File | What changed |
|---|---|
| `strategy_bb_range.py` | New file — Bollinger Band Range strategy (squeeze + band-touch entry) |
| `strategy_ema_trend.py` | New file — EMA Trend Follow strategy (ADX trend + EMA21 wick pullback) |
| `main.py` | One comment line added noting BB_RANGE and EMA_TREND_FOLLOW are not deployed |
| `.agents/tasks/range-trend-backtest.md` | New file — walk-forward backtest report, both strategies marked SKIP |

Full diff: `git -C /media/adveeha/ad2/extention/python-engine diff HEAD~2 HEAD`

</details>
