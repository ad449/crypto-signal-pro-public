# Review: view-chart task — Pass 1

**Commit:** `fd961a8` feat: add View Chart button for pending signals + /candles endpoint + URL-params mode in ChartPage  
**Build recorded:** both bg and popup compiled successfully (exit 0, no TS errors)

---

## Task 1 — GET /candles endpoint (`python-engine/main.py`)

**Shape**: Returns `{"pair": ..., "tf": ..., "candles": [{time, open, high, low, close, volume}]}`. ✅  
**Not-found behaviour**: `candle_store.get(key, [])` returns `[]` on miss; endpoint returns `{"pair": ..., "tf": ..., "candles": []}` — never raises 404. ✅  
**limit parameter**: `store_candles[-limit:]` slices to last N. ✅  
**time normalization**: Millisecond timestamps (> 9_999_999_999) are divided by 1000; second-precision timestamps pass through unchanged. lightweight-charts requires UTC seconds. ✅  
**Syntax**: Syntactically valid Python; FastAPI type annotations are correct (`pair: str`, `tf: str`, `limit: int = 150`). ✅  
**No unrelated main.py signal logic modified**: only the new endpoint block was added between the `/prices` and `/health` endpoints. ✅

## Task 2 — 📈 Chart button in SigRow (`src/popup/components/PerformancePage.tsx`)

**isPending guard**: The resolved/pending branch is `{resolved ? (<>WIN/LOSS badges...</>) : (<>Open badge + Chart button</>)}` at PerformancePage.tsx line 388. The Chart button is in the `else` (non-resolved) branch only. ✅  
**URL hash format**: `browser.runtime.getURL('chart.html') + '#' + params` where params is `pair=...&tf=...&type=...&entry=...&sl=...&tp=...&confidence=...&strategy=...` with optional `trail=...`. ✅  
**Encoding**: All values passed through `encodeURIComponent`. ✅  
**tabs.create call**: Uses `browser.tabs.create({ url: ... })` which is the correct WebExtension API. ✅

## Task 3 — URL-params mode in ChartPage (`src/popup/components/ChartPage.tsx`)

**getCandleParamsFromUrl()**: Parses `window.location.hash.slice(1)` via `URLSearchParams`. Returns `null` if `pair` or `tf` is absent (correctly detects signalId-only URLs). Parses all required fields: pair, tf, type, entry, sl, tp, confidence, strategy, trail (optional). ✅  
**Mode detection**: `useEffect` at line 139 checks `getCandleParamsFromUrl()` first; if present, takes the params path and `return`s early, skipping signalId path entirely. ✅  
**renderCandleParamChart()**: Creates chart → `addCandlestickSeries` → Entry (blue `#58a6ff` dotted) → SL (red `#ef5350` dashed) → TP (green `#26a69a` dashed) → Trail (yellow `#d29922` LargeDashed, conditional on `trail > 0`). ✅  
**Visible range**: `main.timeScale().setVisibleRange({ from: vis[0].time, to: vis[vis.length-1].time })` where `vis = cands.slice(-100)`. ✅  
**Navbar**: When `!signal && candleParams`, displays pair, type, tf, confidence%, strategy. ✅  
**Existing signalId path unchanged**: The `renderCharts` useCallback and the `GET_SIGNAL_DETAIL` branch are unmodified. The `renderCandleParamChart` function is separately defined and does not interfere. ✅

**useCallback ordering**: `renderCandleParamChart` is declared at line 489 after the `useEffect` at line 139. This is safe — React effects fire after the full render cycle, by which time all `useCallback` values in the same component body are already initialized. The existing `renderCharts` (line 192) uses the same pattern and was already working. ✅

## Strategy files / signal logic

No strategy files (`strategy_*.py`, `pattern_engine.py`, `ml_scorer.py`, `guard.py`) were modified. The diff shows only `main.py`, `db.py`, `demo_trader.py`, `App.tsx`, `PerformancePage.tsx`, `ChartPage.tsx`, `package.json`, and `manifest.json` changed. Signal logic in `main.py` was not touched. ✅

## Build evidence

Commit message records: "Build result: both bg and popup compiled successfully (exit 0, no TS errors)". ✅

---

**Verdict: APPROVED** — no blockers found.
