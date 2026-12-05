/**
 * content/index.ts — TradingView Auto-Draw via Pine Script Injection
 *
 * APPROACH:
 *   1. Switch TV to correct symbol + timeframe
 *   2. Generate a Pine Script study with Entry/SL/TP hardcoded as constants
 *   3. Open TV's Pine Script Editor (bottom panel)
 *   4. Paste the script into the editor
 *   5. Click "Add to chart" — TV renders lines + zone permanently
 *   6. Close the editor panel
 *
 * No canvas clicks, no price axis reading, no overlays.
 * Just click the button → lines appear on chart.
 */

import browser from 'webextension-polyfill';
import type { TVDrawResponse, Signal } from '../shared/types';
import { TF_TO_TV } from '../shared/types';

const sleep = (ms: number) => new Promise<void>(r => setTimeout(r, ms));

// ─── Wait for element helper ──────────────────────────────────────────────────
function waitFor(selector: string, timeout = 8000): Promise<HTMLElement | null> {
  return new Promise(resolve => {
    const el = document.querySelector<HTMLElement>(selector);
    if (el) { resolve(el); return; }
    const obs = new MutationObserver(() => {
      const found = document.querySelector<HTMLElement>(selector);
      if (found) { obs.disconnect(); resolve(found); }
    });
    obs.observe(document.body, { childList: true, subtree: true });
    setTimeout(() => { obs.disconnect(); resolve(null); }, timeout);
  });
}

// ─── React-safe input setter ──────────────────────────────────────────────────
function setInputValue(el: HTMLInputElement | HTMLTextAreaElement, value: string): void {
  const proto = el instanceof HTMLTextAreaElement
    ? HTMLTextAreaElement.prototype
    : HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
  if (setter) setter.call(el, value);
  el.dispatchEvent(new Event('input',  { bubbles: true }));
  el.dispatchEvent(new Event('change', { bubbles: true }));
}

// ─── Generate Pine Script ─────────────────────────────────────────────────────
function buildPineScript(signal: Signal): string {
  const { entry, stopLoss, takeProfit, type, pair, timeframe, riskReward } = signal;
  const isLong  = type === 'LONG';
  const pairLbl = pair.replace('USDT', '/USDT');
  const slPct   = (Math.abs(entry - stopLoss) / entry * 100).toFixed(2);
  const zoneTop = isLong ? takeProfit : stopLoss;
  const zoneBot = isLong ? stopLoss   : takeProfit;
  const title   = `${isLong ? 'LONG' : 'SHORT'} ${pairLbl} ${timeframe.toUpperCase()} $${entry} 1:${riskReward}R`;
  const hasTrail = !!(signal.trailActivate && signal.trailActivate > 0);
  const trailVal = hasTrail ? signal.trailActivate : 0;

  const zoneHex  = isLong ? '#4CAF50' : '#F44336';

  // Pine Script v5:
  // - Use 'var' so objects are created ONCE on the first bar and persist
  // - Use set_* functions each bar to update positions
  // - No 'if' in label/line declarations
  return `//@version=5
indicator("${title}", overlay=true, max_lines_count=10, max_labels_count=10, max_boxes_count=5)

// ─── Prices ───────────────────────────────────────────────────────────────────
var float entry_price = ${entry}
var float sl_price    = ${stopLoss}
var float tp_price    = ${takeProfit}
${hasTrail ? `var float trail_price = ${trailVal}` : ''}

// ─── Lines (created once, extended right) ─────────────────────────────────────
var line ln_entry = line.new(bar_index, entry_price, bar_index+1, entry_price, extend=extend.right, color=color.new(#2196F3,0), width=2, style=line.style_dotted)
var line ln_sl    = line.new(bar_index, sl_price,    bar_index+1, sl_price,    extend=extend.right, color=color.new(#F44336,0), width=2, style=line.style_dashed)
var line ln_tp    = line.new(bar_index, tp_price,    bar_index+1, tp_price,    extend=extend.right, color=color.new(#4CAF50,0), width=2, style=line.style_dashed)
${hasTrail ? `var line ln_trail = line.new(bar_index, trail_price, bar_index+1, trail_price, extend=extend.right, color=color.new(#FF9800,0), width=1, style=line.style_dashed)` : ''}

// ─── Zone box ─────────────────────────────────────────────────────────────────
var box bx_zone = box.new(bar_index-5, ${zoneTop}, bar_index+300, ${zoneBot}, bgcolor=color.new(${zoneHex},90), border_color=color.new(${zoneHex},60), border_width=1)

// ─── Labels ───────────────────────────────────────────────────────────────────
var label lb_entry = label.new(bar_index+3, entry_price, "ENTRY  $${entry}",       style=label.style_label_left, color=color.new(#2196F3,10), textcolor=color.white, size=size.small)
var label lb_sl    = label.new(bar_index+3, sl_price,    "SL  $${stopLoss}  (${slPct}%)",  style=label.style_label_left, color=color.new(#F44336,10), textcolor=color.white, size=size.small)
var label lb_tp    = label.new(bar_index+3, tp_price,    "TP  $${takeProfit}  1:${riskReward}R", style=label.style_label_left, color=color.new(#4CAF50,10), textcolor=color.white, size=size.small)
${hasTrail ? `var label lb_trail = label.new(bar_index+3, trail_price, "TRAIL  $${trailVal}", style=label.style_label_left, color=color.new(#FF9800,10), textcolor=color.white, size=size.small)` : ''}

// ─── Keep labels + box right edge at current bar ───────────────────────────────
box.set_right(bx_zone, bar_index+300)
label.set_x(lb_entry, bar_index+3)
label.set_x(lb_sl,    bar_index+3)
label.set_x(lb_tp,    bar_index+3)
${hasTrail ? 'label.set_x(lb_trail, bar_index+3)' : ''}
`;
}

// ─── Switch symbol ────────────────────────────────────────────────────────────
async function switchSymbol(pair: string): Promise<void> {
  const tvSym = `BINANCE:${pair}`;

  const btnSelectors = [
    '[data-name="symbol-field-value"]',
    '#header-toolbar-symbol-search',
    '[id*="symbol-search"]',
    '[class*="symbolName"]',
  ];
  let clicked = false;
  for (const sel of btnSelectors) {
    const btn = document.querySelector<HTMLElement>(sel);
    if (btn) { btn.click(); clicked = true; break; }
  }
  if (!clicked) {
    window.location.href = `https://www.tradingview.com/chart/?symbol=${tvSym}`;
    return;
  }
  await sleep(600);

  const inputSelectors = [
    'input[data-role="search"]',
    'input[placeholder*="ymbol"]',
    'input[placeholder*="earch"]',
    '[class*="search"] input',
  ];
  let input: HTMLInputElement | null = null;
  for (const sel of inputSelectors) {
    input = document.querySelector<HTMLInputElement>(sel);
    if (input) break;
  }
  if (!input) {
    input = (await waitFor('input[data-role="search"], input[placeholder*="ymbol"]', 3000)) as HTMLInputElement | null;
  }
  if (!input) {
    window.location.href = `https://www.tradingview.com/chart/?symbol=${tvSym}`;
    return;
  }

  input.focus();
  setInputValue(input, tvSym);
  await sleep(800);
  input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', keyCode: 13, bubbles: true }));
  await sleep(2000);
}

// ─── Switch timeframe ─────────────────────────────────────────────────────────
async function switchTimeframe(tfCode: string): Promise<void> {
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
      const val  = btn.getAttribute('data-value') ?? '';
      const text = btn.textContent?.trim().toUpperCase() ?? '';
      const match =
        val === tfCode ||
        (tfCode === '60'  && (text === '1H' || val === '60')) ||
        (tfCode === '240' && (text === '4H' || val === '240')) ||
        (tfCode === '360' && (text === '6H' || val === '360')) ||
        (tfCode === '1D'  && (text === '1D' || text === 'D'))  ||
        (tfCode === '15'  && (text === '15' || val === '15'))  ||
        (tfCode === '5'   && (text === '5'  || val === '5'));
      if (match) { btn.click(); await sleep(600); return; }
    }
  }
}

// ─── Inject Pine Script into TV Pine Editor ───────────────────────────────────
async function injectPineScript(script: string): Promise<boolean> {

  // Step 1: Open Pine Editor panel
  // Try the bottom toolbar button first
  const editorBtnSelectors = [
    '[data-name="pine-editor"]',
    'button[aria-label*="Pine"]',
    'button[title*="Pine"]',
    '[class*="pine-editor"]',
    // The "Pine Script Editor" tab at the bottom
    '[data-id="pine-editor"]',
    'div[id*="pine"]',
  ];
  let editorOpened = false;
  for (const sel of editorBtnSelectors) {
    const btn = document.querySelector<HTMLElement>(sel);
    if (btn) { btn.click(); await sleep(800); editorOpened = true; break; }
  }

  // If toolbar button not found, try keyboard shortcut Alt+P
  if (!editorOpened) {
    document.body.dispatchEvent(new KeyboardEvent('keydown', {
      key: 'p', code: 'KeyP', altKey: true, bubbles: true, cancelable: true,
    }));
    await sleep(800);
  }

  // Step 2: Wait for Pine editor textarea / CodeMirror to appear
  const editorSelectors = [
    '.cm-content',                          // CodeMirror 6
    '.CodeMirror textarea',                 // CodeMirror 5
    '[class*="pineEditor"] textarea',
    '[data-name="pine-editor"] textarea',
    'textarea[autocomplete="off"][spellcheck="false"]',
  ];

  let editorEl: HTMLElement | null = null;
  for (const sel of editorSelectors) {
    editorEl = await waitFor(sel, 4000);
    if (editorEl) break;
  }

  if (!editorEl) {
    console.error('[CryptoSignal] Pine editor not found');
    return false;
  }

  // Step 3: Select all existing content and replace with our script
  editorEl.focus();
  await sleep(200);

  // Method 1: Try CodeMirror 6 direct content replacement via view dispatch
  // CodeMirror 6 exposes its editor view on the DOM element
  let pasted = false;
  try {
    const cmEl = editorEl.closest('.cm-editor') as any;
    if (cmEl?.cmView?.view) {
      const view = cmEl.cmView.view;
      const docLength = view.state.doc.length;
      view.dispatch({
        changes: { from: 0, to: docLength, insert: script },
      });
      await sleep(300);
      pasted = true;
      console.log('[CryptoSignal] Pasted via CodeMirror 6 dispatch API');
    }
  } catch { /* not CM6 */ }

  // Method 2: Direct textarea value (for CodeMirror 5 or plain textarea)
  if (!pasted && editorEl instanceof HTMLTextAreaElement) {
    setInputValue(editorEl, script);
    await sleep(300);
    pasted = true;
    console.log('[CryptoSignal] Pasted via textarea setInputValue');
  }

  // Method 3: Clipboard API + Ctrl+A, Ctrl+V
  if (!pasted) {
    try {
      await navigator.clipboard.writeText(script);
      await sleep(100);
      // Select all
      editorEl.dispatchEvent(new KeyboardEvent('keydown', {
        key: 'a', code: 'KeyA', ctrlKey: true, bubbles: true, cancelable: true,
      }));
      await sleep(150);
      // Paste
      editorEl.dispatchEvent(new KeyboardEvent('keydown', {
        key: 'v', code: 'KeyV', ctrlKey: true, bubbles: true, cancelable: true,
      }));
      await sleep(500);
      pasted = true;
      console.log('[CryptoSignal] Pasted via clipboard + keyboard shortcut');
    } catch { /* clipboard blocked */ }
  }

  // Method 4: execCommand fallback
  if (!pasted) {
    editorEl.focus();
    document.execCommand('selectAll', false);
    document.execCommand('insertText', false, script);
    await sleep(300);
    console.log('[CryptoSignal] Pasted via execCommand');
  }

  // Step 4: Click "Add to chart" button
  const addBtnSelectors = [
    'button[data-name="add-script-to-chart"]',
    'button[aria-label*="Add to chart"]',
    'button[title*="Add to chart"]',
    '[class*="addToChart"]',
    // Text-based fallback
    ...Array.from(document.querySelectorAll<HTMLElement>('button')).filter(b =>
      b.textContent?.toLowerCase().includes('add to chart')
    ),
  ];

  let added = false;
  for (const sel of addBtnSelectors) {
    const btn = typeof sel === 'string'
      ? document.querySelector<HTMLElement>(sel)
      : sel as HTMLElement;
    if (btn) {
      btn.click();
      await sleep(1000);
      added = true;
      break;
    }
  }

  // If button not found, try Ctrl+Enter (TV shortcut to add script)
  if (!added) {
    editorEl.dispatchEvent(new KeyboardEvent('keydown', {
      key: 'Enter', code: 'Enter', ctrlKey: true, bubbles: true, cancelable: true,
    }));
    await sleep(1000);
  }

  // Step 5: Close Pine editor panel (click the X or toggle button)
  const closeBtnSelectors = [
    '[data-name="pine-editor"] button[aria-label*="close"]',
    '[data-name="pine-editor"] button[aria-label*="Close"]',
    'button[data-name="close-pine-editor"]',
  ];
  for (const sel of closeBtnSelectors) {
    const btn = document.querySelector<HTMLElement>(sel);
    if (btn) { btn.click(); await sleep(300); break; }
  }

  return true;
}

// ─── Main: draw signal on TradingView via Pine Script ─────────────────────────
async function drawSignalOnTV(signal: Signal): Promise<TVDrawResponse> {
  try {
    // Log exactly which signal we received — helps debug wrong-signal issues
    console.log(`[CryptoSignal] drawSignalOnTV: ${signal.type} ${signal.pair} ${signal.timeframe} entry=${signal.entry} sl=${signal.stopLoss} tp=${signal.takeProfit}`);

    // Step 1: Switch to correct symbol if needed
    const pairBase = signal.pair.replace('USDT', '');
    const pageText = document.title + (document.body.textContent ?? '').slice(0, 300);
    if (!pageText.includes(pairBase) && !pageText.includes(signal.pair)) {
      await switchSymbol(signal.pair);
    }

    // Step 2: Switch timeframe
    const tfCode = TF_TO_TV[signal.timeframe as keyof typeof TF_TO_TV];
    if (tfCode) {
      await switchTimeframe(tfCode);
    }

    // Step 3: Generate and inject Pine Script
    const script = buildPineScript(signal);
    const ok = await injectPineScript(script);

    if (!ok) {
      // Fallback: copy Pine Script to clipboard so user can paste manually
      try {
        await navigator.clipboard.writeText(script);
        console.log('[CryptoSignal] Pine Script copied to clipboard — paste into TV Pine Editor');
      } catch { /* clipboard not available */ }
      return { success: false, error: 'Pine editor not found — script copied to clipboard' };
    }

    console.log(`[CryptoSignal] ✅ ${signal.type} ${signal.pair} drawn via Pine Script`);
    return { success: true };

  } catch (e) {
    const msg = e instanceof Error ? e.message : String(e);
    console.error('[CryptoSignal] drawSignalOnTV error:', msg);
    return { success: false, error: msg };
  }
}

// ─── Message listener ─────────────────────────────────────────────────────────
browser.runtime.onMessage.addListener(
  (msg: unknown, _sender, sendResponse: (r: unknown) => void) => {
    const m = msg as any;

    if (m.type === 'TV_PING') {
      sendResponse({ ready: true, url: window.location.href });
      return false;
    }

    // Both Zone and Chart buttons now use Pine Script injection
    if (m.type === 'TV_DRAW_POSITION' || m.type === 'TV_DRAW_LINES') {
      drawSignalOnTV(m.signal as Signal)
        .then(r => sendResponse(r))
        .catch(e => sendResponse({ success: false, error: String(e) }));
      return true;
    }
  }
);

// ─── Autostart: draw signal passed via csp_* URL params ─────────────────────
// The popup's TradingView button opens a chart URL with csp_pair/csp_type/
// csp_tf/csp_entry/csp_sl/csp_tp/csp_rr/csp_trail. TradingView ignores unknown
// query params, so we read them here, draw the levels, then strip them from
// the URL so a manual reload doesn't redraw.
function readSignalFromUrl(): Partial<Signal> | null {
  const p = new URLSearchParams(window.location.search);
  const entry = parseFloat(p.get('csp_entry') ?? '');
  const sl    = parseFloat(p.get('csp_sl') ?? '');
  const tp    = parseFloat(p.get('csp_tp') ?? '');
  const pair  = p.get('csp_pair');
  if (!pair || !isFinite(entry) || entry <= 0 || !isFinite(sl) || !isFinite(tp)) return null;

  const sig: Partial<Signal> = {
    pair:         pair as Signal['pair'],
    type:         (p.get('csp_type') === 'LONG' ? 'LONG' : 'SHORT') as Signal['type'],
    timeframe:    (p.get('csp_tf') || '1h') as Signal['timeframe'],
    entry,
    stopLoss:     sl,
    takeProfit:   tp,
    riskReward:   parseFloat(p.get('csp_rr') ?? '') || 2,
    reasons:      [],
    id:           'url',
    tier:         'SILVER',
    confidence:   0,
  };
  const trail = parseFloat(p.get('csp_trail') ?? '');
  if (isFinite(trail) && trail > 0) sig.trailActivate = trail;
  return sig;
}

async function autostartFromUrl(): Promise<void> {
  const sig = readSignalFromUrl();
  if (!sig) return;

  // Strip csp_* params so a refresh doesn't re-trigger the draw
  const url = new URL(window.location.href);
  let stripped = false;
  for (const key of Array.from(url.searchParams.keys())) {
    if (key.startsWith('csp_')) { url.searchParams.delete(key); stripped = true; }
  }
  if (stripped) window.history.replaceState(null, '', url.toString());

  // Wait for the TV chart UI to mount before injecting
  await waitFor('[data-name="chart-container"], .chart-container, #chart-area', 20000);
  await sleep(3000); // give the chart data time to load

  const r = await drawSignalOnTV(sig as Signal);
  console.log('[CryptoSignal] URL autostart draw:', r);
}

autostartFromUrl().catch(e =>
  console.error('[CryptoSignal] autostartFromUrl error:', e)
);

// Announce content script is ready
browser.runtime.sendMessage({ type: 'TV_CONTENT_READY', url: window.location.href }).catch(() => {});
