# Investigation 2 — Why the SHORT progress-bar fix is not visible to the user

## Summary answer

The fix is correct everywhere in the repo (source, `dist/`, git commit `633f0e8`), **but the extension actually running in the user's Firefox is an old, pre-fix build**. The extension is installed as an .xpi (`crypto-signal-pro@extension.xpi`, version 1.3.20) in both Firefox profiles, and that xpi's `performance.js` still contains the **old, inverted toBar math**. No release xpi was ever rebuilt after the Dec 5 fix, so the browser never received it. The bar the user is looking at is the **PerformancePage trade progress bar on `performance.html`**, and the copy rendering it in their browser has the pre-fix logic where, for SHORT trades, the bar's 0% edge is TP instead of SL — so a rising price (moving toward SL on a short) drives the cursor/fill toward the right side, which is labeled TP, with green coloring.

There is **no second rendering in the codebase that still has the bug** — `src/trader.js` (and its copy `dist/trader.js`) both contain the fixed direction-aware math, and `trader.html` has no progress bar at all. The stale copy is the **installed .xpi**, not a source file.

## Evidence

### 1. Which pages render a trade progress bar (full inventory)

Grep for "Progress to TP" / "prog-" / "trade-bar" across all `.ts`, `.tsx`, `.js`, `.html` under `src/` and `dist/`:

| Renderer | File | SHORT logic | Reachable? |
|---|---|---|---|
| PerformancePage (React) | `src/popup/components/PerformancePage.tsx` (bar math ~line 290–330, render ~line 453) | **Fixed** (SL pinned at 0% both directions) | Yes — `performance.html`, opened from the popup header (src/popup/App.tsx:211 `browser.tabs.create({url: 'performance.html'})`) |
| Demo-trader position card | `src/trader.js` (line ~352: `towardTp = isL ? (mark-entry) : (entry-mark)`) | **Fixed** | Not loaded by any page — `trader.html` does not reference it; webpack merely copies it to `dist/trader.js` (webpack.config.js:121) |
| trader.html page | `dist/trader.html` inline `<script>` (lines 233–486, `renderPositions` at line 333) | **No progress bar at all** (SL/TP shown as plain values) | Yes — opened from popup (App.tsx:325) |
| dashboard.html | `dist/dashboard.html` | No progress bar (RSI dashboard, 0 matches) | Yes |
| popup.html (SignalCard/SignalList) | `src/popup/components/SignalCard.tsx`, `SignalList.tsx` | No trade progress bar (only confidence bar and trail-bar) | Yes |

So the only live trade progress bar with SL/Entry/TP labels is PerformancePage on `performance.html`. That is what the user is looking at (pending SPK SHORT / ETHFI SHORT signal cards, green pulsing live-price diamond, "Progress to TP" bar).

### 2. The fix is correct in the repo

- `dist/performance.js` (rebuilt 2026-12-05 10:56): `y=r?h-g:g-h,v=e=>y>0?Math.min(Math.max((r?e-g:g-e)/y*100,0),100):50` — decoded: `span=|tp-sl|`, `toBar(p)= isLong?(p-sl):(sl-p) / span`, clamped 0–100, SL at 0% for both directions. Correct.
- `src/trader.js` + `dist/trader.js`: `y=n?g-p:p-g` (i.e., `towardTp = isLong ? mark-entry : entry-mark`), progress clamped 0–100, color green only when `towardTp >= 0`. Correct.
- Git: commit `633f0e8 fix: progress bar direction for SHORT trades` is HEAD on main.

### 3. The pre-fix math (what the user's browser is running)

`git show fd961a8:.../PerformancePage.tsx` lines 302–308:

```js
const barLo = isLong ? sl : tp;   // left edge of bar
const barHi = isLong ? tp : sl;   // right edge of bar
const span  = barHi - barLo;
const toBar = (p) => span > 0 ? clamp((p - barLo) / span * 100, 0, 100) : 50;
```

For a SHORT: `barLo = tp`, `barHi = sl`, so `(p - tp)/(sl - tp)`. Price rising toward SL **increases** this value → the cursor/fill moves right, to where the label says "TP", and the win zone (right of entry) is green. Exactly the reported symptom ("price going up but progress bar is going to TP", "SPK and ETHFI moving in green like they are in profit").

The minified form of this old logic is `y=r?g:h,v=(r?h:g)-y,j=e=>v>0?...((e-y)/v)...` — and that exact string is present in:

- `/media/adveeha/ad2/extention/update-server/releases/crypto-signal-pro-1.3.20.xpi` → `performance.js` (also `y=r?g:h`, and its `trader.js` still uses `Math.abs(g-p)/m*100` — the original `|mark-entry|` bug)
- `crypto-signal-pro-1.3.19.xpi` (same, built Dec 4 21:53)

### 4. What the user's browser is actually running (decisive evidence)

The extension is **installed as an .xpi**, not loaded unpacked from `dist/`:

- `/home/adveeha/.mozilla/firefox/3mm53ips.default-esr/extensions/crypto-signal-pro@extension.xpi`
- `/home/adveeha/.mozilla/firefox/jxy9x09a.default/extensions/crypto-signal-pro@extension.xpi`
- `/home/adveeha/.mozilla/extensions/crypto-signal-pro@extension.xpi`

All report `"version": "1.3.20"`, and their bundled `performance.js` contains **`y=r?g:h`** — the pre-fix, inverted toBar. None contains `y=r?h-g:g-h`.

Timeline:
- Latest release xpi `1.3.20` was built **Dec 4 23:17** (performance.js mtime inside the xpi).
- The fix was committed and `dist/` rebuilt **Dec 5 10:56**.
- **No 1.3.21+ xpi exists** in `update-server/releases/`, so nothing was ever shipped with the fix.

Additional packaging gap: `update-server/updates.json` (served at `http://localhost:8731/updates.json`) only lists updates up to **1.3.4**, so even the auto-update channel never reaches 1.3.20, let alone a fixed build. Also, `src/manifest.json` has **no `update_url`** under `browser_specific_settings.gecko`, so Firefox would not auto-update this install anyway; the xpi must be reinstalled manually.

The 1.3.20 xpi's `trader.js` also still carries the original `|mark-entry|` progress bug (`Math.min(100,Math.max(0,Math.abs(g-p)/m*100))`), so whichever bar the user looks at on that build is broken for shorts.

### 5. Question 3/4 of the brief (which page the user views)

The screenshot context (signals labeled "SPK SHORT" and "ETHFI SHORT" with a progress bar) matches the **PerformancePage pending-signal cards on `performance.html`** — it is the only surface that renders per-signal SL/Entry/TP progress bars. `trader.html` renders open demo-trading positions with SL/TP values but no progress bar; `popup.html` and `dashboard.html` have no trade progress bar. The stale xpi serves the pre-fix `performance.js` for that page.

## Conclusions

1. **No second buggy copy exists in the source tree.** `src/popup/components/PerformancePage.tsx`, `src/trader.js`, `dist/performance.js`, and `dist/trader.js` are all fixed and direction-correct.
2. **The running extension is stale.** The browser runs the 1.3.20 xpi (built Dec 4, pre-fix). The fix was never packaged, published, or installed. Rebuilding `dist/` cannot fix an installed .xpi.
3. The user is viewing `performance.html` (PerformancePage), whose installed copy inverts the SHORT bar: TP at 0%, SL at 100%, so rising price reads as "progress toward TP, green".

## Recommendations (implement nothing)

1. **Bump version and repackage**: bump `"version"` in `src/manifest.json` (e.g., 1.3.21), rebuild (`npm run build` per package.json), zip the new `dist/` into `update-server/releases/crypto-signal-pro-1.3.21.xpi`, and add the 1.3.21 entry (with sha256) to `update-server/updates.json` so the served manifest lists it.
2. **Reinstall in the browser**: remove the current `crypto-signal-pro@extension` xpi from both Firefox profiles and install the new xpi (or load `dist/` as a temporary add-on for a quick check). Confirm the fix by opening performance.html and watching a SHORT signal's cursor move left (toward the red SL side) as price rises.
3. Optionally add `update_url` to the gecko block in `src/manifest.json` pointing at `http://localhost:8731/updates.json` so future installs auto-update, and keep `updates.json` in sync with every release.
4. Optionally remove or wire up the orphaned `src/trader.js` / `dist/trader.js` (no page loads it), so the trader page either gains the (already fixed) bar or the dead file is deleted, to avoid future confusion about which bar is live.
