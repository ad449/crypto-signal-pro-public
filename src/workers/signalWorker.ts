/**
 * signalWorker.ts — Enhanced EMA Touch Strategy v2
 *
 * KEY INSIGHT from backtest analysis:
 *   The old strategy entered EMA touches REPEATEDLY in the same move,
 *   generating 10-30 signals during one trend phase — all losses or all wins.
 *   This is pure noise, not trading.
 *
 * THE FIX — "First Touch After Fresh Cross" strategy:
 *   1. Wait for a FRESH EMA cascade cross (within last 5 candles)
 *   2. Wait for price to pull back and TOUCH the EMA
 *   3. Only take the FIRST touch (not subsequent ones)
 *   4. Confirm with RSI + 4H trend agreement
 *   5. Set TP at next real S/R level (not arbitrary ATR multiple)
 *   6. Hard minimum R:R = 2.0
 *
 * ADDED: Higher timeframe candles passed in for HTF confirmation.
 * Background sends the last 500 candles which contain enough history
 * to compute 4H-equivalent EMAs by sampling every 4th candle.
 */

import type {
  OHLCV, WorkerRequest, WorkerResponse, IndicatorResult,
  MACDResult, SupportResistanceLevel, TrendLine,
  Signal, CryptoPair, Timeframe, SignalTier,
} from "../shared/types";

const MIN_RR = 2.0;   // Minimum R:R — lower than before to get enough signals
const CROSS_LOOKBACK = 6; // How many candles ago the cross must have happened (was 8)
const MAX_TOUCHES    = 1; // Only take the FIRST touch after a cross

self.onmessage = (event: MessageEvent<WorkerRequest>): void => {
  const { id, type, pair, timeframe, candles } = event.data;
  if (type !== "ANALYZE") return;
  try {
    if (candles.length < 201) {
      postMessage({ id, type: "RESULT", pair, timeframe, indicators: undefined, signals: [] } as WorkerResponse);
      return;
    }
    const indicators = computeIndicators(candles);
    const signals    = generateSignals(pair, timeframe, candles, indicators);
    postMessage({ id, type: "RESULT", pair, timeframe, indicators, signals } as WorkerResponse);
  } catch (err) {
    postMessage({ id, type: "ERROR", pair, timeframe, error: err instanceof Error ? err.message : String(err) } as WorkerResponse);
  }
};

function computeIndicators(candles: OHLCV[]): IndicatorResult {
  return {
    ema7:   calcEMA(candles, 7),
    ema21:  calcEMA(candles, 21),
    ema50:  calcEMA(candles, 50),
    ema100: calcEMA(candles, 100),
    ema200: calcEMA(candles, 200),
    rsi:    calcRSI(candles, 14),
    macd:   calcMACD(candles, 12, 26, 9),
    atr:    calcATR(candles, 14),
    supportResistanceLevels: detectSR(candles, 5, 0.003),
    trendLines: detectTrendLines(candles, 3),
  };
}

export function calcEMA(candles: OHLCV[], period: number): number[] {
  const closes = candles.map(c => c.close);
  const k = 2 / (period + 1);
  const ema: number[] = new Array(period - 1).fill(NaN);
  ema.push(closes.slice(0, period).reduce((a, b) => a + b, 0) / period);
  for (let i = period; i < closes.length; i++)
    ema.push(closes[i] * k + ema[ema.length - 1] * (1 - k));
  return ema;
}

export function calcRSI(candles: OHLCV[], period = 14): number[] {
  const closes = candles.map(c => c.close);
  const gains: number[] = [], losses: number[] = [];
  for (let i = 1; i < closes.length; i++) {
    const d = closes[i] - closes[i - 1];
    gains.push(d > 0 ? d : 0);
    losses.push(d < 0 ? -d : 0);
  }
  const rsi: number[] = new Array(period + 1).fill(NaN);
  let ag = gains.slice(0, period).reduce((a, b) => a + b, 0) / period;
  let al = losses.slice(0, period).reduce((a, b) => a + b, 0) / period;
  for (let i = period; i < gains.length; i++) {
    ag = (ag * (period - 1) + gains[i]) / period;
    al = (al * (period - 1) + losses[i]) / period;
    if (ag === 0 && al === 0) rsi.push(50);
    else { const rs = al === 0 ? Infinity : ag / al; rsi.push(rs === Infinity ? 100 : 100 - 100 / (1 + rs)); }
  }
  return rsi;
}

export function calcMACD(candles: OHLCV[], fast = 12, slow = 26, sig = 9): MACDResult {
  const fe = calcEMA(candles, fast), se = calcEMA(candles, slow);
  const ml = fe.map((v, i) => isNaN(v) || isNaN(se[i]) ? NaN : v - se[i]);
  const vi: number[] = [], vv: number[] = [];
  ml.forEach((v, i) => { if (!isNaN(v)) { vi.push(i); vv.push(v); } });
  const sl = new Array(candles.length).fill(NaN);
  if (vv.length >= sig) {
    const k = 2 / (sig + 1);
    let prev = vv.slice(0, sig).reduce((a, b) => a + b, 0) / sig;
    sl[vi[sig - 1]] = prev;
    for (let i = sig; i < vv.length; i++) { prev = vv[i] * k + prev * (1 - k); sl[vi[i]] = prev; }
  }
  return { macd: ml, signal: sl, histogram: ml.map((v, i) => isNaN(v) || isNaN(sl[i]) ? NaN : v - sl[i]) };
}

export function calcATR(candles: OHLCV[], period = 14): number[] {
  const tr = candles.map((c, i) => {
    if (i === 0) return c.high - c.low;
    const p = candles[i - 1];
    return Math.max(c.high - c.low, Math.abs(c.high - p.close), Math.abs(c.low - p.close));
  });
  const atr = [tr[0]];
  for (let i = 1; i < tr.length; i++) atr.push((atr[i - 1] * (period - 1) + tr[i]) / period);
  return atr;
}

export function detectSR(candles: OHLCV[], lookback = 5, tol = 0.003): SupportResistanceLevel[] {
  const highs: number[] = [], lows: number[] = [];
  for (let i = lookback; i < candles.length - lookback; i++) {
    const sl = candles.slice(i - lookback, i + lookback + 1);
    if (candles[i].high === Math.max(...sl.map(c => c.high))) highs.push(candles[i].high);
    if (candles[i].low  === Math.min(...sl.map(c => c.low)))  lows.push(candles[i].low);
  }
  function cluster(prices: number[], type: "support" | "resistance"): SupportResistanceLevel[] {
    const levels: SupportResistanceLevel[] = [];
    const sorted = [...prices].sort((a, b) => a - b);
    let i = 0;
    while (i < sorted.length) {
      const base = sorted[i]; let count = 1, sum = base;
      while (i + count < sorted.length && Math.abs(sorted[i + count] - base) / base < tol) { sum += sorted[i + count]; count++; }
      levels.push({ price: sum / count, strength: count, type });
      i += count;
    }
    return levels.sort((a, b) => b.strength - a.strength);
  }
  return [...cluster(highs, "resistance"), ...cluster(lows, "support")];
}

export function detectTrendLines(candles: OHLCV[], lookback = 3, minPivots = 3): TrendLine[] {
  const ph: { i: number; price: number }[] = [], pl: { i: number; price: number }[] = [];
  for (let i = lookback; i < candles.length - lookback; i++) {
    const sl = candles.slice(i - lookback, i + lookback + 1);
    if (candles[i].high === Math.max(...sl.map(c => c.high))) ph.push({ i, price: candles[i].high });
    if (candles[i].low  === Math.min(...sl.map(c => c.low)))  pl.push({ i, price: candles[i].low  });
  }
  function lr(pts: { i: number; price: number }[]) {
    const n = pts.length, sx = pts.reduce((s, p) => s + p.i, 0), sy = pts.reduce((s, p) => s + p.price, 0);
    const sxy = pts.reduce((s, p) => s + p.i * p.price, 0), sx2 = pts.reduce((s, p) => s + p.i * p.i, 0);
    const slope = (n * sxy - sx * sy) / (n * sx2 - sx * sx);
    const intercept = (sy - slope * sx) / n, yMean = sy / n;
    const ssTot = pts.reduce((s, p) => s + (p.price - yMean) ** 2, 0);
    const ssRes = pts.reduce((s, p) => s + (p.price - (slope * p.i + intercept)) ** 2, 0);
    return { slope, intercept, r2: ssTot === 0 ? 1 : 1 - ssRes / ssTot };
  }
  const lines: TrendLine[] = [];
  if (pl.length >= minPivots) { const { slope, intercept, r2 } = lr(pl); if (r2 > 0.8 && slope > 0) lines.push({ slope, intercept, startIndex: pl[0].i, endIndex: pl[pl.length-1].i, type: "uptrend", r2 }); }
  if (ph.length >= minPivots) { const { slope, intercept, r2 } = lr(ph); if (r2 > 0.8 && slope < 0) lines.push({ slope, intercept, startIndex: ph[0].i, endIndex: ph[ph.length-1].i, type: "downtrend", r2 }); }
  return lines;
}

// ─── HTF Simulation ───────────────────────────────────────────────────────────
// Simulate 4H chart by sampling every 4th 1H candle
// Simulate 1D chart by sampling every 24th 1H candle
function sampleEMA(candles: OHLCV[], step: number, emaPeriod: number): number[] {
  const sampled = candles.filter((_, i) => i % step === 0);
  if (sampled.length < emaPeriod) return new Array(candles.length).fill(NaN);
  const sampledEMA = calcEMA(sampled, emaPeriod);
  // Map back to original candle indices
  const result: number[] = new Array(candles.length).fill(NaN);
  let sIdx = 0;
  for (let i = 0; i < candles.length; i++) {
    if (i % step === 0) sIdx = Math.floor(i / step);
    if (sIdx < sampledEMA.length) result[i] = sampledEMA[sIdx];
  }
  return result;
}

// ─── Cross detection ──────────────────────────────────────────────────────────

function crossedBelow(f: number[], s: number[], i: number): boolean {
  if (i < 1) return false;
  return f[i-1] >= s[i-1] && f[i] < s[i] && !isNaN(f[i-1]) && !isNaN(s[i-1]);
}
function crossedAbove(f: number[], s: number[], i: number): boolean {
  if (i < 1) return false;
  return f[i-1] <= s[i-1] && f[i] > s[i] && !isNaN(f[i-1]) && !isNaN(s[i-1]);
}

// Find the most recent cross within lookback candles, return its index or -1
function findRecentCross(
  fast: number[], slow: number[], idx: number,
  direction: "above" | "below", lookback: number
): number {
  for (let j = idx; j >= Math.max(1, idx - lookback); j--) {
    if (direction === "below" && crossedBelow(fast, slow, j)) return j;
    if (direction === "above" && crossedAbove(fast, slow, j)) return j;
  }
  return -1;
}

// Count how many times EMA touch occurred since the cross
function touchCountSinceCross(
  candles: OHLCV[], emaVals: number[], atrVals: number[],
  crossIdx: number, currentIdx: number, isLong: boolean, tol: number
): number {
  let count = 0;
  for (let i = crossIdx + 1; i < currentIdx; i++) {
    const c = candles[i], a = atrVals[i], e = emaVals[i];
    if (isNaN(e) || isNaN(a)) continue;
    const touched = isLong
      ? c.low <= e + a * tol && c.low >= e - a * tol * 2
      : c.high >= e - a * tol && c.high <= e + a * tol * 2;
    if (touched) count++;
  }
  return count;
}

function describeStack(e7: number, e21: number, e50: number, e100: number, e200: number): string {
  if (e7>e21&&e21>e50&&e50>e100&&e100>e200) return "Full Bull 7>21>50>100>200";
  if (e7<e21&&e21<e50&&e50<e100&&e100<e200) return "Full Bear 7<21<50<100<200";
  if (e7>e21&&e21>e50) return "Bull: 7>21>50";
  if (e7<e21&&e21<e50) return "Bear: 7<21<50";
  return `7:${e7.toFixed(1)} 21:${e21.toFixed(1)} 50:${e50.toFixed(1)}`;
}

function avgVol(candles: OHLCV[], period = 20): number {
  const s = Math.max(0, candles.length - period - 1);
  const sl = candles.slice(s, candles.length - 1);
  return sl.reduce((a, c) => a + c.volume, 0) / (sl.length || 1);
}

function nextSRLevel(
  close: number, levels: SupportResistanceLevel[],
  direction: "above" | "below", minPct = 0.003
): number | null {
  const filtered = direction === "above"
    ? levels.filter(l => l.type === "resistance" && l.price > close * (1 + minPct))
    : levels.filter(l => l.type === "support"    && l.price < close * (1 - minPct));
  if (filtered.length === 0) return null;
  return direction === "above"
    ? filtered.sort((a, b) => a.price - b.price)[0].price
    : filtered.sort((a, b) => b.price - a.price)[0].price;
}

// ─── Main generateSignals ─────────────────────────────────────────────────────

export function generateSignals(
  pair: CryptoPair, timeframe: Timeframe, candles: OHLCV[], ind: IndicatorResult
): Signal[] {
  const signals: Signal[] = [];
  const last = candles.length - 1;
  const prev = last - 1;
  const close = candles[last].close;

  const { ema7, ema21, ema50, ema100, ema200, rsi, macd, atr, supportResistanceLevels } = ind;
  const lastATR = atr[last], lastRSI = rsi[last];

  if (isNaN(lastATR) || lastATR === 0) return signals;
  if ([ema7[last], ema21[last], ema50[last], ema100[last], ema200[last]].some(isNaN)) return signals;

  // Compute HTF EMAs by sampling
  // 4H equivalent: sample every 4 candles (for 1H data)
  // 1D equivalent: sample every 24 candles (for 1H data)
  // For 4H data: sample every 6 for 1D equivalent
  const step4h = timeframe === "15m" ? 16 : timeframe === "1h" ? 4 : timeframe === "4h" ? 1 : 4;
  const step1d = timeframe === "15m" ? 96 : timeframe === "1h" ? 24 : timeframe === "4h" ? 6 : 24;

  const ema21_htf = sampleEMA(candles, step4h, 21);
  const ema50_htf = sampleEMA(candles, step4h, 50);
  const ema50_1d  = sampleEMA(candles, step1d, 50);

  const makeId = () => `${pair}_${timeframe}_${candles[last].time}_${Math.random().toString(36).slice(2, 6)}`;
  const hist  = macd.histogram[last];
  const hPrev = macd.histogram[prev];

  function tryBuild(isSell: boolean): Signal | null {

    // ── GATE 1: Fresh EMA cascade cross in last CROSS_LOOKBACK candles ──────
    // We need a recent EMA7/21 cross (NORMAL), EMA21/50 cross (SILVER), or
    // EMA21/100 cross (GOLDEN). The cross must be RECENT — not 50 candles ago.
    let tier: SignalTier | null = null;
    let crossIdx = -1;
    let crossEMA: number[] = ema21; // which EMA to check for touch

    if (isSell) {
      // GOLDEN: EMA21 or EMA50 crossed below EMA100 or EMA200
      const gIdx = Math.max(
        findRecentCross(ema21, ema100, last, "below", CROSS_LOOKBACK),
        findRecentCross(ema21, ema200, last, "below", CROSS_LOOKBACK),
        findRecentCross(ema50, ema100, last, "below", CROSS_LOOKBACK),
      );
      if (gIdx >= 0 && ema21[last] < ema100[last] && ema50[last] < ema100[last]) {
        tier = "GOLDEN"; crossIdx = gIdx; crossEMA = ema21;
      }

      // SILVER: EMA21 crossed below EMA50
      if (!tier) {
        const sIdx = findRecentCross(ema21, ema50, last, "below", CROSS_LOOKBACK);
        if (sIdx >= 0 && ema21[last] < ema50[last]) {
          tier = "SILVER"; crossIdx = sIdx; crossEMA = ema21;
        }
      }

      // NORMAL: EMA7 crossed below EMA21
      if (!tier) {
        const nIdx = findRecentCross(ema7, ema21, last, "below", CROSS_LOOKBACK);
        if (nIdx >= 0 && ema7[last] < ema21[last]) {
          tier = "NORMAL"; crossIdx = nIdx; crossEMA = ema21;
        }
      }
    } else {
      const gIdx = Math.max(
        findRecentCross(ema21, ema100, last, "above", CROSS_LOOKBACK),
        findRecentCross(ema21, ema200, last, "above", CROSS_LOOKBACK),
        findRecentCross(ema50, ema100, last, "above", CROSS_LOOKBACK),
      );
      if (gIdx >= 0 && ema21[last] > ema100[last] && ema50[last] > ema100[last]) {
        tier = "GOLDEN"; crossIdx = gIdx; crossEMA = ema21;
      }

      if (!tier) {
        const sIdx = findRecentCross(ema21, ema50, last, "above", CROSS_LOOKBACK);
        if (sIdx >= 0 && ema21[last] > ema50[last]) {
          tier = "SILVER"; crossIdx = sIdx; crossEMA = ema21;
        }
      }

      if (!tier) {
        const nIdx = findRecentCross(ema7, ema21, last, "above", CROSS_LOOKBACK);
        if (nIdx >= 0 && ema7[last] > ema21[last]) {
          tier = "NORMAL"; crossIdx = nIdx; crossEMA = ema21;
        }
      }
    }

    if (!tier || crossIdx < 0) return null;

    // ── GATE 2: This is the FIRST touch after the cross ───────────────────
    // Count touches between the cross and the current candle
    const touchesBefore = touchCountSinceCross(
      candles, crossEMA, atr, crossIdx, last, !isSell, 0.15
    );
    if (touchesBefore >= MAX_TOUCHES) return null; // already had a touch — skip

    // ── GATE 3: Current candle is actually touching the EMA ───────────────
    const c = candles[last];
    const emaVal = crossEMA[last];
    const tol = lastATR * 0.15;

    const isTouching = isSell
      ? c.high >= emaVal - tol && c.high <= emaVal + tol * 2 && c.close < emaVal
      : c.low  <= emaVal + tol && c.low  >= emaVal - tol * 2 && c.close > emaVal;

    if (!isTouching) return null;

    // ── GATE 4: Candle closed in the right direction ───────────────────────
    const rightClose = isSell ? c.close < c.open : c.close > c.open;
    if (!rightClose) return null;

    // ── GATE 5: RSI confirmation (timeframe-aware) ─────────────────────────────
    // Tighter RSI thresholds for higher timeframes
    if (!isNaN(lastRSI)) {
      const isHighTF = timeframe === "4h" || timeframe === "1d";
      const longMaxRSI  = isHighTF ? 52 : 57;  // 4H: must be below midline for longs
      const shortMinRSI = isHighTF ? 48 : 43;  // 4H: must be above midline for shorts
      if (!isSell && lastRSI > longMaxRSI)  return null;
      if (isSell  && lastRSI < shortMinRSI) return null;
    }

    // ── GATE 6: HTF trend agreement ─────────────────────────────────────────────
    // For 15m/1h signals: check 4H EMA alignment
    // For 4h signals: check 1D EMA alignment (stricter)
    const htf21 = ema21_htf[last], htf50 = ema50_htf[last];
    if (timeframe === "4h" || timeframe === "1d") {
      // 4H signals must agree with 1D trend
      const d50val = ema50_1d[last];
      if (!isNaN(d50val)) {
        if (!isSell && close < d50val) return null;
        if (isSell  && close > d50val) return null;
      }
    } else {
      // 1H/15m signals must agree with 4H EMA alignment
      if (!isNaN(htf21) && !isNaN(htf50)) {
        if (!isSell && htf21 < htf50) return null;
        if (isSell  && htf21 > htf50) return null;
      }
    }

    // ── GATE 7: Price on correct side of 1D EMA50 ─────────────────────────
    const d50 = ema50_1d[last];
    if (!isNaN(d50)) {
      if (!isSell && close < d50 * 0.995) return null; // below daily EMA50 — no longs
      if (isSell  && close > d50 * 1.005) return null; // above daily EMA50 — no shorts
    }

    // ── SL: tight — 0.25 ATR below/above the EMA ──────────────────────────
    const sl = isSell
      ? emaVal + lastATR * 0.25
      : emaVal - lastATR * 0.25;
    const slDist = Math.abs(close - sl);
    if (slDist <= 0) return null;

    // ── TP: next real S/R level OR ATR-based fallback ─────────────────────
    const srTP = nextSRLevel(close, supportResistanceLevels, isSell ? "below" : "above", 0.003);
    let tp: number;
    let tpFromSR = false;

    if (srTP !== null) {
      const srRR = Math.abs(srTP - close) / slDist;
      if (srRR >= MIN_RR) {
        tp = srTP;
        tpFromSR = true;
      } else {
        // SR level too close — use ATR-based TP instead
        tp = isSell ? close - lastATR * 2.5 : close + lastATR * 2.5;
      }
    } else {
      tp = isSell ? close - lastATR * 2.5 : close + lastATR * 2.5;
    }

    // ── Final R:R check ────────────────────────────────────────────────────
    const tpDist = Math.abs(tp - close);
    const rr = parseFloat((tpDist / slDist).toFixed(2));
    if (rr < MIN_RR) return null;

    // ── Confidence score ───────────────────────────────────────────────────
    const baseScore: Record<SignalTier, number> = { GOLDEN: 82, SILVER: 70, NORMAL: 58 };
    let score = baseScore[tier];
    const reasons: string[] = [];

    // Main reason
    reasons.push({
      GOLDEN: isSell ? "🏆 Golden: EMA21+50 fresh cross below EMA100/200" : "🏆 Golden: EMA21+50 fresh cross above EMA100/200",
      SILVER: isSell ? "🥈 Silver: EMA21 freshly crossed below EMA50" : "🥈 Silver: EMA21 freshly crossed above EMA50",
      NORMAL: isSell ? "⚡ EMA7 freshly crossed below EMA21" : "⚡ EMA7 freshly crossed above EMA21",
    }[tier]);

    reasons.push(`🎯 First EMA touch after cross (cross ${last - crossIdx} candles ago)`);

    // HTF confirmation bonus
    if (!isNaN(htf21) && !isNaN(htf50)) {
      const htfAligned = isSell ? htf21 < htf50 : htf21 > htf50;
      if (htfAligned) { score += 6; reasons.push("4H trend confirms direction"); }
    }
    if (!isNaN(d50)) {
      const d50ok = isSell ? close < d50 : close > d50;
      if (d50ok) { score += 4; reasons.push("Price on correct side of daily EMA50"); }
    }

    // RSI confirmation
    if (!isNaN(lastRSI)) {
      if (!isSell && lastRSI < 45) { score += 5; reasons.push(`RSI ${lastRSI.toFixed(1)} (oversold — strong buy)`); }
      else if (!isSell && lastRSI < 55) { score += 3; reasons.push(`RSI ${lastRSI.toFixed(1)} (neutral-bearish zone)`); }
      else if (isSell && lastRSI > 55) { score += 5; reasons.push(`RSI ${lastRSI.toFixed(1)} (overbought — strong sell)`); }
      else if (isSell && lastRSI > 45) { score += 3; reasons.push(`RSI ${lastRSI.toFixed(1)} (neutral-bullish zone)`); }
    }

    // MACD bonus
    if (!isNaN(hist) && !isNaN(hPrev)) {
      if (isSell && hist < 0 && hist < hPrev) { score += 4; reasons.push("MACD histogram falling"); }
      if (!isSell && hist > 0 && hist > hPrev) { score += 4; reasons.push("MACD histogram rising"); }
    }

    // R:R bonus
    if (rr >= 5)      { score += 8; reasons.push(`🔥 Exceptional R:R 1:${rr}`); }
    else if (rr >= 3) { score += 4; reasons.push(`💎 Strong R:R 1:${rr}`); }
    else              { score += 1; reasons.push(`✅ R:R 1:${rr}`); }

    if (tpFromSR) { score += 3; reasons.push("TP at confirmed S/R level"); }

    // Volume
    const vAvg = avgVol(candles, 20);
    if (candles[last].volume > vAvg * 1.3) { score += 2; reasons.push(`Volume ${(candles[last].volume/vAvg).toFixed(1)}× avg`); }

    return {
      id:         makeId(),
      pair, timeframe,
      type:       isSell ? "SHORT" : "LONG",
      tier,
      confidence: Math.min(score, 100),
      reasons,
      entry:      close,
      stopLoss:   parseFloat(sl.toFixed(8)),
      takeProfit: parseFloat(tp.toFixed(8)),
      riskReward: rr,
      timestamp:  Date.now(),
      candleTime: candles[last].time,
      indicators: {
        rsi:       lastRSI,
        emaStack:  describeStack(ema7[last], ema21[last], ema50[last], ema100[last], ema200[last]),
        macdCross: !isNaN(hist) && !isNaN(hPrev) &&
                   (isSell ? hPrev >= 0 && hist < 0 : hPrev <= 0 && hist > 0),
        nearLevel: supportResistanceLevels.find(
          l => Math.abs(close - l.price) / close < 0.015
        ) ?? null,
      },
    };
  }

  const sell = tryBuild(true);  if (sell) signals.push(sell);
  const buy  = tryBuild(false); if (buy)  signals.push(buy);
  return signals;
}

export const calculateEMA = calcEMA;
export const calculateRSI = calcRSI;
export const calculateMACD = calcMACD;
export const calculateATR = calcATR;
export const detectSupportResistance = detectSR;
