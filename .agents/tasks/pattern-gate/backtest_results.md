# Pattern-conflict gate backtest — resolved signals replay

Generated: 2026-12-15 14:27:37 UTC (mode: all resolved signals)

Gate core: pattern_engine.evaluate_conflict() (FEAT-001 forming patterns + raw confirmed detectors) evaluated on the candle window ending exactly at each signal's candle_time — no post-fire candle is used.

## Coverage

- resolved signals loaded from signals.db: 1208
- evaluated at fire-time state: 1208
- skipped_no_candles (no candles available for the pair×tf window): 0
- skipped_short_window (window < 50 candles): 0
- gate decisions served from candles_cache.json decision cache: 1208
- Binance REST requests performed this run: 0 (warm-cache reruns perform 0)

## Overall — all resolved signals

| metric | value |
|---|---|
| signals evaluated | 1208 |
| pass (gate open) W/L | 123W / 683L |
| pass WR | 15.3% |
| blocked W/L | 99W / 303L |
| save rate (blocked losses / blocked total) | 75.4% |
| wins lost (blocked wins) | 99 |
| blocked-R lost (sum rr of blocked wins) | +225.10R |
| blocked-R saved (sum |rr| of blocked losses) | +303.00R |

## Live-source resolved signals only

| metric | value |
|---|---|
| signals evaluated | 75 |
| pass (gate open) W/L | 24W / 15L |
| pass WR | 61.5% |
| blocked W/L | 19W / 17L |
| save rate (blocked losses / blocked total) | 47.2% |
| wins lost (blocked wins) | 19 |
| blocked-R lost (sum rr of blocked wins) | +22.31R |
| blocked-R saved (sum |rr| of blocked losses) | +17.00R |

## Per-strategy pass vs blocked

| strategy | total | pass W/L | pass WR | blocked W/L | save rate | wins lost |
|---|---|---|---|---|---|---|
| MTF_SHORT | 893 | 47W/602L | 7.2% | 38W/206L | 84.4% | 38 |
| EMA_BEAR_EMA50_TOUCH_REJECT | 100 | 19W/15L | 55.9% | 28W/38L | 57.6% | 28 |
| EMA_BEAR_EMA21_TOUCH_REJECT | 73 | 8W/26L | 23.5% | 10W/29L | 74.4% | 10 |
| PUMP_EXHAUSTION_SHORT | 56 | 25W/21L | 54.3% | 6W/4L | 40.0% | 6 |
| FVG_FILL | 26 | 6W/5L | 54.5% | 9W/6L | 40.0% | 9 |
| VOLUME_SPIKE_PUMP | 24 | 12W/1L | 92.3% | 7W/4L | 36.4% | 7 |
| EMA_BEAR_RSI_PEAK_TURN | 11 | 0W/3L | 0.0% | 0W/8L | 100.0% | 0 |
| PEAK_REVERSAL_SHORT | 8 | 4W/4L | 50.0% | 0W/0L | 0.0% (0 blocks) | 0 |
| VWAP_REJECTION | 4 | 1W/2L | 33.3% | 0W/1L | 100.0% | 0 |
| VOLUME_SPIKE_DUMP | 3 | 0W/2L | 0.0% | 0W/1L | 100.0% | 0 |
| EMA_CROSSOVER | 3 | 0W/1L | 0.0% | 0W/2L | 100.0% | 0 |
| (unlabeled) | 2 | 0W/0L | 0.0% (no rows) | 0W/2L | 100.0% | 0 |
| BB_RANGE | 2 | 0W/0L | 0.0% (no rows) | 0W/2L | 100.0% | 0 |
| BREAKOUT_LONG | 2 | 1W/0L | 100.0% | 1W/0L | 0.0% | 1 |
| PATTERN_ASCENDING_TRIANGLE | 1 | 0W/1L | 0.0% | 0W/0L | 0.0% (0 blocks) | 0 |

## Blocking-pattern correctness (all resolved signals)

| blocking pattern | blocks | then LOSS | then WIN | correctness (loss/blocks) |
|---|---|---|---|---|
| Double Bottom | 187 | 138 | 49 | 73.8% |
| Bull Flag | 103 | 89 | 14 | 86.4% |
| Inverse Head & Shoulders | 62 | 48 | 14 | 77.4% |
| Bullish Engulfing | 21 | 18 | 3 | 85.7% |
| Double Top | 11 | 5 | 6 | 45.5% |
| Bear Flag | 10 | 0 | 10 | 0.0% |
| Rising Channel | 3 | 1 | 2 | 33.3% |
| Head & Shoulders | 3 | 3 | 0 | 100.0% |
| Ascending Triangle | 1 | 1 | 0 | 100.0% |
| Falling Channel | 1 | 0 | 1 | 0.0% |

## Blocking-pattern correctness (live-source signals only)

| blocking pattern | blocks | then LOSS | then WIN | correctness (loss/blocks) |
|---|---|---|---|---|
| Double Top | 11 | 5 | 6 | 45.5% |
| Bear Flag | 10 | 0 | 10 | 0.0% |
| Double Bottom | 8 | 6 | 2 | 75.0% |
| Head & Shoulders | 3 | 3 | 0 | 100.0% |
| Bull Flag | 2 | 2 | 0 | 100.0% |
| Inverse Head & Shoulders | 1 | 1 | 0 | 100.0% |
| Falling Channel | 1 | 0 | 1 | 0.0% |

## Live-set impact

| metric | value |
|---|---|
| live resolved signals | 75 |
| live WR before gate | 57.3% (43W/32L) |
| live WR after gate (passing rows only) | 61.5% (24W/15L of 39) |
| live blocked W/L | 19W / 17L |
| live save rate | 47.2% |
| live wins lost | 19 |
| live blocked-R lost | +22.31R |
| live blocked-R saved | +17.00R |
| live net R impact of the gate | -5.31R |

## Same-direction forming patterns (TASK-4 tagging note)

- signals carrying at least one forming pattern aligned with their own direction: 889 (121W / 768L)

These rows are the ML-feature candidates for indicators['forming_pattern']; the gate never blocks on them, they only annotate.

## Detector-tightening effect (FEAT-002 switches)

| tightening switch | raw confirmed emissions (all ON) | emissions with this switch OFF | delta |
|---|---|---|---|
| TIGHTEN_HS_SHOULDERS | 15 | 25 | +10 |
| TIGHTEN_DOUBLE_ATR | 15 | 15 | +0 |
| TIGHTEN_BOUNDARY_TOUCHES | 15 | 18 | +3 |
| TIGHTEN_WEDGE_BIAS | 15 | 15 | +0 |

- detect_patterns() (RSI/EMA/volume-filtered confirmed path) emitted on 1 of 1208 fire-time windows — its filters, not the tightened structure checks, are the binding constraint on confirmed emission.
- raw confirmed detector emissions across all fire-time windows (switches ON): 15 (Ascending Triangle=2, Head & Shoulders=10, Inverse Head & Shoulders=1, Rising Wedge=1, Symmetrical Triangle=1)
- resolved signals with source='pattern' (emitted by the confirmed pattern engine itself): 1 rows, 0W/1L — the confirmed-emission WR reference population.

| pattern name | historical rows mentioning it in indicators | W | L | WR |
|---|---|---|---|---|
| Bearish Engulfing | 141 | 25 | 116 | 17.7% |
| Bearish Harami | 35 | 15 | 20 | 42.9% |
| Hanging Man | 8 | 0 | 8 | 0.0% |
| Shooting Star | 3 | 0 | 3 | 0.0% |
| Tweezer Top | 2 | 0 | 2 | 0.0% |
| Evening Star | 2 | 2 | 0 | 100.0% |
| Ascending Triangle | 1 | 0 | 1 | 0.0% |

Verdict on tightening: confirmed-pattern emission on fire-time windows is dominated by the RSI/EMA/volume filters (detect_patterns emitted 1 signals), so tightening changes the raw structural detector acceptance counts tabulated above, not the emitted confirmed-signal set. Every switch OFF emits at least as many raw confirmed patterns as ON — tightening never loosens a surviving confirmed signal on this history. The indicators-mention table above is the WR reference for pattern names.

## Root-cause case

- POLUSDT 4h LONG LOSS (candle_time 1797249600, fired 2026-12-14): see the blocking-pattern table above — this row is expected in the blocked bucket with a bearish forming pattern (Double Top) as its reason.
POLUSDT 4h LONG LOSS at candle_time 1797249600: blocked_by='Double Top', forming=['Double Top', 'Double Bottom']

