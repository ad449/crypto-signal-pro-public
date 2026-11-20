/**
 * background/index.ts — Python Engine Mode
 *
 * STRATEGY SOURCE: Python engine ONLY (localhost:8732)
 *   Signals come exclusively from the RSI Confluence + EMA200 + Trailing Stop
 *   strategy running in the Python engine.
 *
 * The old built-in EMA worker, Binance WebSocket and historical fetches
 * are DISABLED — the Python engine handles all of that server-side.
 *
 * Startup order:
 *   0ms  — load settings + signals from storage
 *   1s   — start polling Python engine (health + signals every 5s)
 */

import browser from 'webextension-polyfill';
import type {
  OHLCV, Signal, UserSettings, CryptoPair, Timeframe,
  WorkerRequest, WorkerResponse, BackgroundRequest,
  GetSignalsResponse, GetCandlesResponse, GetSignalDetailResponse,
  IndicatorResult, SignalOutcome, PerformanceStats,
} from '../shared/types';
import { DEFAULT_SETTINGS, DEFAULT_BINANCE_CONFIG, makeCandleKey } from '../shared/types';
import {
  executeTradeFromSignal,
  testConnection,
  getFuturesBalance,
  getOpenPositions,
} from './binanceApi';

// ─── Constants ────────────────────────────────────────────────────────────────

const MAX_CANDLES   = 300;   // reduced from 500 — less memory
const MAX_SIGNALS   = 30;
const FETCH_TIMEOUT = 8_000;
const DEBOUNCE_MS   = 200;   // analyse quickly on each new candle

const TF_MAP: Record<Timeframe, string> = {
  '1m':'1m','5m':'5m','15m':'15m','30m':'30m','1h':'1h','4h':'4h','6h':'6h','1d':'1d',
};

// ─── State ────────────────────────────────────────────────────────────────────

const candleStore   = new Map<string, OHLCV[]>();
const indStore      = new Map<string, IndicatorResult>();
const debounceMap   = new Map<string, ReturnType<typeof setTimeout>>();
const notifMap      = new Map<string, Signal>();
let recentSignals: Signal[] = [];
let settings: UserSettings  = { ...DEFAULT_SETTINGS };
let ws: WebSocket | null    = null;
let wsRetryTimer: ReturnType<typeof setTimeout> | null = null;
let jobCount = 0;

// ─── Single Worker (lazy, created after 500ms) ────────────────────────────────

let worker: Worker | null   = null;
const jobMap = new Map<string, { resolve:(r:WorkerResponse)=>void; reject:(e:Error)=>void; timer:ReturnType<typeof setTimeout> }>();

function getWorker(): Worker {
  if (worker) return worker;
  const url = browser.runtime.getURL('workers/signalWorker.js');
  worker = new Worker(url);
  worker.onmessage = ({ data }: MessageEvent<WorkerResponse>) => {
    const job = jobMap.get(data.id);
    if (!job) return;
    clearTimeout(job.timer);
    jobMap.delete(data.id);
    job.resolve(data);
  };
  worker.onerror = (e) => {
    console.error('[BG] Worker error:', e.message);
    // Don't terminate — worker may recover
  };
  console.log('[BG] Worker created');
  return worker;
}

function runWorker(req: WorkerRequest): Promise<WorkerResponse> {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      jobMap.delete(req.id);
      reject(new Error('Worker timeout: ' + req.id));
    }, 20_000);
    jobMap.set(req.id, { resolve, reject, timer });
    getWorker().postMessage(req);
  });
}

// ─── Candle Store ─────────────────────────────────────────────────────────────

function getCandles(pair: CryptoPair, tf: Timeframe): OHLCV[] {
  return candleStore.get(makeCandleKey(pair, tf)) ?? [];
}

function upsertCandle(pair: CryptoPair, tf: Timeframe, c: OHLCV): boolean {
  const key = makeCandleKey(pair, tf);
  const arr = candleStore.get(key) ?? [];
  if (arr.length && arr[arr.length - 1].time === c.time) {
    arr[arr.length - 1] = c;
    return false; // live candle updated
  }
  arr.push(c);
  if (arr.length > MAX_CANDLES) arr.shift();
  candleStore.set(key, arr);
  return true; // new candle
}

// ─── Historical Data (staggered, one at a time) ───────────────────────────────

async function fetchCandles(pair: CryptoPair, tf: Timeframe): Promise<void> {
  try {
    const url = `https://api.binance.com/api/v3/klines?symbol=${pair}&interval=${TF_MAP[tf]}&limit=350`;
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), FETCH_TIMEOUT);
    const resp = await fetch(url, { signal: ctrl.signal });
    clearTimeout(timer);
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const raw: unknown[][] = await resp.json();
    const candles: OHLCV[] = raw.map(r => ({
      time:   Math.floor((r[0] as number) / 1000),
      open:   parseFloat(r[1] as string),
      high:   parseFloat(r[2] as string),
      low:    parseFloat(r[3] as string),
      close:  parseFloat(r[4] as string),
      volume: parseFloat(r[5] as string),
    }));
    candleStore.set(makeCandleKey(pair, tf), candles);
    console.log(`[BG] ${pair} ${tf}: ${candles.length} candles loaded`);
  } catch (e) {
    console.warn(`[BG] fetch failed ${pair} ${tf}:`, (e as Error).message);
  }
}

function scheduleHistoricalFetches(): void {
  // DISABLED — Python engine fetches and maintains all candle data.
  console.log('[BG] Historical fetches skipped — Python engine handles data');
}

// ─── WebSocket ────────────────────────────────────────────────────────────────

function connectWS(): void {
  // DISABLED — Python engine handles the Binance WebSocket server-side.
  // No direct browser WebSocket connection needed.
  console.log('[BG] WS skipped — Python engine handles live data');
}

function handleWsMsg(raw: string): void {
  let msg: { data: { k: { t:number; s:string; i:string; o:string; h:string; l:string; c:string; v:string; x:boolean } } };
  try { msg = JSON.parse(raw); } catch { return; }
  const { k } = msg.data;
  const pair = k.s as CryptoPair;
  const tf   = (Object.entries(TF_MAP).find(([,v]) => v === k.i) ?? [])[0] as Timeframe | undefined;
  if (!tf) return;

  const candle: OHLCV = {
    time:   Math.floor(k.t / 1000),
    open:   parseFloat(k.o),
    high:   parseFloat(k.h),
    low:    parseFloat(k.l),
    close:  parseFloat(k.c),
    volume: parseFloat(k.v),
  };

  upsertCandle(pair, tf, candle);
  // Analyse on every tick for live responsiveness
  scheduleAnalysis(pair, tf);
}

function scheduleAnalysis(pair: CryptoPair, tf: Timeframe): void {
  const key = makeCandleKey(pair, tf);
  const t = debounceMap.get(key);
  if (t) clearTimeout(t);
  debounceMap.set(key, setTimeout(() => {
    debounceMap.delete(key);
    const candles = getCandles(pair, tf);
    if (candles.length < 201) return;
    // Fire and forget — never await in message handlers
    runAnalysis(pair, tf, [...candles]);
  }, DEBOUNCE_MS));
}

function runAnalysis(pair: CryptoPair, tf: Timeframe, candles: OHLCV[]): void {
  // DISABLED — Python engine is the sole signal source.
  // Old EMA cascade worker is no longer used.
  // Signals come exclusively from localhost:8732 (RSI Confluence strategy).
  void pair; void tf; void candles;
}

// ─── Signal Emission ──────────────────────────────────────────────────────────

const CANDLE_SECS: Record<Timeframe, number> = {
  '1m':60,'5m':300,'15m':900,'30m':1800,'1h':3600,'4h':14400,'6h':21600,'1d':86400,
};

// ── Sound alerts ─────────────────────────────────────────────────────────────
// MV2 background pages CAN use Web Audio API directly.
// Also store in pendingSound so popup can play speech synthesis when open.
function requestSound(type: 'long' | 'short' | 'urgent'): void {
  // Store for popup speech synthesis (plays when popup is open)
  browser.storage.local.set({ pendingSound: { type, ts: Date.now() } }).catch(() => {});

  // Also play audio tones directly in background (works even when popup is closed)
  try {
    const ctx = new (window.AudioContext || (window as any).webkitAudioContext)();
    const playTone = (freq: number, start: number, dur: number, vol = 0.4) => {
      const osc  = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.connect(gain); gain.connect(ctx.destination);
      osc.frequency.value = freq; osc.type = 'sine';
      gain.gain.setValueAtTime(0, start);
      gain.gain.linearRampToValueAtTime(vol, start + 0.02);
      gain.gain.linearRampToValueAtTime(0,   start + dur);
      osc.start(start); osc.stop(start + dur + 0.05);
    };
    const t = ctx.currentTime;
    if (type === 'urgent') {
      playTone(880, t+0.00, 0.15, 0.6); playTone(660, t+0.18, 0.15, 0.6);
      playTone(880, t+0.36, 0.15, 0.6); playTone(660, t+0.54, 0.15, 0.6);
      playTone(880, t+0.72, 0.25, 0.6);
    } else if (type === 'long') {
      playTone(523, t+0.00, 0.15); playTone(659, t+0.18, 0.15); playTone(784, t+0.36, 0.25);
    } else {
      playTone(784, t+0.00, 0.15); playTone(659, t+0.18, 0.15); playTone(523, t+0.36, 0.25);
    }
    setTimeout(() => ctx.close(), 2000);
  } catch { /* audio not available in this context */ }
}

function emitSignal(sig: Signal): void {
  const dup = recentSignals.some(s =>
    s.pair === sig.pair && s.timeframe === sig.timeframe &&
    s.type === sig.type &&
    Math.abs(s.candleTime - sig.candleTime) < 5 * CANDLE_SECS[sig.timeframe]
  );
  if (dup) return;

  recentSignals = [sig, ...recentSignals].slice(0, MAX_SIGNALS);
  browser.storage.local.set({ recentSignals }).catch(() => {});
  trackSignal(sig);

  // ── Determine urgency ─────────────────────────────────────────────────────
  const isUrgent = sig.tier === 'GOLDEN' && sig.confidence >= 85;
  const isHot    = (sig.tier === 'GOLDEN' && sig.confidence >= 75) ||
                   (sig.tier === 'SILVER' && sig.confidence >= 90);

  console.log(`[Signal${isUrgent ? ' 🚨URGENT' : isHot ? ' 🔥HOT' : ''}] ${sig.type} ${sig.pair} ${sig.timeframe} | ${sig.confidence}% ${sig.tier} | $${sig.entry}`);

  // ── Store urgent flag so popup can show banner ────────────────────────────
  if (isUrgent || isHot) {
    browser.storage.local.set({
      urgentSignal: {
        ...sig,
        isUrgent,
        detectedAt: Date.now(),
      }
    }).catch(() => {});
  }

  if (settings.notificationsEnabled) {
    // ── Request sound alert (played by popup) ─────────────────────────────
    if (settings.soundEnabled !== false) {
      if (isUrgent) requestSound('urgent');
      else if (sig.type === 'LONG')  requestSound('long');
      else                           requestSound('short');
    }

    const id = `sig_${sig.id}`;
    notifMap.set(id, sig);

    if (isUrgent) {
      // 🚨 URGENT — fire TWO notifications back to back for maximum visibility
      const dirEmoji = sig.type === 'LONG' ? '📈🟢' : '📉🔴';
      const urgentTitle = `🚨 URGENT ${dirEmoji} ${sig.pair.replace('USDT', '/USDT')} — ${sig.confidence}% GOLDEN`;
      const urgentMsg   = `${sig.timeframe.toUpperCase()} | Entry $${sig.entry.toLocaleString()} | SL $${sig.stopLoss.toLocaleString()} | TP $${sig.takeProfit.toLocaleString()} | RR ${sig.riskReward.toFixed(1)}x`;

      browser.notifications.create(id, {
        type:     'basic',
        iconUrl:  browser.runtime.getURL('icons/icon96.png'),
        title:    urgentTitle,
        message:  urgentMsg,
        priority: 2,
      }).catch(() => {});

      // Second notification 2s later for extra attention
      setTimeout(() => {
        browser.notifications.create(`${id}_2`, {
          type:    'basic',
          iconUrl: browser.runtime.getURL('icons/icon96.png'),
          title:   `🚨 ${sig.type} ${sig.pair.replace('USDT','')} — DON'T MISS THIS`,
          message: `${sig.tier} signal | ${sig.confidence}% confidence | ${sig.reasons.slice(0,3).join(' · ')}`,
          priority: 2,
        }).catch(() => {});
        notifMap.set(`${id}_2`, sig);
      }, 2000);

    } else if (isHot) {
      // 🔥 HOT — single prominent notification
      browser.notifications.create(id, {
        type:    'basic',
        iconUrl: browser.runtime.getURL('icons/icon96.png'),
        title:   `🔥 ${sig.type === 'LONG' ? '📈 LONG' : '📉 SHORT'} ${sig.pair.replace('USDT', '/USDT')} — ${sig.confidence}%`,
        message: `${sig.timeframe.toUpperCase()} ${sig.tier} | $${sig.entry.toLocaleString()} → TP $${sig.takeProfit.toLocaleString()} | RR ${sig.riskReward.toFixed(1)}x`,
        priority: 1,
      }).catch(() => {});

    } else {
      // Normal notification
      browser.notifications.create(id, {
        type:    'basic',
        iconUrl: browser.runtime.getURL('icons/icon48.png'),
        title:   `${sig.type === 'LONG' ? '📈 LONG 🟢' : '📉 SHORT 🔴'} — ${sig.pair.replace('USDT', '/USDT')}`,
        message: `${sig.timeframe.toUpperCase()} | ${sig.confidence}% | $${sig.entry.toLocaleString()} | ${sig.reasons.slice(0,2).join(' · ')}`,
      }).catch(() => {});
    }
  }
}



// ─── Performance Tracking State ───────────────────────────────────────────────

let signalOutcomes: SignalOutcome[] = [];
let perfCheckTimer: ReturnType<typeof setTimeout> | null = null;

async function loadOutcomes(): Promise<void> {
  try {
    const d = await browser.storage.local.get('signalOutcomes');
    if (Array.isArray((d as any).signalOutcomes)) {
      signalOutcomes = (d as any).signalOutcomes as SignalOutcome[];
      const cutoff = Date.now() - 30 * 24 * 3600 * 1000;
      signalOutcomes = signalOutcomes.filter(o => o.openedAt > cutoff);
    }
  } catch { /* ignore */ }
}

async function saveOutcomes(): Promise<void> {
  await browser.storage.local.set({ signalOutcomes }).catch(() => {});
}

function trackSignal(sig: Signal): void {
  if (sig.id.startsWith('dbg_')) return;
  if (signalOutcomes.some(o => o.signal.id === sig.id)) return;
  signalOutcomes.push({
    signal:   sig,
    status:   'PENDING',
    openedAt: sig.timestamp,
    source:   'forward',
  });
  saveOutcomes();
}

function checkOutcome(outcome: SignalOutcome, candles: OHLCV[]): SignalOutcome {
  const { signal } = outcome;
  const entryTime = signal.candleTime;
  const entry     = signal.entry;
  const tp        = signal.takeProfit;
  const sl        = signal.stopLoss;
  const isLong    = signal.type === 'LONG';
  let maxRun = 0, maxDraw = 0;
  const slDist = Math.abs(entry - sl);
  if (slDist === 0) return outcome;

  // ── Trailing stop parameters (from Python engine signal) ──────────────────
  // trailActivate: price level where trailing kicks in
  // trailDistance: how far below peak the trailing SL sits
  const trailActivate = signal.trailActivate && signal.trailActivate > 0
    ? signal.trailActivate
    : entry + 0.5 * slDist;             // default: activate at +0.5R
  const trailGap = signal.trailDistance && signal.trailDistance > 0
    ? signal.trailDistance
    : 0.35 * slDist;                    // default: trail 0.35R below peak

  let trailingActive = false;
  let trailingSL     = sl;
  let peakPrice      = entry;

  for (const c of candles) {
    if (c.time < entryTime) continue;

    // Update peak and trailing SL
    if (isLong && c.high > peakPrice) peakPrice = c.high;

    // Activate trailing stop
    if (!trailingActive && isLong && peakPrice >= trailActivate) {
      trailingActive = true;
    }

    // Move trailing SL up (never down)
    if (trailingActive) {
      const newSL = peakPrice - trailGap;
      if (newSL > trailingSL) trailingSL = newSL;
    }

    const effectiveSL = Math.max(trailingSL, sl);

    const favorable = isLong ? c.high - entry : entry - c.low;
    const adverse   = isLong ? entry - c.low  : c.high - entry;
    if (favorable > maxRun)  maxRun  = favorable;
    if (adverse   > maxDraw) maxDraw = adverse;

    const tpHit = isLong ? c.high >= tp  : c.low  <= tp;
    const slHit = isLong ? c.low  <= effectiveSL : c.high >= effectiveSL;

    if (tpHit && slHit) {
      const tpFirst = isLong ? c.open <= tp : c.open >= tp;
      if (tpFirst) {
        return { ...outcome, status: 'WIN', closedAt: c.time * 1000, closePrice: tp,
          rrAchieved: parseFloat((Math.abs(tp - entry) / slDist).toFixed(2)),
          maxRunup: parseFloat((maxRun / slDist).toFixed(2)),
          maxDrawdown: parseFloat((maxDraw / slDist).toFixed(2)) };
      } else {
        const rr = (effectiveSL - entry) / slDist;
        const status = rr > 0 ? 'WIN' : 'LOSS';
        return { ...outcome, status, closedAt: c.time * 1000, closePrice: effectiveSL,
          rrAchieved: parseFloat(rr.toFixed(2)),
          maxRunup: parseFloat((maxRun / slDist).toFixed(2)),
          maxDrawdown: parseFloat((maxDraw / slDist).toFixed(2)) };
      }
    }
    if (tpHit) {
      return { ...outcome, status: 'WIN', closedAt: c.time * 1000, closePrice: tp,
        rrAchieved: parseFloat((Math.abs(tp - entry) / slDist).toFixed(2)),
        maxRunup: parseFloat((maxRun / slDist).toFixed(2)),
        maxDrawdown: parseFloat((maxDraw / slDist).toFixed(2)) };
    }
    if (slHit) {
      const rr = (effectiveSL - entry) / slDist;
      const status = rr > 0 ? 'WIN' : 'LOSS';
      return { ...outcome, status, closedAt: c.time * 1000, closePrice: effectiveSL,
        rrAchieved: parseFloat(rr.toFixed(2)),
        maxRunup: parseFloat((maxRun / slDist).toFixed(2)),
        maxDrawdown: parseFloat((maxDraw / slDist).toFixed(2)) };
    }
  }

  // Expired after 30 days
  if (Date.now() - signal.timestamp > 30 * 24 * 3600 * 1000) {
    // If trailing was active and SL is above entry, lock in as WIN
    if (trailingActive && trailingSL > entry) {
      const rr = (trailingSL - entry) / slDist;
      return { ...outcome, status: 'WIN', closedAt: Date.now(), closePrice: trailingSL,
        rrAchieved: parseFloat(rr.toFixed(2)),
        maxRunup: parseFloat((maxRun / slDist).toFixed(2)),
        maxDrawdown: parseFloat((maxDraw / slDist).toFixed(2)) };
    }
    return { ...outcome, status: 'EXPIRED', closedAt: Date.now(),
      maxRunup: parseFloat((maxRun / slDist).toFixed(2)),
      maxDrawdown: parseFloat((maxDraw / slDist).toFixed(2)) };
  }

  return { ...outcome,
    maxRunup: parseFloat((maxRun / slDist).toFixed(2)),
    maxDrawdown: parseFloat((maxDraw / slDist).toFixed(2)) };
}

async function checkPendingOutcomes(): Promise<void> {
  const pending = signalOutcomes.filter(o => o.status === 'PENDING');
  if (pending.length === 0) return;
  let changed = false;

  for (const outcome of pending) {
    try {
      // Fetch fresh candles from Python engine for this pair/TF
      const pair = outcome.signal.pair;
      const tf   = outcome.signal.timeframe;
      let candles = getCandles(pair, tf);

      // If local candle store is empty (Python-only mode), fetch from Binance directly
      if (candles.length === 0) {
        try {
          const tfMap: Record<string, string> = {
            '1m':'1m','5m':'5m','15m':'15m','30m':'30m','1h':'1h','4h':'4h','1d':'1d',
          };
          const url = `https://api.binance.com/api/v3/klines?symbol=${pair}&interval=${tfMap[tf] ?? '1h'}&limit=200`;
          const ctrl  = new AbortController();
          const timer = setTimeout(() => ctrl.abort(), 8000);
          const resp  = await fetch(url, { signal: ctrl.signal });
          clearTimeout(timer);
          if (resp.ok) {
            const raw: unknown[][] = await resp.json();
            candles = raw.map((r: any) => ({
              time:   Math.floor(r[0] / 1000),
              open:   parseFloat(r[1]),
              high:   parseFloat(r[2]),
              low:    parseFloat(r[3]),
              close:  parseFloat(r[4]),
              volume: parseFloat(r[5]),
            }));
          }
        } catch { /* ignore fetch error */ }
      }

      if (candles.length === 0) continue;

      const updated = checkOutcome(outcome, candles);
      if (updated.status !== 'PENDING') {
        const idx = signalOutcomes.findIndex(o => o.signal.id === outcome.signal.id);
        if (idx >= 0) { signalOutcomes[idx] = updated; changed = true; }
        console.log(`[Perf] ${updated.signal.pair} ${updated.signal.type} → ${updated.status} R:R ${updated.rrAchieved} ${updated.status === 'WIN' && (updated.rrAchieved ?? 0) < updated.signal.riskReward ? '(trailing stop)' : ''}`);
      }
    } catch (e) { /* ignore */ }
  }
  if (changed) await saveOutcomes();
}

function schedulePerfChecks(): void {
  if (perfCheckTimer) clearTimeout(perfCheckTimer);
  perfCheckTimer = setTimeout(async () => {
    await checkPendingOutcomes();
    schedulePerfChecks();
  }, 5 * 60 * 1000);
}

async function runBacktest(): Promise<{ added: number }> {
  console.log('[Perf] Fetching performance data from Python engine...');
  let added = 0;

  try {
    // ── Fetch resolved signals from Python engine's /performance endpoint ──
    const ctrl  = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 10_000);
    const resp  = await fetch(`${PYTHON_ENGINE_URL}/performance`, { signal: ctrl.signal });
    clearTimeout(timer);

    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);

    const data = await resp.json() as {
      total: number; wins: number; losses: number;
      win_rate: number; avg_rr_win: number; profit_factor: number;
      recent: Array<{
        id: string; pair: string; timeframe: string; type: string;
        tier: string; confidence: number; entry: number;
        stop_loss: number; take_profit: number; risk_reward: number;
        trail_activate?: number; trail_distance?: number;
        reasons: string | string[]; indicators: string | object;
        timestamp: number; candle_time: number;
        status: string; close_price?: number; closed_at?: number; rr_achieved?: number;
      }>;
    };

    const recent = data.recent ?? [];
    // Don't filter by user confidence threshold here — engine already filtered at source
    // This was causing resolved signals to be invisible on performance board

    for (const row of recent) {
      // Skip if already tracked
      if (signalOutcomes.some(o => o.signal.id === row.id)) continue;

      // Parse JSON fields if they came as strings
      let reasons: string[] = [];
      try { reasons = typeof row.reasons === 'string' ? JSON.parse(row.reasons) : (row.reasons ?? []); }
      catch { reasons = []; }

      let indicators: Signal['indicators'] = { rsi: 0, emaStack: '', macdCross: false, nearLevel: null };
      try {
        const ind = typeof row.indicators === 'string' ? JSON.parse(row.indicators) : (row.indicators ?? {});
        indicators = {
          rsi:       ind.rsi       ?? 0,
          emaStack:  ind.emaStack  ?? '',
          macdCross: ind.macdCross ?? false,
          nearLevel: ind.nearLevel ?? null,
          ...ind,   // preserve patterns, fvg, rsi_4h etc.
        };
      } catch { /* use defaults */ }

      // Build a Signal object from the DB row
      const sig: Signal = {
        id:            row.id,
        pair:          row.pair as any,
        timeframe:     row.timeframe as any,
        type:          row.type as any,
        tier:          (row.tier ?? 'NORMAL') as any,
        confidence:    row.confidence,
        reasons,
        entry:         row.entry,
        stopLoss:      row.stop_loss,
        takeProfit:    row.take_profit,
        riskReward:    row.risk_reward,
        trailActivate: row.trail_activate,
        trailDistance: row.trail_distance,
        trailActivateR: 0.5,
        trailDistanceR: 0.35,
        timestamp:     row.timestamp,
        candleTime:    row.candle_time,
        indicators,
      };

      // Map DB status to OutcomeStatus
      const status = (['WIN','LOSS','EXPIRED','PENDING'].includes(row.status)
        ? row.status : 'PENDING') as any;

      const outcome: SignalOutcome = {
        signal:    sig,
        status,
        openedAt:  row.timestamp,
        closedAt:  row.closed_at ? row.closed_at : undefined,
        closePrice:row.close_price ?? undefined,
        rrAchieved:row.rr_achieved ?? undefined,
        source:    'forward',
      };

      signalOutcomes.push(outcome);
      added++;
    }

    await saveOutcomes();
    console.log(`[Perf] Synced ${added} outcomes from Python engine (${data.wins}W / ${data.losses}L / ${data.win_rate}% WR)`);

  } catch (e) {
    console.warn('[Perf] Python engine performance fetch failed:', (e as Error).message);
    // No fallback — old worker backtest disabled
  }

  return { added };
}

// runWorkerSync removed — backtest now uses Python engine /performance endpoint

function calcStats(outcomes: SignalOutcome[]): PerformanceStats {
  // Only include signals with confidence >= 70
  const validOutcomes = outcomes.filter(o => (o.signal.confidence ?? 0) >= 70);
  const resolved = validOutcomes.filter(o => o.status === 'WIN' || o.status === 'LOSS');
  const wins     = resolved.filter(o => o.status === 'WIN');
  const losses   = resolved.filter(o => o.status === 'LOSS');
  const pending  = validOutcomes.filter(o => o.status === 'PENDING').length;
  const expired  = validOutcomes.filter(o => o.status === 'EXPIRED').length;

  const winRate = resolved.length > 0 ? Math.round((wins.length / resolved.length) * 100) : 0;
  const avgRRAchieved = wins.length > 0
    ? parseFloat((wins.reduce((s, o) => s + (o.rrAchieved ?? 0), 0) / wins.length).toFixed(2)) : 0;
  const avgRRTarget = resolved.length > 0
    ? parseFloat((resolved.reduce((s, o) => s + o.signal.riskReward, 0) / resolved.length).toFixed(2)) : 0;
  const totalWinR  = wins.reduce((s, o) => s + (o.rrAchieved ?? 0), 0);
  const totalLossR = Math.abs(losses.reduce((s, o) => s + (o.rrAchieved ?? 0), 0));
  const profitFactor = totalLossR > 0 ? parseFloat((totalWinR / totalLossR).toFixed(2)) : totalWinR > 0 ? 99 : 0;
  const avgConfidence = outcomes.length > 0
    ? Math.round(outcomes.reduce((s, o) => s + o.signal.confidence, 0) / outcomes.length) : 0;

  const makeGroup = (key: (o: SignalOutcome) => string) => {
    const g: Record<string, { wins: number; losses: number; winRate: number }> = {};
    for (const o of resolved) {
      const k = key(o);
      if (!g[k]) g[k] = { wins: 0, losses: 0, winRate: 0 };
      if (o.status === 'WIN') g[k].wins++; else g[k].losses++;
    }
    for (const k of Object.keys(g)) {
      const t = g[k].wins + g[k].losses;
      g[k].winRate = t > 0 ? Math.round((g[k].wins / t) * 100) : 0;
    }
    return g;
  };

  const byPair      = makeGroup(o => o.signal.pair);
  const byTimeframe = makeGroup(o => o.signal.timeframe);
  const byTier      = makeGroup(o => o.signal.tier ?? 'NORMAL');
  const byType      = makeGroup(o => o.signal.type);

  const best = (g: typeof byPair) =>
    Object.entries(g).filter(([,v]) => v.wins+v.losses >= 2)
      .sort((a,b) => b[1].winRate - a[1].winRate)[0]?.[0] ?? '—';

  const sorted = [...resolved].sort((a,b) => (a.closedAt ?? 0) - (b.closedAt ?? 0));
  let cumR = 0;
  const equityCurve = sorted.map(o => {
    cumR += o.rrAchieved ?? 0;
    return { date: new Date(o.closedAt ?? 0).toLocaleDateString(), cumR: parseFloat(cumR.toFixed(2)) };
  });

  return {
    totalSignals: validOutcomes.length, wins: wins.length, losses: losses.length,
    pending, expired, winRate, avgRRAchieved, avgRRTarget, profitFactor,
    bestPair: best(byPair), bestTimeframe: best(byTimeframe), bestTier: best(byTier),
    avgConfidence, byPair, byTimeframe, byTier, byType,
    last30Days: validOutcomes.slice(0, 100), equityCurve,
  };
}


// ─── Python Engine Integration ────────────────────────────────────────────────
// Polls localhost:8732 (Python engine) every 5 seconds for signals
// Falls back to built-in WebSocket engine if Python engine is not running

const PYTHON_ENGINE_URL = 'http://localhost:8732';
let pythonEngineAvailable = false;
let engineBootstrapping   = false;
let enginePairsMonitored  = 0;   // live count from /health endpoint
let pythonPollTimer: ReturnType<typeof setTimeout> | null = null;
let lastPythonSignalIds = new Set<string>();

async function checkPythonEngine(): Promise<boolean> {
  try {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 2000);
    const resp = await fetch(`${PYTHON_ENGINE_URL}/health`, { signal: ctrl.signal });
    clearTimeout(timer);
    if (!resp.ok) return false;
    const data = await resp.json() as { status: string; bootstrapping?: boolean; pairs_monitored?: number };
    engineBootstrapping  = data.bootstrapping === true;
    enginePairsMonitored = data.pairs_monitored ?? 0;
    return true;
  } catch {
    engineBootstrapping  = false;
    enginePairsMonitored = 0;
    return false;
  }
}

async function fetchPythonSignals(): Promise<void> {
  try {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 3000);
    const resp = await fetch(`${PYTHON_ENGINE_URL}/signals?limit=50`, { signal: ctrl.signal });
    clearTimeout(timer);
    if (!resp.ok) return;
    const data = await resp.json() as { signals: Signal[] };
    const engineSignals = data.signals ?? [];

    // ── Sync: remove stale signals that engine no longer has as PENDING ──────
    // This fixes the "APT still showing" bug — old cached signals get cleared
    const engineIds = new Set(engineSignals.map(s => s.id));
    const MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000; // 7 days
    const now = Date.now();

    // Keep signals that are: (a) still in engine, OR (b) resolved WIN/LOSS, OR (c) recent (<7d)
    recentSignals = recentSignals.filter(s => {
      const age = now - s.timestamp;
      const inEngine = engineIds.has(s.id);
      const resolved = (s as any).status === 'WIN' || (s as any).status === 'LOSS';
      const fresh = age < MAX_AGE_MS;
      return inEngine || resolved || fresh;
    });

    // ── Emit new signals from engine ──────────────────────────────────────────
    for (const sig of engineSignals) {
      if (lastPythonSignalIds.has(sig.id)) continue;
      lastPythonSignalIds.add(sig.id);
      if (lastPythonSignalIds.size > 200) {
        const first = lastPythonSignalIds.values().next().value;
        if (first) lastPythonSignalIds.delete(first);
      }
      emitSignal(sig);
      runBacktest().catch(() => {});
    }

    // Save cleaned list
    browser.storage.local.set({ recentSignals }).catch(() => {});
  } catch {
    // Python engine not available — silent fail
  }
}

function startPythonPolling(): void {
  if (pythonPollTimer) clearTimeout(pythonPollTimer);

  const poll = async () => {
    pythonEngineAvailable = await checkPythonEngine();
    if (pythonEngineAvailable) {
      await fetchPythonSignals();
      console.log('[BG] Python engine active — using enhanced signals');
    }
    pythonPollTimer = setTimeout(poll, pythonEngineAvailable ? 5000 : 15000);
  };

  poll();
}

// ─── TradingView Tab Tracking ─────────────────────────────────────────────────

let tvTabId: number | null = null;

// ─── Notification click ───────────────────────────────────────────────────────

browser.notifications.onClicked.addListener((notifId: string) => {
  const sig = notifMap.get(notifId);
  if (!sig) return;
  browser.storage.local.set({ pendingSignalId: sig.id })
    .then(() => (browser.browserAction as any).openPopup())
    .catch(() => {
      browser.tabs.create({ url: browser.runtime.getURL('popup.html') + '?signalId=' + sig.id })
        .catch(() => {});
    });
  browser.notifications.clear(notifId).catch(() => {});
});

// ─── Message Handler ──────────────────────────────────────────────────────────

browser.runtime.onMessage.addListener(
  (msg: unknown, _sender, reply: (r?: unknown) => void) => {
    const m = msg as BackgroundRequest;
    switch (m.type) {

      case 'GET_SIGNALS':
        reply({ signals: recentSignals } as GetSignalsResponse);
        break;

      case 'GET_CANDLES':
        reply({
          candles: getCandles(m.pair, m.timeframe),
          indicators: indStore.get(makeCandleKey(m.pair, m.timeframe)) ?? null,
        } as GetCandlesResponse);
        break;

      case 'GET_SIGNAL_DETAIL': {
        const s = recentSignals.find(x => x.id === m.signalId);
        if (!s) { reply(null); break; }
        const ind = indStore.get(makeCandleKey(s.pair, s.timeframe)) ?? null;
        reply({ signal: s, candles: getCandles(s.pair, s.timeframe), indicators: ind } as GetSignalDetailResponse);
        break;
      }

      case 'UPDATE_SETTINGS':
        settings = { ...settings, ...m.settings };
        browser.storage.sync.set({ settings }).catch(() => {});
        // Python engine handles its own pair list — no WS reconnect needed
        reply({ success: true });
        break;

      case 'DEBUG_SIGNAL':
        emitSignal({
          id: `dbg_${Date.now()}`, pair: 'BTCUSDT', timeframe: '1h', type: 'LONG',
          tier: 'SILVER' as any,
          confidence: 85,
          reasons: ['🥈 Silver: EMA21 crossed above EMA50 (confirmed uptrend)', 'EMA stack bullish: 7 > 21 > 50', 'RSI 42.3 (below midline, buy pressure)'],
          entry: 43500, stopLoss: 42150, takeProfit: 46550,
          riskReward: 2.3,
          timestamp: Date.now(), candleTime: Math.floor(Date.now() / 1000),
          indicators: { rsi: 42.3, emaStack: 'Full Bull Stack 7>21>50>100>200', macdCross: true, nearLevel: null },
        });
        reply({ success: true });
        break;


      case 'TV_CONTENT_READY':
        // Content script registered — no action needed
        break;

      case 'APPLY_TO_TV': {
        const sig = (m as any).signal as Signal;
        const TV_URL = 'https://www.tradingview.com/chart/';

        (async () => {
          try {
            // Step 1: Find or open TradingView tab
            const tvTabs = await browser.tabs.query({ url: 'https://www.tradingview.com/*' });
            let tabId: number;
            let isNewTab = false;

            if (tvTabs.length > 0 && tvTabs[0].id !== undefined) {
              tabId = tvTabs[0].id;
              // Focus the existing tab
              await browser.tabs.update(tabId, { active: true });
              const win = tvTabs[0].windowId;
              if (win) await browser.windows.update(win, { focused: true });
              console.log(`[BG] Using existing TradingView tab ${tabId}`);
            } else {
              // Open a new TradingView tab
              const newTab = await browser.tabs.create({ url: TV_URL, active: true });
              tabId = newTab.id!;
              isNewTab = true;
              console.log(`[BG] Opened new TradingView tab ${tabId}`);
            }

            // Step 2: Wait for content script to be ready
            // We ping it with retries — content script responds to 'TV_PING'
            const waitForContentScript = async (id: number, maxWait = 30000): Promise<boolean> => {
              const interval = 800;
              // Give new tabs more time to load the page fully
              await new Promise(r => setTimeout(r, isNewTab ? 5000 : 800));

              const start = Date.now();
              while (Date.now() - start < maxWait) {
                try {
                  const pong = await browser.tabs.sendMessage(id, { type: 'TV_PING' }) as any;
                  if (pong && pong.ready) {
                    console.log(`[BG] Content script ready on tab ${id}`);
                    return true;
                  }
                } catch {
                  // Content script not yet injected or page still loading
                }
                await new Promise(r => setTimeout(r, interval));
              }
              return false;
            };

            let ready = await waitForContentScript(tabId);

            // If content script didn't respond, the TV tab was probably open
            // before the extension was loaded — programmatically inject content.js
            if (!ready) {
              console.log('[BG] Content script silent — attempting programmatic injection');
              try {
                await browser.tabs.executeScript(tabId, {
                  file: 'content.js',
                  runAt: 'document_idle',
                });
                console.log('[BG] Injected content.js into existing TV tab');
                // Give it a moment to initialise
                await new Promise(r => setTimeout(r, 1500));
                // Ping again
                try {
                  const pong2 = await browser.tabs.sendMessage(tabId, { type: 'TV_PING' }) as any;
                  ready = !!(pong2?.ready);
                  if (ready) console.log('[BG] Content script ready after injection');
                } catch { /* still not ready — send anyway */ }
              } catch (injectErr) {
                console.warn('[BG] Programmatic injection failed:', injectErr);
              }
            }

            if (!ready) {
              console.warn('[BG] Content script not responding — sending anyway (may fail)');
            }

            // Step 3: Send the draw signal
            // drawMode 'lines' = three horizontal lines (Entry/SL/TP)
            // drawMode 'position' (default) = long/short zone tool
            const drawMode = (m as any).drawMode ?? 'position';
            const msgType  = drawMode === 'lines' ? 'TV_DRAW_LINES' : 'TV_DRAW_POSITION';
            console.log(`[BG] Sending ${msgType} to tab ${tabId}`);

            const result = await browser.tabs.sendMessage(tabId, {
              type: msgType,
              signal: sig,
            }) as any;

            reply(result ?? { success: true });
          } catch (err) {
            const msg = err instanceof Error ? err.message : String(err);
            console.error('[BG] APPLY_TO_TV error:', msg);
            reply({ success: false, error: msg });
          }
        })();
        return true; // async
      }

      case 'GET_PERFORMANCE':
        reply({ stats: calcStats(signalOutcomes), outcomes: signalOutcomes });
        break;

      case 'RUN_BACKTEST':
        runBacktest()
          .then(r => reply({ success: true, added: r.added }))
          .catch(e => reply({ success: false, error: String(e) }));
        return true; // async

      case 'CLEAR_PERFORMANCE':
        signalOutcomes = [];
        browser.storage.local.remove('signalOutcomes').catch(() => {});
        reply({ success: true });
        break;

      case 'OPEN_PERFORMANCE':
        browser.tabs.create({ url: browser.runtime.getURL('performance.html') });
        reply({ success: true });
        break;

      // ── Binance Trading ──────────────────────────────────────────────────
      case 'TRADE_ON_BINANCE': {
        const { signal: tradeSig } = msg as { signal: Signal; params: any };
        const cfg = settings.binance;
        if (!cfg?.apiKey || !cfg?.apiSecret) {
          reply({ success: false, error: 'Binance API key not configured. Go to Settings → Binance.' });
          break;
        }
        executeTradeFromSignal(cfg, tradeSig)
          .then(result => reply(result))
          .catch(e  => reply({ success: false, error: String(e) }));
        return true; // async reply
      }

      case 'TEST_BINANCE_CONNECTION': {
        const { config: testCfg } = msg as { config: import('../shared/types').BinanceConfig };
        testConnection(testCfg)
          .then(result => reply(result))
          .catch(e     => reply({ ok: false, error: String(e) }));
        return true; // async reply
      }

      case 'GET_BINANCE_BALANCE': {
        const cfg = settings.binance;
        if (!cfg?.apiKey) { reply({ balance: 0, error: 'API key not configured' }); break; }
        getFuturesBalance(cfg)
          .then(balance => reply({ balance }))
          .catch(e      => reply({ balance: 0, error: String(e) }));
        return true;
      }

      case 'GET_OPEN_POSITIONS': {
        const cfg = settings.binance;
        if (!cfg?.apiKey) { reply({ positions: [], error: 'API key not configured' }); break; }
        getOpenPositions(cfg)
          .then(positions => reply({ positions }))
          .catch(e        => reply({ positions: [], error: String(e) }));
        return true;
      }
      // ────────────────────────────────────────────────────────────────────

      case 'GET_ENGINE_STATUS':
        // Also return urgent signal if any (within last 5 min)
        browser.storage.local.get('urgentSignal').then((d: any) => {
          const us = d.urgentSignal;
          const fresh = us && (Date.now() - us.detectedAt) < 5 * 60 * 1000;
          reply({
            pythonEngineAvailable,
            pythonEngineBootstrapping: engineBootstrapping,
            wsState: ws?.readyState ?? -1,
            pairs: settings.activePairs.length,
            timeframes: settings.activeTimeframes.length,
            pairsMonitored: enginePairsMonitored,
            urgentSignal: fresh ? us : null,
          });
        }).catch(() => {
          reply({
            pythonEngineAvailable,
            pythonEngineBootstrapping: engineBootstrapping,
            wsState: ws?.readyState ?? -1,
            pairs: settings.activePairs.length,
            timeframes: settings.activeTimeframes.length,
            pairsMonitored: enginePairsMonitored,
            urgentSignal: null,
          });
        });
        return true;

      case 'GET_STATUS':
        reply({
          wsState: ws?.readyState ?? -1,
          pairs: settings.activePairs.length,
          timeframes: settings.activeTimeframes.length,
          candleKeys: candleStore.size,
          signals: recentSignals.length,
          workerReady: worker !== null,
        });
        break;
    }
  }
);

// ─── Startup — deliberately slow to avoid freezing browser ───────────────────

browser.runtime.onInstalled.addListener(() => {
  console.log('[BG] Installed');
  browser.storage.sync.set({ settings: DEFAULT_SETTINGS }).catch(() => {});
});

(async function init() {
  try {
    // Step 1 — load stored settings (fast)
    const sd = await browser.storage.sync.get('settings').catch(() => ({}));
    if ((sd as any).settings) settings = {
      ...DEFAULT_SETTINGS,
      ...(sd as any).settings as UserSettings,
      binance: { ...DEFAULT_BINANCE_CONFIG, ...((sd as any).settings as UserSettings).binance },
    };

    // Step 2 — load stored signals (fast)
    const ld = await browser.storage.local.get('recentSignals').catch(() => ({}));
    if (Array.isArray((ld as any).recentSignals)) recentSignals = (ld as any).recentSignals as Signal[];

    console.log(`[BG] Init — ${settings.activePairs.length} pairs × ${settings.activeTimeframes.length} timeframes`);
    await loadOutcomes();

    // ── Python engine is the SOLE signal source ────────────────────────────
    // Old worker / WebSocket / historical fetches are disabled.
    // Everything is handled server-side by the Python engine on port 8732.
    // Step 3 — start Python polling after 1s
    setTimeout(() => startPythonPolling(), 1_000);
    // Auto-sync performance data from engine on startup (after 5s)
    setTimeout(() => runBacktest().catch(() => {}), 5_000);
    schedulePerfChecks();

    console.log('[BG] Startup complete — using Python RSI Confluence engine exclusively');
  } catch (e) {
    console.error('[BG] Init error:', e);
  }
})();
