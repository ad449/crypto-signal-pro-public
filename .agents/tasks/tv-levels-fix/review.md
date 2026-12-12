# TradingView chart opened with signal's Entry/SL/TP levels

The TradingView button in the Performance page now opens the chart with the current signal's levels encoded as `csp_*` query parameters (pair, type, timeframe, entry, sl, tp, rr, trail), and a new autostart block in the TradingView content script reads those parameters on page load, reconstructs the signal object, and feeds it into the existing Pine Script injection path so Entry/SL/TP lines are drawn on the chart. The parameters are stripped from the URL via `history.replaceState` after being read, so a manual refresh doesn't redraw. No manifest change was needed: the existing `https://www.tradingview.com/*` permission and content script registration already cover the pages involved, and the `tabs` permission covers the `browser.tabs.create` call. The button's style and click behavior are unchanged, and the recorded build (webpack, all 4 configs) is green on the commit.

**Watch for:** the risk-reward value sent to the chart is always 0 because the button reads the camelCase `sig.riskReward` while the signals feeding this page arrive snake_case from the `/performance` endpoint (confirmed), so the TP label on TradingView reads "1:2R" regardless of the signal's actual RR. Also, if the content script's symbol-mismatch path triggers a full page navigation, the autostart draw dies silently (likely).

**Verdict**: APPROVED

## High-level view

The fix is a URL-parameter handoff between two extension surfaces: the popup button builds a TradingView chart URL carrying the signal's levels, and the content script that already runs on tradingview.com consumes them. The entry, SL, TP, pair, type, timeframe, and trail values do propagate end to end: the button computes them with snake_case-plus-camelCase fallbacks, and the content script validates them (finite, entry > 0) before drawing. The `risk_reward` field is the one that falls through — the button reads only the camelCase name, and the page's signals are snake_case, so the chart always draws with the hardcoded RR fallback of 2.

The manifest already matches the content script on `https://www.tradingview.com/*`, so no permission changes were required, and the strip-then-draw sequencing (read params, rewrite URL, then wait for the chart container) is sound for a page-load-triggered draw.

The draw itself rides on the pre-existing Pine Editor automation (open editor, paste script, click Add to chart), which is DOM-selector-dependent and unchanged by this commit. The new failure mode specific to this change is that the symbol-switch helper can perform a full navigation, which would abandon the in-flight autostart draw with no retry, since the URL parameters have already been stripped.

The working tree also contains unrelated in-flight changes (python-engine endpoints, App.tsx, ChartPage, version bumps to 1.3.20) belonging to other workflow steps; the commit under review touches only `src/popup/components/PerformancePage.tsx` and `src/content/index.ts`, and the built `dist/` artifacts contain the new code in both `content.js` and `performance.js`.

<details>
<summary>Issues (3)</summary>

1. **RR never propagated** — `csp_rr` is built from `sig.riskReward` only, but `/performance` `recent` rows are snake_case (`risk_reward`), so the chart always falls back to RR 2 and the TP label reads "1:2R". Use `sig.risk_reward ?? sig.riskReward` like the row's own `rr` computation does.
2. **Symbol-switch navigation abandons the draw** — if the opened chart's page text doesn't contain the pair (slow load, symbol param not applied), `switchSymbol` sets `window.location.href` and the autostart draw is lost with no retry, since `csp_*` params were already stripped from the URL. Consider carrying the levels through that navigation or re-reading from the stripped state.
3. **Draw proceeds on missing chart DOM** — `waitFor` resolves `null` on timeout and autostart continues anyway, so on a slow chart load the Pine Editor automation runs against an unmounted UI and fails into a clipboard fallback that has no user gesture (likely blocked in Firefox). Gate the draw on the container actually appearing.

</details>

<details>
<summary>Details</summary>

### Level handoff via csp_* URL params

The button computes `entryP`, `slP`, `tpP` from `sig.entry`, `sig.stop_loss ?? sig.stopLoss`, and `sig.take_profit ?? sig.takeProfit`, which matches the snake_case shape that `/performance` returns in `recent` (raw DB rows: `entry`, `stop_loss`, `take_profit`, `timeframe`, `pair`, `type`, `trail_activate`). Pair, type, and timeframe are sent as-is and the trail value uses a `trailActivate ?? trail_activate` fallback, so all of those reach the content script intact. The content script's `readSignalFromUrl` validates entry/SL/TP are finite and entry is positive before drawing, which means a signal with a zero level is silently skipped rather than drawing a line at 0 — acceptable, but the user sees a plain chart with no indication the levels were dropped.

The one field that doesn't make it is risk-reward. The button sends `String(sig.riskReward ?? 0)`; for snake_case signals this is `undefined`, so the param is `"0"`, and the content script's `parseFloat(...) || 2` turns it into 2. The consequence is confined to label text: `buildPineScript` embeds `riskReward` in the TP label ("TP $X 1:2R") and in the indicator title, but line positions come from entry/SL/TP, which are correct. Fixing it is a one-liner: mirror line 297's `sig.risk_reward ?? sig.riskReward` fallback.

### Autostart lifecycle in the content script

The autostart runs once per document load at `document_idle`, reads the params, rewrites the URL, then waits up to 20 seconds for a chart container selector before sleeping 3 more seconds and drawing. Two gaps in that flow.

First, `waitFor` returns `null` on timeout rather than rejecting, and the return value is ignored. When the chart hasn't mounted in 20 seconds, `drawSignalOnTV` proceeds anyway; its symbol check reads `document.title + body text` on a half-loaded page, likely misses the pair, and calls `switchSymbol`, which ends with `window.location.href = ...` for a fresh chart URL — a full navigation. That kills the in-flight draw, and since the `csp_*` params were already stripped, the reloaded page has no signal to draw. The result is a chart at the right symbol with no levels and no error surfaced to the user. Even when the page is fine, the `pageText.includes(pairBase)` heuristic is weak: "ETHFI" doesn't appear in "ETHFIUSDT"-free body text if the toolbar hasn't rendered, and `BTC` appears in unrelated text (ads, watchlist), so the switch may be both spuriously triggered and spuriously skipped.

Second, the whole mechanism depends on TradingView tolerating unknown query params on `https://www.tradingview.com/chart/` and not rewriting the URL before `document_idle`. The commit message asserts TV ignores them, and the symbol param is preserved, so this is plausible but only verifiable by opening the built extension; if TV were to redirect and drop the query string, the autostart never fires.

The Pine Editor automation itself (CodeMirror dispatch, textarea, clipboard, execCommand fallbacks) is pre-existing and out of scope, but note that the clipboard fallback inside `injectPineScript` runs without a user gesture in this autostart path, so in Firefox it will likely throw and be swallowed, leaving no script on the chart if the earlier paste methods fail.

### Firefox and manifest posture

Nothing in the change touches credential or trust boundaries; the URL params carry only price levels, and the existing `https://www.tradingview.com/*` content-script match plus the `tabs` permission are exactly what the new code path requires. (confirmed)

### Test coverage and build

The recorded results in the commit message state `npm run build` compiled all 4 webpack configs and jest passed 18/18. I did not re-run the suites per instructions; I verified the built artifacts in `dist/` contain the new `csp_*` code in both `content.js` and `performance.js`, so the shipped bundle matches the source change. Not tested: any automated test of the URL handoff or the autostart path — the jest suite predates this feature, and the end-to-end behavior (params → content script → Pine Editor) is only verifiable manually in a browser with the extension loaded.

### Unrelated changes in the working tree

The uncommitted modifications (`python-engine/*`, `src/popup/App.tsx`, `src/popup/components/ChartPage.tsx`, version bumps) belong to other in-flight work in this workflow, not to the committed TradingView fix. They were excluded from this review's scope; the commit under review (2 files, 70 insertions) is self-contained.

</details>

<details>
<summary>Files changed</summary>

- `src/popup/components/PerformancePage.tsx` — TradingView button now appends `csp_*` query params carrying the signal's pair, type, timeframe, entry, SL, TP, RR, and trail.
- `src/content/index.ts` — new `readSignalFromUrl`/`autostartFromUrl`: reads `csp_*` params on load, strips them from the URL, and drives the existing Pine Script injection.

Full diff: `git show 79d45ff`

</details>
