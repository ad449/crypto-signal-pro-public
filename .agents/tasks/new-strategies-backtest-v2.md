# New Strategies Backtest v2 — Full Report

**Pairs tested:** 40 (mix of large-cap, mid-cap, meme coins)  
**Candles per pair per TF:** 500  
**Simulation:** $10 margin × 10x leverage = $100 position  
**Data source:** Binance Futures REST API (`fapi.binance.com/fapi/v1/klines`)  
**Pass threshold:** WR ≥ 60% AND EV > +0.10 R AND signals ≥ 10  

---

## Summary Table

| Strategy | TF | Signals | WR% | Avg Win R | Avg Loss R | EV | Timeout% | Result |
|---|---|---|---|---|---|---|---|---|
| SUPPORT_BOUNCE | 1h | 115 | 26.1% | 1.846 | -1.000 | -0.2577 | 25.2% | ❌ FAIL |
| SUPPORT_BOUNCE | 4h | 145 | 10.3% | 1.909 | -1.000 | -0.6991 | 44.8% | ❌ FAIL |
| RESISTANCE_REJECT | 1h | 106 | 19.8% | 1.900 | -1.000 | -0.4254 | 34.9% | ❌ FAIL |
| RESISTANCE_REJECT | 4h | 74 | 29.7% | 2.019 | -1.000 | -0.1025 | 48.6% | ❌ FAIL |
| RSI_DIVERGENCE | 4h | 2218 | 4.9% | 2.500 | -1.000 | -0.8280 | 49.1% | ❌ FAIL |
| RSI_DIVERGENCE | 6h | 2357 | 4.6% | 2.500 | -1.000 | -0.8381 | 54.4% | ❌ FAIL |
| MACD_CROSSOVER | 1h | 635 | 17.8% | 2.000 | -1.000 | -0.4661 | 28.7% | ❌ FAIL |
| MACD_CROSSOVER | 4h | 676 | 14.8% | 2.000 | -1.000 | -0.5562 | 50.0% | ❌ FAIL |
| VWAP_DEVIATION | 15m | 203 | 23.6% | 3.017 | -1.000 | -0.0502 | 19.2% | ❌ FAIL |
| VWAP_DEVIATION | 1h | 2901 | 17.0% | 2.068 | -1.000 | -0.4797 | 22.0% | ❌ FAIL |
| HIGHER_HIGH_BREAKOUT | 1h | 264 | 16.3% | 2.000 | -1.000 | -0.5114 | 29.2% | ❌ FAIL |
| HIGHER_HIGH_BREAKOUT | 4h | 187 | 11.2% | 2.000 | -1.000 | -0.6631 | 24.6% | ❌ FAIL |
| LOWER_LOW_BREAKDOWN | 1h | 429 | 23.1% | 2.000 | -1.000 | -0.3077 | 24.0% | ❌ FAIL |
| LOWER_LOW_BREAKDOWN | 4h | 526 | 13.5% | 2.000 | -1.000 | -0.5951 | 47.7% | ❌ FAIL |
| ENGULFING_REVERSAL | 1h | 489 | 32.7% | 2.000 | -1.000 | -0.0184 | 9.8% | ❌ FAIL |
| ENGULFING_REVERSAL | 4h | 330 | 23.3% | 2.000 | -1.000 | -0.3000 | 25.8% | ❌ FAIL |

---

## Per-Strategy Breakdown

### S1: SUPPORT_BOUNCE

**1h** — ❌ FAIL
- Signals: 115
- Win Rate: 26.1%
- Avg Win R: 1.846
- Avg Loss R: -1.000
- EV/trade: -0.2577 R
- Timeout%: 25.2%

**4h** — ❌ FAIL
- Signals: 145
- Win Rate: 10.3%
- Avg Win R: 1.909
- Avg Loss R: -1.000
- EV/trade: -0.6991 R
- Timeout%: 44.8%

**Why it failed:** Win rate is 26% on 1h and only 10% on 4h — far below the 60% threshold. The 44.8% timeout rate on 4h shows the support level often gets violated slowly rather than producing a quick bounce. The raw ATR touch filter of 0.5× catches many false support tests during volatile crypto drawdowns.

**What would help:**
- Add a trend filter: only take LONG signals when price is above EMA200 (avoid trying to catch falling knives).
- Require two consecutive closes near support rather than a single touch.
- Narrow the ATR touch to 0.3× for cleaner entries.

---

### S2: RESISTANCE_REJECT

**1h** — ❌ FAIL
- Signals: 106
- Win Rate: 19.8%
- Avg Win R: 1.900
- Avg Loss R: -1.000
- EV/trade: -0.4254 R
- Timeout%: 34.9%

**4h** — ❌ FAIL
- Signals: 74
- Win Rate: 29.7%
- Avg Win R: 2.019
- Avg Loss R: -1.000
- EV/trade: -0.1025 R
- Timeout%: 48.6%

**Why it failed:** 4h shows the best WR (29.7%) and EV (-0.1025) of all S&R strategies — closest to passing. The bearish candle filter and RSI 55–75 window are good quality filters but still not enough to overcome how often crypto breaks resistance in bull conditions.

**What would help:**
- Add a volume-exhaustion filter: volume on the rejection candle should be *lower* than the breakout approach candle.
- Require bearish engulfing (not just close < open) for a stricter rejection signature.
- Test on a bear-market subset — resistance rejects tend to work better in downtrends.

---

### S3: RSI_DIVERGENCE

**4h** — ❌ FAIL
- Signals: 2218
- Win Rate: 4.9%
- Avg Win R: 2.500
- Avg Loss R: -1.000
- EV/trade: -0.8280 R
- Timeout%: 49.1%

**6h** — ❌ FAIL
- Signals: 2357
- Win Rate: 4.6%
- Avg Win R: 2.500
- Avg Loss R: -1.000
- EV/trade: -0.8381 R
- Timeout%: 54.4%

**Why it failed:** Signal count is extremely high (2000+) with only ~5% WR — the divergence detection logic fires on nearly every swing pair in every instrument. The core problem is that RSI divergence is a *leading* signal: price frequently continues the trend for many more bars before reversing (or never reverses). With a strict TP at 2.5× risk and a 1.5× ATR SL, nearly every trade hits the SL first.

**What would help:**
- Require a confirmed reversal candle (engulfing or pin bar) at the divergence point before firing.
- Require the RSI to cross back above/below 50 after the divergence — a momentum confirmation step.
- The strategy likely needs a minimum RSI extreme (e.g. RSI < 30 for bullish, > 70 for bearish) at the swing low/high to filter noise.

---

### S4: MACD_CROSSOVER

**1h** — ❌ FAIL
- Signals: 635
- Win Rate: 17.8%
- Avg Win R: 2.000
- Avg Loss R: -1.000
- EV/trade: -0.4661 R
- Timeout%: 28.7%

**4h** — ❌ FAIL
- Signals: 676
- Win Rate: 14.8%
- Avg Win R: 2.000
- Avg Loss R: -1.000
- EV/trade: -0.5562 R
- Timeout%: 50.0%

**Why it failed:** MACD crossovers are notoriously whipsaw-heavy in choppy crypto markets. The strategy fires on every histogram sign flip regardless of market regime. The 50% timeout rate on 4h shows half of trades run out of time — the signal is too slow for the timeout window.

**What would help:**
- Add a regime filter using ADX > 25 to only trade in trending markets.
- Require the MACD histogram to have been positive/negative for at least 3 consecutive bars before the cross, reducing whipsaws.
- Extend the TP to 3× risk on 4h given the larger timeout window.

---

### S5: VWAP_DEVIATION

**15m** — ❌ FAIL
- Signals: 203
- Win Rate: 23.6%
- Avg Win R: 3.017
- Avg Loss R: -1.000
- EV/trade: -0.0502 R
- Timeout%: 19.2%

**1h** — ❌ FAIL
- Signals: 2901
- Win Rate: 17.0%
- Avg Win R: 2.068
- Avg Loss R: -1.000
- EV/trade: -0.4797 R
- Timeout%: 22.0%

**Why it failed:** 15m is actually the closest to viable (EV -0.05 R, Avg Win R 3.0). The 1h has 2901 signals — far too many, suggesting the VWAP deviation threshold is too loose on that timeframe and fires constantly on trending instruments. When crypto trends hard, VWAP deviation keeps growing rather than reverting.

**What would help:**
- 15m: Increase the deviation threshold from 2.5% to 3.5% to cut noise, combine with RSI < 30 (not just < 40) for LONG.
- 1h: Add a "not trending" filter — ADX < 20 or Bollinger band width below median — to only take mean-reversion trades in range markets.
- Use session-based VWAP (reset every 24h) rather than a rolling window for more accurate anchor.

---

### S6: HIGHER_HIGH_BREAKOUT

**1h** — ❌ FAIL
- Signals: 264
- Win Rate: 16.3%
- Avg Win R: 2.000
- Avg Loss R: -1.000
- EV/trade: -0.5114 R
- Timeout%: 29.2%

**4h** — ❌ FAIL
- Signals: 187
- Win Rate: 11.2%
- Avg Win R: 2.000
- Avg Loss R: -1.000
- EV/trade: -0.6631 R
- Timeout%: 24.6%

**Why it failed:** Only 11–16% win rate. Breakout signals are frequently false in crypto — price closes above the 20-bar high, then immediately retraces (a common "stop-hunt breakout" pattern). The SL at the low of the breakout candle is wide relative to typical crypto candle bodies.

**What would help:**
- Require the breakout candle to close in the top 25% of its range (a "strong close" filter).
- Add a retest entry: wait for price to pull back and re-test the broken level before entering.
- Raise the volume threshold from 2× to 3× average to only capture true demand-driven breakouts.

---

### S7: LOWER_LOW_BREAKDOWN

**1h** — ❌ FAIL
- Signals: 429
- Win Rate: 23.1%
- Avg Win R: 2.000
- Avg Loss R: -1.000
- EV/trade: -0.3077 R
- Timeout%: 24.0%

**4h** — ❌ FAIL
- Signals: 526
- Win Rate: 13.5%
- Avg Win R: 2.000
- Avg Loss R: -1.000
- EV/trade: -0.5951 R
- Timeout%: 47.7%

**Why it failed:** Similar failure mode to S6. Breakdown signals in crypto frequently reverse quickly — especially for meme coins that crash then pump violently. The high signal count on 4h (526) with only 13.5% WR shows the 20-bar lowest-close level gets breached too frequently in bear conditions.

**What would help:**
- Add a momentum filter: require RSI < 40 on 4h to confirm downside momentum before firing SHORT.
- Remove meme coins (SHIB, PEPE, FLOKI, BONK, WIF, MEME, LUNC) from this strategy — their extreme volatility creates many false breakdowns.
- Require two consecutive closes below the breakdown level.

---

### S8: ENGULFING_REVERSAL

**1h** — ❌ FAIL
- Signals: 489
- Win Rate: 32.7%
- Avg Win R: 2.000
- Avg Loss R: -1.000
- EV/trade: -0.0184 R
- Timeout%: 9.8%

**4h** — ❌ FAIL
- Signals: 330
- Win Rate: 23.3%
- Avg Win R: 2.000
- Avg Loss R: -1.000
- EV/trade: -0.3000 R
- Timeout%: 25.8%

**Why it failed:** The best-performing strategy in terms of raw WR (32.7% on 1h) and lowest timeout% (9.8%). EV is -0.0184 on 1h — the closest to breakeven of all strategies. The RSI filter (30–50 for LONG, 50–70 for SHORT) is a good quality gate but the engulfing pattern alone is not predictive enough in noisy crypto markets.

**What would help:**
- Add a key-level filter: only fire at a known support/resistance level (combine with S1/S2 swing detection).
- Require the engulfing body to be at least 1× ATR in size to filter micro-engulfings.
- 1h is very close to viable — a stricter RSI (25–45 for LONG) could push it over the threshold.

---

## Deployment Decision

**No strategy+timeframe combination passed all thresholds in this run.**

All 8 strategies require parameter tuning before production deployment.

### Best Candidates for Next Round of Tuning

| Strategy | TF | Current EV | Gap to Pass | Priority Fix |
|---|---|---|---|---|
| ENGULFING_REVERSAL | 1h | -0.0184 | WR needs +27.3pp | Add key-level filter + RSI tighten |
| RESISTANCE_REJECT | 4h | -0.1025 | WR needs +30.3pp | Volume exhaustion + engulf confirm |
| VWAP_DEVIATION | 15m | -0.0502 | WR needs +36.4pp | Raise deviation to 3.5%, RSI < 30 |
| SUPPORT_BOUNCE | 1h | -0.2577 | WR needs +33.9pp | Add EMA200 trend filter |

ENGULFING_REVERSAL (1h) and VWAP_DEVIATION (15m) are structurally sound — their failure is due to loose filters, not a broken premise. They are the highest-priority candidates for a tuned backtest v3.

---

## Passing Strategies JSON

```json
[]
```

No strategies passed WR ≥ 60% AND EV > +0.10 R in this run.

---

## Deployment Note (Auto-generated by deploy step)

**Deployment skipped — no strategies met the pass threshold.**

The deploy step ran against this report and found zero entries in the passing strategies list. No new `strategy_*.py` files were created and no changes were made to `main.py` or the `/config` endpoint.

### Root causes common to all 8 strategies

Every strategy tested here is a mean-reversion or pattern-based approach evaluated against raw crypto candles without any market-regime gate. In a trending market (which crypto spends most of its time in), mean-reversion entries accumulate losses faster than they recover. The shared fix across all strategies is a regime filter — ADX > 25 to confirm trending conditions (for breakout strategies) or ADX < 20 to confirm ranging conditions (for mean-reversion strategies) — before any entry.

### Next action

Run `backtest_new_strategies_v3.py` with the following per-strategy improvements applied:

| Priority | Strategy | TF | Key change |
|---|---|---|---|
| 1 | ENGULFING_REVERSAL | 1h | Add key-level gate (1× ATR from swing high/low) + tighten RSI to 25–45 LONG / 55–75 SHORT + require engulf body ≥ 1× ATR |
| 2 | VWAP_DEVIATION | 15m | Raise deviation threshold to 3.5%, tighten RSI to < 30 LONG / > 70 SHORT, add ADX < 20 range filter |
| 3 | RESISTANCE_REJECT | 4h | Add volume-exhaustion check (rejection candle volume < approach candle volume), require bearish engulfing body |
| 4 | SUPPORT_BOUNCE | 1h | Add EMA200 trend filter (price above EMA200 for LONG only), require two consecutive closes near support |
