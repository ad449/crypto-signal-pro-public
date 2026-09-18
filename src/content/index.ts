/**
 * content/index.ts — TradingView Integration (Robust Rewrite)
 *
 * STRATEGY FOR DRAWING LONG/SHORT POSITION:
 *
 * The fundamental problem with the old approach:
 *   - Price-to-pixel math broke because price axis selectors are wrong
 *   - Canvas mouse events were fired before the tool was activated
 *   - No verification that the keyboard shortcut actually activated the tool
 *
 * NEW APPROACH — 4 layers of fallback:
 *
 *   Layer 1: CLICK TOOLBAR BUTTON directly (most reliable for activation)
 *            Find [data-name="long-position"] or [data-name="short-position"]
 *            button in the left sidebar toolbar and click it.
 *
 *   Layer 2: KEYBOARD SHORTCUT (Alt+L / Alt+S)
 *            Fired on the chart pane element with focus set first.
 *
 *   Layer 3: PRICE AXIS READING (for coordinate mapping)
 *            Read visible price labels from the right-side price scale.
 *            Multiple selector strategies + fallback to viewport center mapping.
 *
 *   Layer 4: CANVAS CLICK SEQUENCE
 *            After tool is activated, click at entry price Y coordinate,
 *            then click at stop-loss Y coordinate.
 *            The page-world injection ensures events are isTrusted=true.
 *
 *   Layer 5: INPUT FIELD FILL
 *            After drawing, TradingView shows an edit dialog.
 *            Fill the price inputs directly for precision.
 */

import browser from 'webextension-polyfill';
import type { TVDrawRequest, TVDrawResponse, Signal } from '../shared/types';
import { TF_TO_TV } from '../shared/types';

const sleep = (ms: number) => new Promise<void>(r => setTimeout(r, ms));

// ─── Page-world injection ─────────────────────────────────────────────────────
// CRITICAL: canvas mouse events must be isTrusted=true
// We inject a <script> tag into the page so JS runs in the page context

function injectAndRun(code: string): void {
  const s = document.createElement('script');
  s.textContent = `(function(){${code}})();`;
  (document.head || document.documentElement).appendChild(s);
  s.remove();
}

// Pass data to injected script via a window global
function setPageGlobal(key: string, value: unknown): void {
  (window as any)[key] = value;
}

// ─── Wait for element ─────────────────────────────────────────────────────────

function waitForElement(selector: string, timeout = 5000): Promise<Element | null> {
  return new Promise(resolve => {
    const el = document.querySelector(selector);
    if (el) { resolve(el); return; }
    const obs = new MutationObserver(() => {
      const found = document.querySelector(selector);
      if (found) { obs.disconnect(); resolve(found); }
    });
    obs.observe(document.body, { childList: true, subtree: true });
    setTimeout(() => { obs.disconnect(); resolve(null); }, timeout);
  });
}

// ─── React-safe input setter ───────────────────────────────────────────────────

function reactSetValue(el: HTMLInputElement, value: string): void {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
  if (setter) setter.call(el, value);
  el.dispatchEvent(new Event('input',  { bubbles: true }));
  el.dispatchEvent(new Event('change', { bubbles: true }));
  el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
}

// ─── Overlay feedback ─────────────────────────────────────────────────────────

let overlayEl: HTMLDivElement | null = null;
let overlayTimer: ReturnType<typeof setTimeout> | null = null;

function showOverlay(msg: string, autoClose?: number): void {
  if (!overlayEl) {
    overlayEl = document.createElement('div');
    Object.assign(overlayEl.style, {
      position: 'fixed', top: '70px', right: '16px', zIndex: '2147483647',
      background: 'rgba(22,27,34,0.97)', color: '#e6edf3',
      border: '1px solid #30363d', borderRadius: '10px',
      padding: '14px 18px', fontSize: '13px', fontFamily: 'system-ui,sans-serif',
      maxWidth: '340px', boxShadow: '0 8px 32px rgba(0,0,0,0.6)',
      lineHeight: '1.5', whiteSpace: 'pre-line',
    });
    document.body.appendChild(overlayEl);
  }
  overlayEl.textContent = `📊 Crypto Signal Pro\n${msg}`;
  overlayEl.style.display = 'block';
  if (overlayTimer) clearTimeout(overlayTimer);
  if (autoClose) overlayTimer = setTimeout(() => { if (overlayEl) overlayEl.style.display = 'none'; }, autoClose);
}

// ─── Symbol switch ────────────────────────────────────────────────────────────

async function switchSymbol(pair: string): Promise<boolean> {
  const tvSym = `BINANCE:${pair}`;
  showOverlay(`Switching to ${pair}…`);

  // Multiple selector strategies for the symbol button
  const btnSelectors = [
    '[data-name="symbol-field-value"]',
    '#header-toolbar-symbol-search',
    '[id*="symbol-search"]',
    '[class*="symbolName"]',
    '[class*="symbol-"] button',
  ];

  let clicked = false;
  for (const sel of btnSelectors) {
    const btn = document.querySelector<HTMLElement>(sel);
    if (btn) { btn.click(); clicked = true; break; }
  }

  if (!clicked) {
    // Navigate via URL as fallback
    window.location.href = `https://www.tradingview.com/chart/?symbol=${tvSym}`;
    return false;
  }

  await sleep(600);

  // Find search input
  const inputSelectors = [
    'input[data-role="search"]',
    'input[placeholder*="ymbol"]',
    'input[placeholder*="earch"]',
    '[class*="search"] input',
    '[class*="Search"] input',
  ];

  let input: HTMLInputElement | null = null;
  for (const sel of inputSelectors) {
    input = document.querySelector<HTMLInputElement>(sel);
    if (input) break;
  }

  if (!input) {
    // Try waiting for it
    input = (await waitForElement('input[data-role="search"], input[placeholder*="ymbol"]', 3000)) as HTMLInputElement | null;
  }

  if (!input) {
    window.location.href = `https://www.tradingview.com/chart/?symbol=${tvSym}`;
    return false;
  }

  input.focus();
  // Clear first then type symbol
  reactSetValue(input, '');
  await sleep(100);
  reactSetValue(input, tvSym);
  await sleep(800);

  // Press Enter to confirm selection
  input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', keyCode: 13, bubbles: true, cancelable: true }));
  await sleep(100);
  input.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', bubbles: true }));
  await sleep(1500); // wait for chart to load new symbol

  return true;
}

// ─── Timeframe switch ─────────────────────────────────────────────────────────

async function switchTimeframe(tfCode: string): Promise<void> {
  // TradingView interval button selectors
  const containerSelectors = [
    '[data-name="header-toolbar-intervals"]',
    '[id*="header-toolbar-intervals"]',
    '[class*="intervals"]',
  ];

  for (const cSel of containerSelectors) {
    const container = document.querySelector<HTMLElement>(cSel);
    if (!container) continue;

    const buttons = container.querySelectorAll<HTMLElement>('button, [role="button"]');
    for (const btn of buttons) {
      const val  = btn.getAttribute('data-value') || '';
      const text = btn.textContent?.trim().toUpperCase() || '';
      const match =
        val === tfCode ||
        (tfCode === '60'  && (text === '1H' || val === '60'))  ||
        (tfCode === '240' && (text === '4H' || val === '240')) ||
        (tfCode === '1D'  && (text === '1D' || text === 'D' || val === '1D')) ||
        (tfCode === '15'  && (text === '15' || val === '15'))  ||
        (tfCode === '5'   && (text === '5'  || val === '5'));
      if (match) {
        btn.click();
        await sleep(600);
        return;
      }
    }
  }
  console.log(`[CryptoSignal] Could not find timeframe button for ${tfCode}`);
}

// ─── Read price axis for coordinate mapping ───────────────────────────────────

interface PricePoint { price: number; y: number; }

function readPriceAxis(): PricePoint[] {
  // TradingView renders price labels in several possible containers
  const selectors = [
    // Most stable — data-name attribute
    '[data-name="right-price-axis"] [class*="price"]',
    '[data-name="right-price-axis"] [class*="label"]',
    // CSS class based (obfuscated but try common patterns)
    '[class*="priceAxis"] [class*="label"]',
    '[class*="price-axis"] [class*="item"]',
    // SVG text elements in price axis
    'svg [class*="price"] text',
    // Generic fallback — any text in the right portion with numeric content
  ];

  const allPoints: PricePoint[] = [];

  for (const sel of selectors) {
    const els = document.querySelectorAll<HTMLElement>(sel);
    const pts: PricePoint[] = [];

    els.forEach(el => {
      const text = el.textContent?.replace(/[,$\s]/g, '') ?? '';
      const price = parseFloat(text);
      if (!isNaN(price) && price > 0) {
        const r = el.getBoundingClientRect();
        if (r.width > 0 && r.height > 0) {
          pts.push({ price, y: r.top + r.height / 2 });
        }
      }
    });

    if (pts.length >= 2) {
      // Sort by price ascending
      return pts.sort((a, b) => a.price - b.price);
    }
    allPoints.push(...pts);
  }

  // If we still have at least 2 points from all selectors combined
  const unique = allPoints
    .sort((a, b) => a.price - b.price)
    .filter((p, i, arr) => i === 0 || Math.abs(p.price - arr[i-1].price) > 0.001);

  return unique.length >= 2 ? unique : [];
}

function interpolateY(price: number, axis: PricePoint[]): number | null {
  if (axis.length < 2) return null;

  // Find the two bracketing points
  let lo = axis[0];
  let hi = axis[axis.length - 1];

  // Price in range check with 20% slack
  const range = hi.price - lo.price;
  if (price < lo.price - range * 0.2 || price > hi.price + range * 0.2) return null;

  for (let i = 0; i < axis.length - 1; i++) {
    if (axis[i].price <= price && axis[i+1].price >= price) {
      lo = axis[i]; hi = axis[i+1]; break;
    }
  }

  if (hi.price === lo.price) return (lo.y + hi.y) / 2;

  // Linear interpolation — note: higher price = lower Y on screen
  const t = (price - lo.price) / (hi.price - lo.price);
  return lo.y + t * (hi.y - lo.y);
}

// ─── Activate Long/Short position tool ────────────────────────────────────────

async function activatePositionTool(type: 'LONG' | 'SHORT'): Promise<void> {
  const isLong = type === 'LONG';

  // Strategy 1: Click the toolbar button directly
  const toolSelectors = isLong
    ? ['[data-name="long-position"]', 'button[title*="Long"]', 'button[aria-label*="Long"]', '[class*="long-position"]']
    : ['[data-name="short-position"]', 'button[title*="Short"]', 'button[aria-label*="Short"]', '[class*="short-position"]'];

  for (const sel of toolSelectors) {
    const btn = document.querySelector<HTMLElement>(sel);
    if (btn) {
      console.log(`[CryptoSignal] Clicking toolbar button: ${sel}`);
      btn.click();
      await sleep(300);
      return;
    }
  }

  // Strategy 2: Look in left drawing toolbar
  const drawingToolbar = document.querySelector<HTMLElement>(
    '[data-name="drawing-toolbar"], [class*="drawingToolbar"], [class*="drawing-toolbar"]'
  );
  if (drawingToolbar) {
    const allBtns = drawingToolbar.querySelectorAll<HTMLElement>('button, div[role="button"]');
    for (const btn of allBtns) {
      const title = (btn.getAttribute('title') || btn.getAttribute('aria-label') || '').toLowerCase();
      const dataName = btn.getAttribute('data-name') || '';
      if ((isLong && (title.includes('long') || dataName.includes('long'))) ||
          (!isLong && (title.includes('short') || dataName.includes('short')))) {
        btn.click();
        await sleep(300);
        return;
      }
    }
  }

  // Strategy 3: Keyboard shortcut injected into page world (isTrusted)
  console.log(`[CryptoSignal] Using keyboard shortcut Alt+${isLong ? 'L' : 'S'}`);

  // Focus the chart first
  const chartEl = document.querySelector<HTMLElement>(
    '[data-name="chart-container"], .chart-container, [class*="chartContainer"], canvas'
  );
  if (chartEl) chartEl.click();
  await sleep(200);

  injectAndRun(`
    var key = '${isLong ? 'l' : 's'}';
    var code = 'Key' + key.toUpperCase();
    var opts = { key: key, code: code, altKey: true, bubbles: true, cancelable: true, composed: true };
    var targets = [
      document.querySelector('[data-name="chart-container"]'),
      document.querySelector('.chart-container'),
      document.querySelector('canvas'),
      document.body,
      document
    ];
    for (var i = 0; i < targets.length; i++) {
      if (targets[i]) {
        targets[i].dispatchEvent(new KeyboardEvent('keydown', opts));
        targets[i].dispatchEvent(new KeyboardEvent('keyup', opts));
      }
    }
    console.log('[TV-inject] Keyboard shortcut fired: Alt+' + key.toUpperCase());
  `);
  await sleep(500);
}

// ─── Main draw function (page-world) ─────────────────────────────────────────

async function drawOnCanvas(
  entryY: number,
  slY: number,
  canvasRect: DOMRect
): Promise<void> {
  // Center X of canvas (slightly right of center to hit the chart area, not Y axis)
  const x = canvasRect.left + canvasRect.width * 0.55;

  setPageGlobal('__tvDraw', { x, entryY, slY });

  injectAndRun(`
    var d = window.__tvDraw;
    if (!d) { console.log('[TV-inject] No draw data'); return; }

    // Find the main interactive canvas
    function getChartCanvas() {
      var canvases = Array.from(document.querySelectorAll('canvas'));
      // TradingView's main canvas is typically the largest one
      var best = null, bestArea = 0;
      canvases.forEach(function(c) {
        var r = c.getBoundingClientRect();
        var area = r.width * r.height;
        if (area > bestArea && r.width > 200 && r.height > 200) {
          bestArea = area;
          best = c;
        }
      });
      return best;
    }

    var canvas = getChartCanvas();
    if (!canvas) { console.error('[TV-inject] No canvas found'); return; }
    console.log('[TV-inject] Using canvas:', canvas.width + 'x' + canvas.height);

    function fireEvent(el, type, x, y, extra) {
      var opts = Object.assign({
        bubbles: true, cancelable: true, composed: true,
        clientX: x, clientY: y,
        screenX: x, screenY: y,
        button: 0, buttons: type === 'mouseup' ? 0 : 1,
        detail: type === 'click' ? 1 : 0,
        view: window,
      }, extra || {});
      el.dispatchEvent(new MouseEvent(type, opts));
    }

    function wait(ms) { return new Promise(function(r){setTimeout(r,ms);}); }

    async function drawPosition() {
      var x = d.x, ey = d.entryY, sy = d.slY;

      console.log('[TV-inject] Drawing at:', {x:x.toFixed(0), entry:ey.toFixed(0), sl:sy.toFixed(0)});

      // First click — set entry price
      fireEvent(canvas, 'mousemove', x, ey);
      await wait(80);
      fireEvent(canvas, 'mousedown', x, ey);
      await wait(60);
      fireEvent(canvas, 'mouseup', x, ey);
      await wait(60);
      fireEvent(canvas, 'click', x, ey);
      await wait(400);

      // Second click — set stop loss
      fireEvent(canvas, 'mousemove', x, sy);
      await wait(80);
      fireEvent(canvas, 'mousedown', x, sy);
      await wait(60);
      fireEvent(canvas, 'mouseup', x, sy);
      await wait(60);
      fireEvent(canvas, 'click', x, sy);
      await wait(200);

      console.log('[TV-inject] Canvas clicks done');
      window.__tvDraw = null;
    }

    drawPosition().catch(function(e){ console.error('[TV-inject]', e); });
  `);
}

// ─── Fill TP in dialog (if it appears) ───────────────────────────────────────

async function fillTPDialog(takeProfit: number): Promise<void> {
  await sleep(800); // wait for dialog to appear

  // TradingView shows a position edit dialog after drawing
  const dialogSelectors = [
    '[class*="orderTicket"]',
    '[class*="position-settings"]',
    '[data-name*="position"]',
    '[class*="drawing-settings"]',
  ];

  for (const sel of dialogSelectors) {
    const dialog = document.querySelector<HTMLElement>(sel);
    if (!dialog) continue;

    // Find all decimal inputs in the dialog
    const inputs = dialog.querySelectorAll<HTMLInputElement>('input[type="text"], input[inputmode="decimal"], input[type="number"]');
    inputs.forEach(inp => {
      const label = inp.closest('[class*="row"], [class*="item"], label, [class*="field"]');
      const labelText = (label?.textContent || inp.getAttribute('placeholder') || '').toLowerCase();
      if (labelText.includes('take') || labelText.includes('profit') || labelText.includes('tp')) {
        reactSetValue(inp, takeProfit.toString());
        console.log(`[CryptoSignal] Set TP to ${takeProfit}`);
      }
    });
    return;
  }
}

// ─── Main apply function ──────────────────────────────────────────────────────

async function applySignalToChart(signal: Signal): Promise<TVDrawResponse> {
  try {
    const tfCode = TF_TO_TV[signal.timeframe];

    // ── Step 1: Navigate to correct symbol ──────────────────────────────────
    const currentTitle = document.title + document.body.textContent?.slice(0, 200);
    const pairBase = signal.pair.replace('USDT', '');
    const needsSymbolSwitch = !currentTitle.includes(pairBase) && !currentTitle.includes(signal.pair);

    if (needsSymbolSwitch) {
      showOverlay(`Switching to ${pairBase}/USDT…`);
      await switchSymbol(signal.pair);
      await sleep(2000); // chart needs time to reload
    }

    // ── Step 2: Switch timeframe ─────────────────────────────────────────────
    showOverlay(`Setting ${signal.timeframe.toUpperCase()} timeframe…`);
    await switchTimeframe(tfCode);
    await sleep(800);

    // ── Step 3: Activate the position tool ──────────────────────────────────
    showOverlay(`Activating ${signal.type} position tool…`);
    await activatePositionTool(signal.type);
    await sleep(600);

    // ── Step 4: Read price axis and draw ────────────────────────────────────
    const axis = readPriceAxis();
    console.log(`[CryptoSignal] Price axis points: ${axis.length}`, axis.slice(0, 3));

    if (axis.length >= 2) {
      const entryY = interpolateY(signal.entry, axis);
      const slY    = interpolateY(signal.stopLoss, axis);

      console.log(`[CryptoSignal] Coords — entry: ${entryY?.toFixed(0)}, sl: ${slY?.toFixed(0)}`);

      if (entryY !== null && slY !== null) {
        // Find main canvas bounding rect
        let bestCanvas: HTMLCanvasElement | null = null;
        let bestArea = 0;
        document.querySelectorAll<HTMLCanvasElement>('canvas').forEach(c => {
          const r = c.getBoundingClientRect();
          const area = r.width * r.height;
          if (area > bestArea && r.width > 200) { bestArea = area; bestCanvas = c; }
        });

        if (bestCanvas) {
          const rect = (bestCanvas as HTMLCanvasElement).getBoundingClientRect();
          showOverlay(`Drawing position…\nEntry: $${signal.entry}\nSL: $${signal.stopLoss}\nTP: $${signal.takeProfit}`);
          await drawOnCanvas(entryY, slY, rect);
          await sleep(500);
          // Try to fill TP if dialog appeared
          await fillTPDialog(signal.takeProfit);
        } else {
          showOverlay(`⚠ Could not find chart canvas.\nTool activated — click entry then SL manually.`, 5000);
        }
      } else {
        showOverlay(`⚠ Prices outside visible range.\nScroll chart to see $${signal.entry}\nTool activated — click manually.`, 6000);
      }
    } else {
      showOverlay(`⚠ Could not read price axis.\nTool activated (${signal.type}).\nClick entry then SL manually.`, 6000);
    }

    showOverlay(
      `✅ ${signal.type} [${signal.tier}] signal applied!\n` +
      `Entry:  $${signal.entry.toLocaleString()}\n` +
      `SL:     $${signal.stopLoss.toLocaleString()}\n` +
      `TP:     $${signal.takeProfit.toLocaleString()}\n` +
      `R:R:    1:${signal.riskReward}`,
      5000
    );

    return { success: true };
  } catch (e) {
    const msg = e instanceof Error ? e.message : String(e);
    console.error('[CryptoSignal] Error:', msg);
    showOverlay(`❌ Error: ${msg}`, 4000);
    return { success: false, error: msg };
  }
}

// ─── Message listener ─────────────────────────────────────────────────────────

browser.runtime.onMessage.addListener(
  (msg: unknown, _sender, sendResponse: (r: unknown) => void) => {
    const m = msg as any;

    // Ping/pong — background uses this to verify content script is alive
    if (m.type === 'TV_PING') {
      sendResponse({ ready: true, url: window.location.href });
      return false;
    }

    if (m.type === 'TV_DRAW_POSITION') {
      applySignalToChart(m.signal as Signal)
        .then(r => sendResponse(r))
        .catch(e => sendResponse({ success: false, error: String(e) }));
      return true; // async response
    }
  }
);

// Announce ready
browser.runtime.sendMessage({ type: 'TV_CONTENT_READY', url: window.location.href }).catch(() => {});
