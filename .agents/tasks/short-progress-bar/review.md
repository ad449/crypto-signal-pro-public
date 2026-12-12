# Review — SHORT progress bar direction fix

Commit under review: `633f0e8` (fix: progress bar direction for SHORT trades), files `src/popup/components/PerformancePage.tsx` and `src/trader.js`. No uncommitted changes touch these two files (working-tree modifications are in unrelated files).

## Root cause and fix

The old code in `PerformancePage.tsx` set `barLo = tp` / `barHi = sl` for SHORTs, so the TP end of the bar sat at 0% (left) and SL at 100% (right) — the opposite of the SL-left / TP-right labels. `trader.js` used `|mark - entry| / tpDist`, which grows toward TP regardless of direction, so a short moving toward SL looked like progress.

The fix introduces a single `toBar()` that pins SL at 0% and TP at 100% for both directions (`LONG: (p - sl) / (tp - sl)`, `SHORT: (sl - p) / (sl - tp)`), and makes the trader.js card progress direction-aware (`towardTp = LONG ? mark - entry : entry - mark`, clamped 0..100, colour by P&L sign).

## Acceptance check (recomputed independently with node)

SHORT entry=0.3766, SL=0.388948, TP=0.358079 (SL > entry > TP, as a short should be):

- entry → 40.00% (SL=0%, TP=100%)
- live price 0.380 (UP, toward SL) → **28.99%**, i.e. LEFT of entry, in the SL danger zone — movement toward SL. ✔
- live price 0.370 (DOWN, toward TP) → 61.38%, RIGHT of entry. ✔

LONG entry=100, SL=98, TP=104: entry 33.33%, price 102 → 66.67% (toward TP), price 99 → 16.67% (toward SL), SL=0%, TP=100%. LONG behaviour unchanged. ✔

`trader.js`: SHORT @0.380 → 0% (red, against), @0.367 → 51.8% (green); LONG @102 → 50% (green), @99 → 0% (red). ✔

Supporting markup is consistent with the new normalisation: SL danger zone width is `entryPct` (SL is at 0% by definition), the pending live-price diamond and label are positioned by `livePricePct` with a 0.4s `left` transition, and its colour now follows P&L direction (`liveInProfit`) rather than raw price direction, which is correct for shorts. These are the only two progress-bar sites in `src/` (grep for `toBar`/`barLo`/`progress`).

The coder's recorded verification (tsc, webpack build, jest 18 tests passing) was read from the commit message and not re-run, per instructions; the numeric spot-check above is an independent recomputation of the formulas in the committed code, which match the recorded values exactly.

## Findings

1. **[Minor, scope] Unrelated UI change bundled into the fix commit.** The same commit replaced the in-app "📈 Chart" button (which opened `chart.html` with entry/SL/TP/strategy URL params, added in fd961a8) with an external TradingView link plus an Entry/SL/TP reference row. This is not part of the progress-bar fix and changes what the user sees: the button now opens tradingview.com instead of the extension's own chart page. It appears intentional and self-contained, and it does not affect the acceptance case, but it should have been a separate commit; confirm the external-link behaviour is wanted, otherwise restore the `chart.html` navigation.

2. **[Note] trader.js short-against fill shows 0%.** When a short's mark is above entry, progress clamps to 0% and the bar renders a red 0-width fill, so the card gives no visual magnitude of how far price ran toward SL (the Signal page bar does, via the live diamond position). Acceptable, but worth knowing the two surfaces differ by design.

## Verdict

The direction logic is now correct for both directions, the acceptance case (SHORT @0.380 → toward SL) passes, and LONG behaviour is unchanged. **APPROVED** — finding 1 should be confirmed or split out, but it does not block this fix.
