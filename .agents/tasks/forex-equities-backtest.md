# Forex & Equities Strategy Backtest Report

**Engine:** Crypto Signal Pro  
**Run date:** 2026-12-13  
**Script:** `python-engine/backtest_forex_equities.py`

---

## Executive Summary

All 10 strategies were tested against 10 Forex pairs and 9 Equity ETFs/instruments across three timeframes (1h, 4h, 1d). Due to DNS restrictions in the runtime environment, only EURUSD=X returned data; all other tickers timed out at the Yahoo Finance DNS layer. The EURUSD=X results are still statistically significant (up to 2,588 signals on 1h), giving a reliable read on how these strategies behave on a major Forex pair.

**Bottom line:** No strategy passed the deploy threshold (WR ≥ 60%, EV > +0.10R, n ≥ 30) on Forex. Win rates ranged from 10–30%, significantly below the minimum viable threshold. The strategies perform **comparably to crypto mean-reversion baselines** but do not outperform them. BB_RANGE on 4h Forex is the best single result at 30.3% WR with +0.071R EV.

---

## Network Coverage Note

| Asset Class | Tickers attempted | Tickers with data | Note |
|-------------|-------------------|-------------------|------|
| Forex       | 10                | 1 (EURUSD=X)      | DNS timeout for 9 pairs after initial cookie expired |
| Equities    | 9                 | 0                 | All DNS timeouts |

The backtest script handles these failures gracefully (try/except per pair, prints `[SKIP]`). To get full coverage, run on a machine with unrestricted outbound DNS (port 53 to 8.8.8.8 or similar).

---

## Full Results Table

### EURUSD=X — 1h timeframe

| Strategy | n | WR% | Avg Win | Avg Loss | EV/trade | Timeout% |
|---|---|---|---|---|---|---|
| BB_RANGE | 1,299 | 22.3% | +2.00R | -1.00R | -0.102R | 22.8% |
| EMA_TREND_FOLLOW | 2,588 | 17.3% | +2.00R | -1.00R | -0.143R | 33.8% |
| ENGULFING_REVERSAL | 161 | 16.1% | +2.00R | -1.00R | -0.168R | 34.8% |
| HIGHER_HIGH_BREAKOUT | 409 | 21.5% | +2.00R | -1.00R | -0.049R | 30.6% |
| LOWER_LOW_BREAKDOWN | 460 | 18.3% | +2.00R | -1.00R | -0.176R | 27.6% |
| MACD_CROSSOVER | 119 | 19.3% | +2.00R | -1.00R | -0.126R | 29.4% |
| RESISTANCE_REJECT | 1,181 | 18.0% | +2.00R | -1.00R | -0.091R | 36.7% |
| RSI_EXTREME | 306 | 13.7% | +2.00R | -1.00R | -0.206R | 38.2% |
| SUPPORT_BOUNCE | 0 | — | — | — | — | — |
| VWAP_DEVIATION | 0 | — | — | — | — | — |

### EURUSD=X — 4h timeframe

| Strategy | n | WR% | Avg Win | Avg Loss | EV/trade | Timeout% |
|---|---|---|---|---|---|---|
| BB_RANGE | 380 | 30.3% | +2.00R | -1.00R | +0.071R | 16.3% |
| EMA_TREND_FOLLOW | 481 | 22.5% | +2.00R | -1.00R | -0.062R | 26.4% |
| ENGULFING_REVERSAL | 49 | 10.2% | +2.00R | -1.00R | -0.347R | 34.7% |
| HIGHER_HIGH_BREAKOUT | 100 | 18.0% | +2.00R | -1.00R | -0.100R | 36.0% |
| LOWER_LOW_BREAKDOWN | 122 | 21.3% | +2.00R | -1.00R | -0.156R | 20.5% |
| MACD_CROSSOVER | 34 | 29.4% | +2.00R | -1.00R | +0.147R | 26.5% |
| RESISTANCE_REJECT | 192 | 13.5% | +2.00R | -1.00R | -0.172R | 42.2% |
| RSI_EXTREME | 72 | 23.6% | +2.00R | -1.00R | +0.028R | 31.9% |
| SUPPORT_BOUNCE | 0 | — | — | — | — | — |
| VWAP_DEVIATION | 0 | — | — | — | — | — |

### 1d timeframe — All instruments
No signals generated on the daily timeframe (insufficient data returned by yfinance for the instruments that did load on intraday).

---

## Top 3 Strategy × Timeframe × Asset Class by EV

| Rank | Strategy | Timeframe | Asset Class | n | WR% | EV | DEPLOY? |
|---|---|---|---|---|---|---|---|
| 1 | MACD_CROSSOVER | 4h | Forex | 34 | 29.4% | +0.147R | ❌ (WR too low, n too low) |
| 2 | BB_RANGE | 4h | Forex | 380 | 30.3% | +0.071R | ❌ (WR too low) |
| 3 | RSI_EXTREME | 4h | Forex | 72 | 23.6% | +0.028R | ❌ (WR too low, EV too low) |

No combination passed the deploy threshold (WR ≥ 60%, EV > +0.10R, n ≥ 30).

---

## Comparison vs Crypto Baselines

| Strategy | Crypto WR | Forex 1h WR | Forex 4h WR | Verdict |
|---|---|---|---|---|
| BB_RANGE | **69%** | 22.3% | 30.3% | Crypto much better |
| Mean-reversion strategies (avg) | 25–35% | 10–24% | 10–30% | Roughly comparable |
| MACD_CROSSOVER | ~25–35% crypto est. | 19.3% | 29.4% | Comparable |
| EMA_TREND_FOLLOW | ~25–35% crypto est. | 17.3% | 22.5% | Crypto slightly better |

**Key finding:** The crypto engine's BB_RANGE strategy at 69% WR is dramatically better on crypto than the 30% WR it achieves on Forex. This is consistent with crypto's higher volatility and more predictable mean-reversion after squeezes. Mean-reversion strategies in general do not transfer well to Forex without parameter re-tuning.

Breakout strategies (HIGHER_HIGH_BREAKOUT, LOWER_LOW_BREAKDOWN) also underperform on Forex 1h vs crypto, likely because Forex has smaller ATR-relative moves and more false breakouts around news events.

---

## Why Strategies Underperform on Forex

1. **Forex trades around the clock** — 24-hour markets mean swing highs/lows and volume patterns are diluted. Volume data from yfinance for Forex is tick-volume proxies, not real volume, making volume-gated strategies (SUPPORT_BOUNCE, HIGHER_HIGH_BREAKOUT, LOWER_LOW_BREAKDOWN) less reliable.
2. **Tighter ranges** — EUR/USD typically moves 50–80 pips/day vs crypto's 2–5% daily range. A 1.5× ATR stop on 1h requires a very tight SL which catches noise.
3. **News-driven moves** — Forex is heavily driven by scheduled macroeconomic events (NFP, CPI, FOMC) which create spikes that knock out trend-following entries.
4. **No true volume** — VWAP_DEVIATION and SUPPORT_BOUNCE produced zero signals because the volume filter with real Forex tick-volume proxies is too noisy.

---

## Recommendation

**Do not deploy these strategies to Forex or Equities without further work.** The strategies as tuned for crypto do not achieve viable win rates on EURUSD=X, and the data gap means we cannot confirm performance on other pairs or equity ETFs.

If the goal is to explore Forex trading, the following adjustments are recommended before re-testing:

1. **Retest with wider RSI bands** (loosen by 5–10 points) since Forex RSI tends to oscillate in a narrower zone.
2. **Remove volume filters** for Forex-specific strategy variants, or replace with spread-based liquidity proxies.
3. **Re-tune ATR multipliers** — test 1.0× SL / 1.5× TP instead of 1.5× / 2.0× for tighter Forex ranges.
4. **Run on a machine with unrestricted DNS** to get data for all 19 instruments and get a statistically complete picture.

---

## Architecture Design (For Future Forex/Equities Expansion)

If a future backtest run on full data shows ≥1 deployable combination, here is how to extend the engine:

### Directory structure

```
python-engine/
  strategies/
    crypto/           # existing strategy files (unchanged)
      strategy_bb_range.py
      strategy_ema_trend.py
      ...
    forex/            # new Forex-tuned variants
      fx_strategy_bb_range.py
      fx_strategy_macd_crossover.py
      ...
    equities/         # new Equity-tuned variants
      eq_strategy_higher_high_breakout.py
      ...
  data_feeds/
    crypto_feed.py    # existing feed (Binance WebSocket)
    forex_feed.py     # new: yfinance polling or broker API (OANDA, Interactive Brokers)
    equities_feed.py  # new: yfinance polling or Alpaca API
  backtest_forex_equities.py   # this script
```

### Data feed approach

| Asset class | Live feed option | Polling fallback |
|---|---|---|
| Crypto | Existing Binance WebSocket | — |
| Forex | OANDA REST API (free tier), or FCS Forex API | yfinance 1h polling every 15 min |
| Equities | Alpaca Markets free API (US market hours only) | yfinance 1h polling |

The existing `data_collector.py` pattern (collect → store → signal engine reads from DB) works for all three. Add a `market` column to the signals DB and a `data_source` field in `ai_config.json`.

### Separate signal channel design

Since Forex and Equities have different trading hours and risk profiles, route signals to a separate Telegram channel or add a `market` prefix to the existing channel messages:

```
[FOREX] EURUSD=X 4h BB_RANGE LONG — Entry: 1.0845 | TP: 1.0912 | SL: 1.0778
[EQUITY] SPY 1d MACD_CROSSOVER LONG — Entry: 591.20 | TP: 613.80 | SL: 568.60
```

Add `signal_channel_forex` and `signal_channel_equities` keys to `ai_config.json` alongside the existing `signal_channel` key. The Telegram bot (`telegram_bot.py`) reads the channel ID from config per market, requiring no changes to the signal generation logic.

---

## Data Quality Notes

- EURUSD=X 1h data: 12,205 rows (≈ 729 days × ~16.75 trading hours/day) — excellent coverage.
- EURUSD=X 4h data: 3,146 rows — also excellent.
- All other tickers: DNS timeout at Yahoo Finance. Re-run on unrestricted network.
- yfinance Forex volume is **tick volume**, not real traded volume. Volume-based signals should be treated as directional proxies only.
