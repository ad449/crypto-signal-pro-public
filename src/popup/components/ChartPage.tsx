/**
 * ChartPage.tsx — Full-page chart view (opens in a browser tab)
 *
 * Gets the signal ID from the URL hash (#signalId=xxx), fetches full
 * candle + indicator data via GET_SIGNAL_DETAIL, and renders a full-screen
 * lightweight-charts chart with:
 *   • Candlesticks
 *   • EMA7 (white), EMA21 (orange), EMA50 (blue), EMA200 (purple)
 *   • RSI panel (sub-chart below)
 *   • MACD histogram (sub-chart)
 *   • Entry (blue dotted), SL (red dashed), TP (green dashed) price lines
 *   • Trail activate level (yellow dashed) if present
 *   • Support/Resistance dashed lines (top 8 strongest)
 *   • Trend lines
 *   • Signal entry arrow marker
 *   • Right sidebar: signal info, price levels, reasons, indicators
 */

import React, { useEffect, useRef, useState, useCallback } from 'react';
import browser from 'webextension-polyfill';
import {
  createChart,
  CrosshairMode,
  LineStyle,
  ColorType,
} from 'lightweight-charts';
import type {
  IChartApi,
  ISeriesApi,
  CandlestickData,
  LineData,
  HistogramData,
  SeriesMarker,
  Time,
  DeepPartial,
  ChartOptions,
} from 'lightweight-charts';
import type { Signal, OHLCV, IndicatorResult } from '../../shared/types';

// ── Colour palette ────────────────────────────────────────────────────────────
const C = {
  bg:         '#0d1117',
  surface:    '#161b22',
  surface2:   '#21262d',
  border:     '#30363d',
  border2:    '#484f58',
  text:       '#e6edf3',
  text2:      '#8b949e',
  text3:      '#6e7681',
  up:         '#26a69a',
  down:       '#ef5350',
  ema7:       'rgba(255,255,255,0.55)',
  ema21:      '#ff9800',
  ema50:      '#2196f3',
  ema200:     '#9c27b0',
  entry:      '#58a6ff',
  sl:         '#ef5350',
  tp:         '#26a69a',
  trail:      '#d29922',
  support:    'rgba(38,166,154,0.7)',
  resistance: 'rgba(239,83,80,0.7)',
  trendUp:    '#2196f3',
  trendDown:  '#ff5722',
  macdPos:    '#26a69a',
  macdNeg:    '#ef5350',
  rsiLine:    '#e6c42a',
  rsiOB:      'rgba(239,83,80,0.15)',
  rsiOS:      'rgba(38,166,154,0.15)',
} as const;

function fmtPrice(p: number): string {
  if (!p) return '—';
  if (p >= 10000) return p.toLocaleString('en-US', { maximumFractionDigits: 0 });
  if (p >= 1000)  return p.toLocaleString('en-US', { maximumFractionDigits: 2 });
  if (p >= 1)     return p.toFixed(4);
  return p.toFixed(6);
}

function fmtAge(ts: number): string {
  const d = Date.now() - ts;
  if (d < 60_000)    return 'Just now';
  if (d < 3_600_000) return `${Math.floor(d / 60_000)}m ago`;
  if (d < 86_400_000)return `${Math.floor(d / 3_600_000)}h ago`;
  return new Date(ts).toLocaleDateString();
}

// ── Helpers ───────────────────────────────────────────────────────────────────
function getSignalIdFromUrl(): string | null {
  const hash = window.location.hash.slice(1);
  const params = new URLSearchParams(hash);
  return params.get('signalId');
}

function getCandleParamsFromUrl(): {
  pair: string; tf: string; type: string;
  entry: number; sl: number; tp: number;
  confidence: number; strategy: string; trail?: number;
} | null {
  const hash = window.location.hash.slice(1);
  const params = new URLSearchParams(hash);
  const pair = params.get('pair');
  const tf   = params.get('tf');
  if (!pair || !tf) return null;
  return {
    pair,
    tf,
    type:       params.get('type')       ?? 'LONG',
    entry:      parseFloat(params.get('entry')      ?? '0'),
    sl:         parseFloat(params.get('sl')         ?? '0'),
    tp:         parseFloat(params.get('tp')         ?? '0'),
    confidence: parseInt(  params.get('confidence') ?? '0', 10),
    strategy:   params.get('strategy')   ?? '',
    trail:      params.get('trail') ? parseFloat(params.get('trail')!) : undefined,
  };
}

// ── Component ─────────────────────────────────────────────────────────────────
const ChartPage: React.FC = () => {
  const mainRef  = useRef<HTMLDivElement>(null);
  const rsiRef   = useRef<HTMLDivElement>(null);
  const macdRef  = useRef<HTMLDivElement>(null);

  const mainChart  = useRef<IChartApi | null>(null);
  const rsiChart   = useRef<IChartApi | null>(null);
  const macdChart  = useRef<IChartApi | null>(null);

  const [signal,   setSignal]   = useState<Signal | null>(null);
  const [loading,  setLoading]  = useState(true);
  const [error,    setError]    = useState<string | null>(null);
  const [sideOpen, setSideOpen] = useState(true);
  const [candles,  setCandles]  = useState<OHLCV[]>([]);
  const [candleParams, setCandleParams] = useState<{
    pair: string; tf: string; type: string;
    entry: number; sl: number; tp: number;
    confidence: number; strategy: string; trail?: number;
  } | null>(null);

  // ── Load data ───────────────────────────────────────────────────────────────
  useEffect(() => {
    const signalId    = getSignalIdFromUrl();
    const candleP     = getCandleParamsFromUrl();

    if (candleP) {
      // ── Params mode: fetch candles directly from Python engine ──────────
      setCandleParams(candleP);
      (async () => {
        try {
          const url = `http://localhost:8732/candles?pair=${encodeURIComponent(candleP.pair)}&tf=${encodeURIComponent(candleP.tf)}&limit=150`;
          console.log('[ChartPage] Fetching candles from:', url);
          const resp = await fetch(url, { signal: AbortSignal.timeout(6000) });
          console.log('[ChartPage] Response status:', resp.status);
          if (!resp.ok) throw new Error(`Engine returned ${resp.status}`);
          const data = await resp.json() as { candles: Array<{ time: number; open: number; high: number; low: number; close: number; volume: number }> };
          console.log('[ChartPage] Candles received:', data.candles?.length, 'first:', data.candles?.[0]);
          if (!data.candles?.length) throw new Error('No candle data available for this pair/timeframe. The engine may still be warming up.');
          setCandles(data.candles as unknown as OHLCV[]);
          setLoading(false);
        } catch (e) {
          console.error('[ChartPage] Fetch error:', e);
          setError(e instanceof Error ? e.message : 'Failed to load candle data');
          setLoading(false);
        }
      })();
      return;
    }

    if (!signalId) {
      setError('No signal ID in URL. Open this page from a signal card.');
      setLoading(false);
      return;
    }

    (async () => {
      try {
        const resp = await browser.runtime.sendMessage({
          type: 'GET_SIGNAL_DETAIL',
          signalId,
        }) as { signal: Signal; candles: OHLCV[]; indicators: IndicatorResult } | null;

        if (!resp?.signal) throw new Error('Signal not found — it may have been cleared.');

        setSignal(resp.signal);
        setCandles(resp.candles ?? []);
        renderCharts(resp.signal, resp.candles ?? [], resp.indicators);
        setLoading(false);
      } catch (e) {
        setError(e instanceof Error ? e.message : 'Failed to load signal data');
        setLoading(false);
      }
    })();
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // ── Render charts ───────────────────────────────────────────────────────────
  const renderCharts = useCallback((
    sig: Signal,
    cands: OHLCV[],
    ind: IndicatorResult | null,
  ) => {
    if (!mainRef.current || !cands.length) return;

    // Destroy old charts
    mainChart.current?.remove();  mainChart.current  = null;
    rsiChart.current?.remove();   rsiChart.current   = null;
    macdChart.current?.remove();  macdChart.current  = null;

    const baseOpts: DeepPartial<ChartOptions> = {
      layout: { background: { type: ColorType.Solid, color: C.bg }, textColor: C.text },
      grid:   { vertLines: { color: C.border }, horzLines: { color: C.border } },
      rightPriceScale: { borderColor: C.border2 },
      timeScale: { borderColor: C.border2, timeVisible: true, secondsVisible: false },
      crosshair: { mode: CrosshairMode.Normal },
    };

    // ── MAIN chart ─────────────────────────────────────────────────────────
    const main = createChart(mainRef.current, {
      ...baseOpts,
      width:  mainRef.current.clientWidth,
      height: mainRef.current.clientHeight,
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: { color: C.border2, labelBackgroundColor: C.surface2 },
        horzLine: { color: C.border2, labelBackgroundColor: C.surface2 },
      },
    });
    mainChart.current = main;

    // Candlesticks
    const candle = main.addCandlestickSeries({
      upColor:      C.up,   downColor:      C.down,
      borderVisible: false,
      wickUpColor:  C.up,   wickDownColor:  C.down,
    });
    const candleData: CandlestickData[] = cands.map(c => ({
      time:  c.time as Time,
      open:  c.open,  high: c.high,
      low:   c.low,   close: c.close,
    }));
    candle.setData(candleData);

    // EMAs
    type EMAKey = 'ema7'|'ema21'|'ema50'|'ema200';
    const emas: Array<{ key: EMAKey; color: string; width: number }> = [
      { key: 'ema200', color: C.ema200, width: 1 },
      { key: 'ema50',  color: C.ema50,  width: 1 },
      { key: 'ema21',  color: C.ema21,  width: 1 },
      { key: 'ema7',   color: C.ema7,   width: 1 },
    ];
    for (const { key, color, width } of emas) {
      const arr = ind?.[key];
      if (!arr?.length) continue;
      const s = main.addLineSeries({
        color, lineWidth: width as 1,
        priceLineVisible: false, lastValueVisible: false,
        crosshairMarkerVisible: false,
      });
      const data: LineData[] = cands
        .map((c, i) => ({ time: c.time as Time, value: arr[i] }))
        .filter(d => Number.isFinite(d.value) && d.value > 0);
      s.setData(data);
    }

    // Support & Resistance
    const srLevels = (ind?.supportResistanceLevels ?? [])
      .sort((a, b) => b.strength - a.strength)
      .slice(0, 8);
    for (const lvl of srLevels) {
      const s = main.addLineSeries({
        color: lvl.type === 'support' ? C.support : C.resistance,
        lineWidth: 1, lineStyle: LineStyle.Dashed,
        priceLineVisible: false, lastValueVisible: false,
        crosshairMarkerVisible: false,
      });
      s.setData([
        { time: cands[0].time as Time,            value: lvl.price },
        { time: cands[cands.length-1].time as Time, value: lvl.price },
      ]);
    }

    // Trend lines
    for (const tl of (ind?.trendLines ?? [])) {
      const start = cands[tl.startIndex];
      const end   = cands[tl.endIndex];
      if (!start || !end) continue;
      const s = main.addLineSeries({
        color: tl.type === 'uptrend' ? C.trendUp : C.trendDown,
        lineWidth: 2, lineStyle: LineStyle.Solid,
        priceLineVisible: false, lastValueVisible: false,
        crosshairMarkerVisible: false,
      });
      s.setData([
        { time: start.time as Time, value: tl.slope * tl.startIndex + tl.intercept },
        { time: end.time   as Time, value: tl.slope * tl.endIndex   + tl.intercept },
      ]);
    }

    // ── Price lines (Entry / SL / TP / Trail) ─────────────────────────────
    candle.createPriceLine({
      price: sig.entry, color: C.entry, lineWidth: 2,
      lineStyle: LineStyle.Dotted, axisLabelVisible: true,
      title: `● ENTRY $${fmtPrice(sig.entry)}`,
    });
    candle.createPriceLine({
      price: sig.stopLoss, color: C.sl, lineWidth: 2,
      lineStyle: LineStyle.Dashed, axisLabelVisible: true,
      title: `✕ SL $${fmtPrice(sig.stopLoss)}`,
    });
    candle.createPriceLine({
      price: sig.takeProfit, color: C.tp, lineWidth: 2,
      lineStyle: LineStyle.Dashed, axisLabelVisible: true,
      title: `✓ TP $${fmtPrice(sig.takeProfit)}`,
    });
    if (sig.trailActivate && sig.trailActivate > 0) {
      candle.createPriceLine({
        price: sig.trailActivate, color: C.trail, lineWidth: 1,
        lineStyle: LineStyle.LargeDashed, axisLabelVisible: true,
        title: `▶ TRAIL $${fmtPrice(sig.trailActivate)}`,
      });
    }

    // ── Signal entry arrow marker ────────────────────────────────────────
    const markerCandle = cands.find(c => c.time === sig.candleTime)
      ?? cands[cands.length - 1];
    const markers: SeriesMarker<Time>[] = [{
      time:     markerCandle.time as Time,
      position: sig.type === 'LONG' ? 'belowBar' : 'aboveBar',
      color:    sig.type === 'LONG' ? C.up : C.down,
      shape:    sig.type === 'LONG' ? 'arrowUp' : 'arrowDown',
      text:     `${sig.type} ${sig.confidence}%`,
      size:     2,
    }];
    candle.setMarkers(markers);

    // ── RSI sub-chart ──────────────────────────────────────────────────────
    if (rsiRef.current && ind?.rsi?.length) {
      const rsiC = createChart(rsiRef.current, {
        ...baseOpts,
        width:  rsiRef.current.clientWidth,
        height: rsiRef.current.clientHeight,
        timeScale: { ...baseOpts.timeScale, visible: false },
        rightPriceScale: { ...baseOpts.rightPriceScale, scaleMargins: { top: 0.1, bottom: 0.1 } },
      });
      rsiChart.current = rsiC;
      const rsiSeries = rsiC.addLineSeries({
        color: C.rsiLine, lineWidth: 1,
        priceLineVisible: false, lastValueVisible: true,
        crosshairMarkerVisible: true,
      });
      const rsiData: LineData[] = cands
        .map((c, i) => ({ time: c.time as Time, value: ind.rsi[i] }))
        .filter(d => Number.isFinite(d.value));
      rsiSeries.setData(rsiData);

      // OB/OS reference lines
      for (const level of [30, 50, 70]) {
        rsiSeries.createPriceLine({
          price: level, color: level === 50 ? C.border2 : (level === 70 ? C.sl : C.tp),
          lineWidth: 1, lineStyle: LineStyle.Dashed,
          axisLabelVisible: true, title: level === 50 ? '' : level === 70 ? 'OB' : 'OS',
        });
      }

      // Sync crosshair
      main.subscribeCrosshairMove(p => {
        if (p.time) rsiC.setCrosshairPosition(
          ind.rsi[cands.findIndex(c => c.time === p.time)] ?? 50,
          p.time, rsiSeries
        );
      });
    }

    // ── MACD sub-chart ─────────────────────────────────────────────────────
    if (macdRef.current && ind?.macd?.histogram?.length) {
      const macdC = createChart(macdRef.current, {
        ...baseOpts,
        width:  macdRef.current.clientWidth,
        height: macdRef.current.clientHeight,
        timeScale: { ...baseOpts.timeScale, visible: true },
        rightPriceScale: { ...baseOpts.rightPriceScale, scaleMargins: { top: 0.2, bottom: 0.2 } },
      });
      macdChart.current = macdC;

      // Histogram bars
      const histSeries = macdC.addHistogramSeries({
        priceLineVisible: false, lastValueVisible: false,
      });
      const histData: HistogramData[] = cands
        .map((c, i) => ({
          time:  c.time as Time,
          value: ind.macd.histogram[i] ?? 0,
          color: (ind.macd.histogram[i] ?? 0) >= 0 ? C.macdPos : C.macdNeg,
        }))
        .filter(d => Number.isFinite(d.value));
      histSeries.setData(histData);

      // MACD line
      const macdLineSeries = macdC.addLineSeries({
        color: '#2196f3', lineWidth: 1,
        priceLineVisible: false, lastValueVisible: false,
        crosshairMarkerVisible: false,
      });
      macdLineSeries.setData(
        cands.map((c, i) => ({ time: c.time as Time, value: ind.macd.macd[i] ?? 0 }))
          .filter(d => Number.isFinite(d.value))
      );

      // Signal line
      const sigLineSeries = macdC.addLineSeries({
        color: '#ff9800', lineWidth: 1,
        priceLineVisible: false, lastValueVisible: false,
        crosshairMarkerVisible: false,
      });
      sigLineSeries.setData(
        cands.map((c, i) => ({ time: c.time as Time, value: ind.macd.signal[i] ?? 0 }))
          .filter(d => Number.isFinite(d.value))
      );

      main.subscribeCrosshairMove(p => {
        if (p.time) macdC.setCrosshairPosition(
          ind.macd.histogram[cands.findIndex(c => c.time === p.time)] ?? 0,
          p.time, histSeries
        );
      });
    }

    // ── Sync time scales ────────────────────────────────────────────────────
    const syncScale = (source: IChartApi, targets: (IChartApi | null)[]) => {
      source.timeScale().subscribeVisibleLogicalRangeChange(r => {
        if (!r) return;
        targets.forEach(t => t?.timeScale().setVisibleLogicalRange(r));
      });
    };
    syncScale(main, [rsiChart.current, macdChart.current]);

    // ── Fit to last ~150 candles ────────────────────────────────────────────
    const vis = cands.slice(-150);
    if (vis.length >= 2) {
      main.timeScale().setVisibleRange({
        from: vis[0].time as Time,
        to:   vis[vis.length - 1].time as Time,
      });
    }

    // ── Resize observer (handles window resize + sidebar toggle) ───────────
    const obs = new ResizeObserver(() => {
      [
        { ref: mainRef,  chart: mainChart  },
        { ref: rsiRef,   chart: rsiChart   },
        { ref: macdRef,  chart: macdChart  },
      ].forEach(({ ref, chart }) => {
        if (ref.current && chart.current) {
          chart.current.applyOptions({
            width:  ref.current.clientWidth,
            height: ref.current.clientHeight,
          });
        }
      });
    });
    if (mainRef.current)  obs.observe(mainRef.current);
    if (rsiRef.current)   obs.observe(rsiRef.current);
    if (macdRef.current)  obs.observe(macdRef.current);
  }, []);

  // ── Cleanup ─────────────────────────────────────────────────────────────────
  useEffect(() => {
    return () => {
      mainChart.current?.remove();
      rsiChart.current?.remove();
      macdChart.current?.remove();
    };
  }, []);

  // ── Sidebar re-render trigger after toggle ──────────────────────────────────
  useEffect(() => {
    setTimeout(() => {
      [
        { ref: mainRef,  chart: mainChart  },
        { ref: rsiRef,   chart: rsiChart   },
        { ref: macdRef,  chart: macdChart  },
      ].forEach(({ ref, chart }) => {
        if (ref.current && chart.current) {
          chart.current.applyOptions({
            width:  ref.current.clientWidth,
            height: ref.current.clientHeight,
          });
        }
      });
    }, 310);  // after CSS transition
  }, [sideOpen]);

  // ── renderCandleParamChart — params-based mode (no indicator sub-charts) ───
  const renderCandleParamChart = useCallback((
    params: { pair: string; tf: string; type: string; entry: number; sl: number; tp: number; confidence: number; strategy: string; trail?: number },
    cands: Array<{ time: number; open: number; high: number; low: number; close: number; volume: number }>,
  ) => {
    if (!mainRef.current || !cands.length) return;

    mainChart.current?.remove();
    mainChart.current = null;
    rsiChart.current?.remove();
    rsiChart.current = null;
    macdChart.current?.remove();
    macdChart.current = null;

    // Ensure the container has real pixel dimensions.
    // If clientHeight is 0 (layout not complete), fall back to window height.
    const containerW = mainRef.current.clientWidth  || window.innerWidth;
    const containerH = mainRef.current.clientHeight || (window.innerHeight - 100);

    const baseOpts: DeepPartial<ChartOptions> = {
      layout:  { background: { type: ColorType.Solid, color: C.bg }, textColor: C.text },
      grid:    { vertLines: { color: C.border }, horzLines: { color: C.border } },
      rightPriceScale: { borderColor: C.border2 },
      timeScale: { borderColor: C.border2, timeVisible: true, secondsVisible: false },
      crosshair: { mode: CrosshairMode.Normal },
    };

    const main = createChart(mainRef.current, {
      ...baseOpts,
      width:  containerW,
      height: containerH,
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: { color: C.border2, labelBackgroundColor: C.surface2 },
        horzLine: { color: C.border2, labelBackgroundColor: C.surface2 },
      },
    });
    mainChart.current = main;

    const candleSeries = main.addCandlestickSeries({
      upColor: C.up, downColor: C.down,
      borderVisible: false,
      wickUpColor: C.up, wickDownColor: C.down,
    });

    const candleData: CandlestickData[] = cands.map(c => ({
      time:  c.time as Time,
      open:  c.open,
      high:  c.high,
      low:   c.low,
      close: c.close,
    }));
    candleSeries.setData(candleData);

    // Entry price line — blue dotted
    if (params.entry > 0) {
      candleSeries.createPriceLine({
        price: params.entry, color: C.entry, lineWidth: 2,
        lineStyle: LineStyle.Dotted, axisLabelVisible: true,
        title: `Entry $${fmtPrice(params.entry)}`,
      });
    }
    // SL price line — red dashed
    if (params.sl > 0) {
      candleSeries.createPriceLine({
        price: params.sl, color: C.sl, lineWidth: 2,
        lineStyle: LineStyle.Dashed, axisLabelVisible: true,
        title: `SL $${fmtPrice(params.sl)}`,
      });
    }
    // TP price line — green dashed
    if (params.tp > 0) {
      candleSeries.createPriceLine({
        price: params.tp, color: C.tp, lineWidth: 2,
        lineStyle: LineStyle.Dashed, axisLabelVisible: true,
        title: `TP $${fmtPrice(params.tp)}`,
      });
    }
    // Trail activate line — yellow dashed
    if (params.trail && params.trail > 0) {
      candleSeries.createPriceLine({
        price: params.trail, color: C.trail, lineWidth: 1,
        lineStyle: LineStyle.LargeDashed, axisLabelVisible: true,
        title: `Trail $${fmtPrice(params.trail)}`,
      });
    }

    // Set visible range to last 100 candles
    const vis = cands.slice(-100);
    if (vis.length >= 2) {
      main.timeScale().setVisibleRange({
        from: vis[0].time as Time,
        to:   vis[vis.length - 1].time as Time,
      });
    }

    const obs = new ResizeObserver(() => {
      if (mainRef.current && mainChart.current) {
        mainChart.current.applyOptions({
          width:  mainRef.current.clientWidth,
          height: mainRef.current.clientHeight,
        });
      }
    });
    if (mainRef.current) obs.observe(mainRef.current);
  }, []);

  // ── Render params-mode chart once candles + DOM are ready ───────────────────
  useEffect(() => {
    if (!candleParams || !candles.length) return;
    console.log('[ChartPage] Render effect triggered, candles:', candles.length, 'mainRef.clientHeight:', mainRef.current?.clientHeight);
    const tryRender = () => {
      console.log('[ChartPage] tryRender, clientHeight:', mainRef.current?.clientHeight);
      if (mainRef.current && mainRef.current.clientHeight > 0) {
        renderCandleParamChart(candleParams as any, candles as any);
      } else {
        requestAnimationFrame(() => {
          requestAnimationFrame(() => {
            console.log('[ChartPage] rAF retry, clientHeight:', mainRef.current?.clientHeight);
            renderCandleParamChart(candleParams as any, candles as any);
          });
        });
      }
    };
    requestAnimationFrame(tryRender);
  }, [candles, candleParams, renderCandleParamChart]);

  const isLong = signal?.type === 'LONG';
  const slPct  = signal
    ? Math.abs(signal.entry - signal.stopLoss) / signal.entry * 100
    : 0;

  // ── Last RSI value for sidebar ──────────────────────────────────────────────
  const liveRSI = (signal?.indicators as any)?.rsi ?? null;

  return (
    <div style={{
      display: 'flex', flexDirection: 'column', width: '100vw', height: '100vh',
      background: C.bg, color: C.text, overflow: 'hidden',
    }}>

      {/* ── NAVBAR ────────────────────────────────────────────────────────── */}
      <div style={{
        height: 52, flexShrink: 0,
        display: 'flex', alignItems: 'center', gap: 12, padding: '0 16px',
        background: C.surface, borderBottom: `1px solid ${C.border}`,
        position: 'relative',
      }}>
        {/* Logo */}
        <span style={{ fontSize: 18 }}>📡</span>
        <span style={{ fontWeight: 800, fontSize: 14, color: C.text }}>Crypto Signal Pro</span>

        {/* Signal badge */}
        {signal && (
          <>
            <span style={{ color: C.border2, fontSize: 16 }}>›</span>
            <span style={{ fontWeight: 800, fontSize: 15 }}>
              {signal.pair.replace('USDT', '')}<span style={{ color: C.text3, fontWeight: 400 }}>/USDT</span>
            </span>
            <span style={{
              padding: '3px 10px', borderRadius: 6, fontSize: 12, fontWeight: 800,
              background: isLong ? 'rgba(38,166,154,0.15)' : 'rgba(239,83,80,0.15)',
              color: isLong ? C.up : C.down,
            }}>
              {isLong ? '▲' : '▼'} {signal.type}
            </span>
            <span style={{
              padding: '2px 8px', borderRadius: 5, fontSize: 11, fontWeight: 700,
              background: C.surface2, color: C.text2,
            }}>
              {signal.timeframe.toUpperCase()}
            </span>
            <span style={{
              padding: '2px 8px', borderRadius: 5, fontSize: 11, fontWeight: 700,
              background: 'rgba(88,166,255,0.12)', color: '#58a6ff',
            }}>
              {signal.confidence}% conf
            </span>
          </>
        )}

        {!signal && candleParams && (
          <>
            <span style={{color: C.border2, fontSize: 16}}>›</span>
            <span style={{fontWeight: 800, fontSize: 15}}>
              {candleParams.pair.replace('USDT', '')}<span style={{color: C.text3, fontWeight: 400}}>/USDT</span>
            </span>
            <span style={{padding: '3px 10px', borderRadius: 6, fontSize: 12, fontWeight: 800,
              background: candleParams.type === 'LONG' ? 'rgba(38,166,154,0.15)' : 'rgba(239,83,80,0.15)',
              color: candleParams.type === 'LONG' ? C.up : C.down,}}>
              {candleParams.type === 'LONG' ? '▲' : '▼'} {candleParams.type}
            </span>
            <span style={{padding: '2px 8px', borderRadius: 5, fontSize: 11, fontWeight: 700,
              background: C.surface2, color: C.text2,}}>
              {candleParams.tf.toUpperCase()}
            </span>
            <span style={{padding: '2px 8px', borderRadius: 5, fontSize: 11, fontWeight: 700,
              background: 'rgba(88,166,255,0.12)', color: '#58a6ff',}}>
              {candleParams.confidence}% conf
            </span>
            {candleParams.strategy && (
              <span style={{padding: '2px 8px', borderRadius: 5, fontSize: 11, fontWeight: 700,
                background: C.surface2, color: C.text3,}}>
                {candleParams.strategy.replace(/_/g, ' ')}
              </span>
            )}
          </>
        )}

        {/* Right side */}
        <div style={{ marginLeft: 'auto', display: 'flex', gap: 8, alignItems: 'center' }}>
          {/* Legend pills */}
          {[
            { color: C.ema7,   label: 'EMA7'  },
            { color: C.ema21,  label: 'EMA21' },
            { color: C.ema50,  label: 'EMA50' },
            { color: C.ema200, label: 'EMA200' },
          ].map(({ color, label }) => (
            <span key={label} style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 11, color: C.text3 }}>
              <span style={{ width: 22, height: 2, background: color, borderRadius: 1, display: 'inline-block' }} />
              {label}
            </span>
          ))}

          <button
            onClick={() => setSideOpen(v => !v)}
            style={{
              padding: '5px 12px', borderRadius: 6, border: `1px solid ${C.border}`,
              background: C.surface2, color: C.text2, cursor: 'pointer',
              fontSize: 12, fontWeight: 600,
            }}
          >
            {sideOpen ? '→ Hide' : '← Info'}
          </button>

          <button
            onClick={() => window.close()}
            style={{
              padding: '5px 12px', borderRadius: 6, border: `1px solid ${C.border}`,
              background: C.surface2, color: C.text2, cursor: 'pointer',
              fontSize: 12, fontWeight: 600,
            }}
          >
            ✕ Close
          </button>
        </div>
      </div>

      {/* ── BODY (charts + sidebar) ─────────────────────────────────────── */}
      <div style={{ flex: 1, display: 'flex', minHeight: 0 }}>

        {/* Chart column */}
        <div style={{
          flex: 1, display: 'flex', flexDirection: 'column', minWidth: 0,
          position: 'relative',
          transition: 'flex .3s ease',
        }}>

          {/* Loading overlay — absolute so chart divs keep their height */}
          {loading && (
            <div style={{
              position: 'absolute', inset: 0, zIndex: 10,
              display: 'flex', alignItems: 'center', justifyContent: 'center',
              flexDirection: 'column', gap: 14, color: C.text2,
              background: C.bg,
            }}>
              <div style={{
                width: 36, height: 36, borderRadius: '50%',
                border: `3px solid ${C.border}`, borderTopColor: '#58a6ff',
                animation: 'spin .8s linear infinite',
              }} />
              <span style={{ fontSize: 14 }}>Loading chart data…</span>
            </div>
          )}

          {error && (
            <div style={{
              flex: 1, display: 'flex', alignItems: 'center', justifyContent: 'center',
              flexDirection: 'column', gap: 12, color: C.text2,
            }}>
              <span style={{ fontSize: 48 }}>📉</span>
              <span style={{ fontSize: 15, fontWeight: 700, color: '#ef5350' }}>Chart Error</span>
              <span style={{ fontSize: 13, color: C.text3, textAlign: 'center', maxWidth: 380 }}>{error}</span>
            </div>
          )}

          {/* Main chart — takes remaining space, explicit minHeight so flex doesn't collapse */}
          <div ref={mainRef} style={{ flex: '65 1 0', minHeight: 200, position: 'relative' }} />

          {/* Divider */}
          <div style={{ height: 1, background: C.border, flexShrink: 0 }} />

          {/* RSI panel — 17% */}
          <div style={{ flex: '17 1 0', minHeight: 0, position: 'relative' }}>
            <span style={{
              position: 'absolute', left: 8, top: 4,
              fontSize: 10, color: C.text3, fontWeight: 700,
              letterSpacing: '.6px', zIndex: 1, pointerEvents: 'none',
            }}>RSI(14)</span>
            <div ref={rsiRef} style={{ width: '100%', height: '100%' }} />
          </div>

          {/* Divider */}
          <div style={{ height: 1, background: C.border, flexShrink: 0 }} />

          {/* MACD panel — 18% */}
          <div style={{ flex: '18 1 0', minHeight: 0, position: 'relative' }}>
            <span style={{
              position: 'absolute', left: 8, top: 4,
              fontSize: 10, color: C.text3, fontWeight: 700,
              letterSpacing: '.6px', zIndex: 1, pointerEvents: 'none',
            }}>MACD(12,26,9)</span>
            <div ref={macdRef} style={{ width: '100%', height: '100%' }} />
          </div>
        </div>

        {/* ── SIDEBAR ────────────────────────────────────────────────────── */}
        {sideOpen && signal && (
          <div style={{
            width: 280, flexShrink: 0, overflowY: 'auto',
            background: C.surface, borderLeft: `1px solid ${C.border}`,
            display: 'flex', flexDirection: 'column', gap: 0,
            transition: 'width .3s ease',
          }}>

            {/* Signal header */}
            <div style={{
              padding: '16px 18px',
              borderBottom: `1px solid ${C.border}`,
              background: isLong ? 'rgba(38,166,154,0.06)' : 'rgba(239,83,80,0.06)',
            }}>
              <div style={{ fontSize: 22, fontWeight: 900, marginBottom: 4 }}>
                {signal.pair.replace('USDT', '')}
                <span style={{ fontSize: 13, color: C.text3, fontWeight: 400 }}>/USDT</span>
              </div>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                <span style={{
                  padding: '4px 12px', borderRadius: 6, fontSize: 13, fontWeight: 800,
                  background: isLong ? 'rgba(38,166,154,.2)' : 'rgba(239,83,80,.2)',
                  color: isLong ? C.up : C.down,
                }}>
                  {isLong ? '▲ LONG' : '▼ SHORT'}
                </span>
                <span style={{
                  padding: '3px 10px', borderRadius: 6, fontSize: 12, fontWeight: 700,
                  background: C.surface2, color: C.text2,
                }}>
                  {signal.timeframe.toUpperCase()}
                </span>
                <span style={{
                  fontSize: 11, color: signal.tier === 'GOLDEN' ? '#ffd700' : C.text2,
                  fontWeight: 700,
                }}>
                  {signal.tier === 'GOLDEN' ? '🏆 GOLDEN' : '🥈 SILVER'}
                </span>
              </div>
              <div style={{ fontSize: 12, color: C.text3, marginTop: 8 }}>
                {fmtAge(signal.timestamp)}
              </div>
            </div>

            {/* Price levels */}
            <div style={{ padding: '14px 18px', borderBottom: `1px solid ${C.border}` }}>
              <div style={{ fontSize: 11, color: C.text3, textTransform: 'uppercase', letterSpacing: '.7px', marginBottom: 10 }}>
                Price Levels
              </div>
              {[
                { label: '● Entry',    price: signal.entry,      color: C.entry,  sub: '' },
                { label: '✕ Stop Loss',price: signal.stopLoss,   color: C.sl,     sub: `SL ${slPct.toFixed(2)}%` },
                { label: '✓ Take Profit', price: signal.takeProfit, color: C.tp,  sub: `R:R 1:${signal.riskReward}` },
                ...(signal.trailActivate && signal.trailActivate > 0
                  ? [{ label: '▶ Trail Act.', price: signal.trailActivate, color: C.trail, sub: `+${signal.trailActivateR ?? ''}R` }]
                  : []),
              ].map(({ label, price, color, sub }) => (
                <div key={label} style={{
                  display: 'flex', justifyContent: 'space-between', alignItems: 'center',
                  padding: '8px 0', borderBottom: `1px solid ${C.border}`,
                }}>
                  <div>
                    <div style={{ fontSize: 11, color: C.text3, marginBottom: 2 }}>{label}</div>
                    {sub && <div style={{ fontSize: 10, color: C.text3 }}>{sub}</div>}
                  </div>
                  <div style={{ fontSize: 14, fontWeight: 800, color }}>${fmtPrice(price)}</div>
                </div>
              ))}

              {/* RR visual bar */}
              <div style={{ marginTop: 10 }}>
                <div style={{ fontSize: 11, color: C.text3, marginBottom: 5 }}>
                  Risk : Reward = 1 : {signal.riskReward}
                </div>
                <div style={{ height: 6, background: C.surface2, borderRadius: 3, overflow: 'hidden', display: 'flex' }}>
                  <div style={{ width: `${100 / (1 + signal.riskReward) * 100}%`, background: C.sl, borderRadius: '3px 0 0 3px' }} />
                  <div style={{ flex: 1, background: C.tp, borderRadius: '0 3px 3px 0' }} />
                </div>
                <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 10, color: C.text3, marginTop: 3 }}>
                  <span>1R risk</span>
                  <span>{signal.riskReward}R reward</span>
                </div>
              </div>
            </div>

            {/* Indicators */}
            <div style={{ padding: '14px 18px', borderBottom: `1px solid ${C.border}` }}>
              <div style={{ fontSize: 11, color: C.text3, textTransform: 'uppercase', letterSpacing: '.7px', marginBottom: 10 }}>
                Indicators
              </div>
              {[
                {
                  label: 'RSI(14)',
                  value: liveRSI !== null ? liveRSI.toFixed(1) : '—',
                  color: liveRSI !== null
                    ? (liveRSI < 30 ? C.tp : liveRSI > 70 ? C.sl : C.text)
                    : C.text2,
                  sub: liveRSI !== null
                    ? (liveRSI < 30 ? 'Oversold' : liveRSI > 70 ? 'Overbought' : 'Neutral')
                    : '',
                },
                {
                  label: 'EMA Stack',
                  value: (signal.indicators as any)?.emaStack ?? '—',
                  color: C.text2, sub: '',
                },
                {
                  label: 'Confidence',
                  value: `${signal.confidence}%`,
                  color: signal.confidence >= 85 ? C.tp : signal.confidence >= 70 ? '#d29922' : C.text,
                  sub: signal.confidence >= 85 ? 'High' : signal.confidence >= 70 ? 'Medium' : 'Low',
                },
                ...(((signal.indicators as any)?.ml_score) != null ? [{
                  label: 'ML Score',
                  value: `${(((signal.indicators as any).ml_score) * 100).toFixed(0)}%`,
                  color: ((signal.indicators as any).ml_score) >= 0.6 ? C.tp : C.text2,
                  sub: '',
                }] : []),
              ].map(({ label, value, color, sub }) => (
                <div key={label} style={{
                  display: 'flex', justifyContent: 'space-between', alignItems: 'center',
                  padding: '7px 0', borderBottom: `1px solid ${C.border}`,
                }}>
                  <div>
                    <div style={{ fontSize: 12, color: C.text2 }}>{label}</div>
                    {sub && <div style={{ fontSize: 10, color: C.text3 }}>{sub}</div>}
                  </div>
                  <div style={{ fontSize: 13, fontWeight: 700, color, textAlign: 'right', maxWidth: 140, wordBreak: 'break-word' }}>
                    {value}
                  </div>
                </div>
              ))}
            </div>

            {/* Reasons */}
            <div style={{ padding: '14px 18px', flex: 1 }}>
              <div style={{ fontSize: 11, color: C.text3, textTransform: 'uppercase', letterSpacing: '.7px', marginBottom: 10 }}>
                Signal Reasons
              </div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                {signal.reasons.map((r, i) => (
                  <div key={i} style={{
                    padding: '7px 10px', borderRadius: 7,
                    background: C.surface2, border: `1px solid ${C.border}`,
                    fontSize: 11.5, color: C.text2, lineHeight: 1.5,
                  }}>
                    {r}
                  </div>
                ))}
              </div>
            </div>
          </div>
        )}
      </div>

      <style>{`
        @keyframes spin { to { transform: rotate(360deg); } }
      `}</style>
    </div>
  );
};

export default ChartPage;
