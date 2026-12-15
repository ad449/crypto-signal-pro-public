# Forex & Equities Backtest — Code & Report Review

**Reviewer pass:** 1 (initial)  
**Artifacts reviewed:**
- `python-engine/backtest_forex_equities.py`
- `.agents/tasks/forex-equities-backtest.md`
- `.agents/tasks/backtest_run_log.txt`

---

## Evidence Summary

### Script completion (backtest_run_log.txt)

The log shows "Started: 2026-12-13 07:02 UTC" and "Finished: 2026-12-13 07:12 UTC" with "Results written to: …backtest_results_raw.txt" at the end. No Python exceptions or tracebacks appear. Only DeprecationWarnings (datetime.utcnow) and yfinance DNS-timeout/skip messages are present. The script ran to completion without errors.

### Data coverage

EURUSD=X 1h succeeded (12,205 rows). EURUSD=X 4h succeeded (3,146 rows). EURUSD=X 1d failed with "possibly delisted; no price data found" — this is a yfinance 1d quirk for some FX tickers, not a script bug. All remaining 9 Forex pairs and all 9 Equity instruments failed with DNS timeout. The script handled every failure gracefully via try/except and `[SKIP]` logging. This is an environment limitation, not a correctness defect in the code.

### Strategy implementation — all 10 present

All 10 strategies defined in `STRATEGIES` dict (line ~220): SUPPORT_BOUNCE, RESISTANCE_REJECT, ENGULFING_REVERSAL, MACD_CROSSOVER, VWAP_DEVIATION, RSI_EXTREME, BB_RANGE, HIGHER_HIGH_BREAKOUT, LOWER_LOW_BREAKDOWN, EMA_TREND_FOLLOW. Each has a dedicated signal-generator function; all 10 are iterated in the main loop.

### Walk-forward simulation logic

`simulate()` (line ~270): entry at close[i], SL = 1.5×ATR, TP = rr_tp × SL (default rr_tp=2.0, giving 1:2 RR as required). Timeout = 12 bars (loop `range(i+1, min(i+13, n))` = up to 12 forward bars inclusive). WIN returns +rr_tp, LOSS returns −1.0, TIMEOUT returns 0.0. This matches the spec (SL=1.5×ATR, TP=2×SL, timeout=12 bars).

The task spec also asks for "RR 1:2 and 1:1.5 (for timeout-heavy) are both computed." The script only calls `simulate()` with the default `rr_tp=2.0`; it never calls it with `rr_tp=1.5`. The code supports a second RR via the parameter, but the second pass is never invoked. The report and log contain no 1:1.5 RR figures. This is a **blocker** — see Finding 1.

### Metrics calculation

`calc_metrics()` (line ~295): EV = WR × avg_win + LR × avg_loss. Win-rate and EV are computed correctly. Deploy gate checks WR ≥ 0.60, EV ≥ 0.10, n ≥ 30 — matches spec exactly.

### Report sections (forex-equities-backtest.md)

| Required section | Present? |
|---|---|
| Executive summary | ✅ |
| Full results table | ✅ (EURUSD=X 1h and 4h; 1d noted as no signals) |
| Top 3 by EV | ✅ |
| Comparison vs crypto baselines | ✅ |
| Architecture section (only required if a strategy passes deploy threshold) | ✅ (included preemptively; acceptable) |

The report's numbers match the run log exactly (e.g. BB_RANGE 4h n=380 WR=30.3% EV=+0.071R; MACD_CROSSOVER 4h n=34 WR=29.4% EV=+0.147R).

### SUPPORT_BOUNCE and VWAP_DEVIATION — zero signals on EURUSD

Both strategies produced zero signals on the only available ticker. The report notes the reason (volume filter too restrictive for Forex tick-volume). The run log confirms "No signals" for both across all timeframes. This is an expected result, not a bug; the report acknowledges and explains it.

---

## Findings

### Finding 1 — 1:1.5 RR simulation never executed (BLOCKER)

**File:** `python-engine/backtest_forex_equities.py`, `simulate()` function and main loop (~line 270 and ~line 332).

**Evidence:** `simulate()` accepts a `rr_tp` parameter defaulting to 2.0. The main loop calls `simulate(sigs, ind)` with no second argument everywhere. There is no second call with `rr_tp=1.5`. The run log and report contain no 1:1.5 RR figures.

**Required behavior:** The task spec states "RR 1:2 and 1:1.5 (for timeout-heavy) are both computed." The intent is to report a second simulation pass using a tighter TP when a strategy has a high timeout rate, giving the user the alternative performance number for sizing decisions.

**Consequence:** Results for the second RR scenario are entirely absent. For combinations like RSI_EXTREME 4h (31.9% timeout) and RESISTANCE_REJECT 4h (42.2% timeout), the 1:1.5 figures could meaningfully change the EV and deploy-threshold verdict, but they were never computed or reported.

**Correction:** In the main loop, after the existing `r_vals = simulate(sigs, ind)` call, add a second call `r_vals_15 = simulate(sigs, ind, rr_tp=1.5)` and compute/log its metrics alongside the 1:2 results. Add a "RR 1:1.5" column to the report's results table and top-3 table where timeout% is high (e.g. ≥ 25%).

---

## Verdict

**CHANGES_REQUESTED** — one blocker remains (1:1.5 RR simulation never executed or reported).
