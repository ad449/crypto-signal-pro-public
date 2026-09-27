import React, { useEffect, useRef, useState } from 'react';
import browser from 'webextension-polyfill';
import {
  createChart,
  CrosshairMode,
  LineStyle,
} from 'lightweight-charts';
import type {
  IChartApi,
  ISeriesApi,
  CandlestickData,
  LineData,
  SeriesMarker,
  Time,
} from 'lightweight-charts';
import type { Signal, OHLCV, IndicatorResult } from '../../shared/types';

interface Props {
  signal: Signal;
  onBack: () => void;
}

const CHART_COLORS = {
  bg: '#131722',
  text: '#d1d4dc',
  grid: '#1e222d',
  border: '#2a2e39',
  up: '#26a69a',
  down: '#ef5350',
  ema20: '#ff9800',
  ema50: '#2196f3',
  support: '#26a69a',
  resistance: '#ef5350',
  trendUp: '#2196f3',
  trendDown: '#ff5722',
  long: 'rgba(38, 166, 154, 0.15)',
  short: 'rgba(239, 83, 80, 0.15)',
};

const ChartView: React.FC<Props> = ({ signal, onBack }) => {
  const containerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;

    const loadAndRender = async () => {
      try {
        const resp = await browser.runtime.sendMessage({
          type: 'GET_SIGNAL_DETAIL',
          signalId: signal.id,
        });

        if (cancelled) return;
        if (!resp) throw new Error('No data available');

        const { candles, indicators } = resp as { candles: OHLCV[]; indicators: IndicatorResult };

        if (!containerRef.current || !candles.length) return;

        // Cleanup previous chart
        if (chartRef.current) { chartRef.current.remove(); chartRef.current = null; }

        const chart = createChart(containerRef.current, {
          width: containerRef.current.clientWidth,
          height: containerRef.current.clientHeight || 300,
          layout: {
            background: { color: CHART_COLORS.bg },
            textColor: CHART_COLORS.text,
          },
          grid: {
            vertLines: { color: CHART_COLORS.grid },
            horzLines: { color: CHART_COLORS.grid },
          },
          crosshair: { mode: CrosshairMode.Normal },
          rightPriceScale: { borderColor: CHART_COLORS.border },
          timeScale: {
            borderColor: CHART_COLORS.border,
            timeVisible: true,
            secondsVisible: false,
          },
        });
        chartRef.current = chart;

        // ── Candlestick series ────────────────────────────────────────────────
        const candleSeries = chart.addCandlestickSeries({
          upColor: CHART_COLORS.up,
          downColor: CHART_COLORS.down,
          borderVisible: false,
          wickUpColor: CHART_COLORS.up,
          wickDownColor: CHART_COLORS.down,
        });

        const candleData: CandlestickData[] = candles.map((c) => ({
          time: c.time as Time,
          open: c.open,
          high: c.high,
          low: c.low,
          close: c.close,
        }));
        candleSeries.setData(candleData);

        // ── EMA21 ─────────────────────────────────────────────────────────────
        if (indicators.ema21.length) {
          const ema20Series = chart.addLineSeries({
            color: CHART_COLORS.ema20,
            lineWidth: 1,
            priceLineVisible: false,
            lastValueVisible: false,
            crosshairMarkerVisible: false,
          });
          const ema20Data: LineData[] = candles
            .map((c, i) => ({ time: c.time as Time, value: indicators.ema21[i] }))
            .filter((d) => !isNaN(d.value));
          ema20Series.setData(ema20Data);
        }

        // ── EMA50 ─────────────────────────────────────────────────────────────
        if (indicators.ema50.length) {
          const ema50Series = chart.addLineSeries({
            color: CHART_COLORS.ema50,
            lineWidth: 1,
            priceLineVisible: false,
            lastValueVisible: false,
            crosshairMarkerVisible: false,
          });
          const ema50Data: LineData[] = candles
            .map((c, i) => ({ time: c.time as Time, value: indicators.ema50[i] }))
            .filter((d) => !isNaN(d.value));
          ema50Series.setData(ema50Data);
        }

        // ── Support & Resistance lines ────────────────────────────────────────
        const topLevels = indicators.supportResistanceLevels
          .sort((a, b) => b.strength - a.strength)
          .slice(0, 6);

        for (const level of topLevels) {
          const levelSeries = chart.addLineSeries({
            color: level.type === 'support' ? CHART_COLORS.support : CHART_COLORS.resistance,
            lineWidth: 1,
            lineStyle: LineStyle.Dashed,
            priceLineVisible: false,
            lastValueVisible: false,
            crosshairMarkerVisible: false,
          });
          const firstTime = candles[0].time as Time;
          const lastTime = candles[candles.length - 1].time as Time;
          levelSeries.setData([
            { time: firstTime, value: level.price },
            { time: lastTime, value: level.price },
          ]);
        }

        // ── Trend lines ───────────────────────────────────────────────────────
        for (const tl of indicators.trendLines) {
          const startCandle = candles[tl.startIndex];
          const endCandle = candles[tl.endIndex];
          if (!startCandle || !endCandle) continue;

          const tlSeries = chart.addLineSeries({
            color: tl.type === 'uptrend' ? CHART_COLORS.trendUp : CHART_COLORS.trendDown,
            lineWidth: 2,
            lineStyle: LineStyle.Solid,
            priceLineVisible: false,
            lastValueVisible: false,
            crosshairMarkerVisible: false,
          });
          tlSeries.setData([
            { time: startCandle.time as Time, value: tl.slope * tl.startIndex + tl.intercept },
            { time: endCandle.time as Time, value: tl.slope * tl.endIndex + tl.intercept },
          ]);
        }

        // ── Signal marker (entry arrow) ───────────────────────────────────────
        const triggerCandle = candles.find((c) => c.time === signal.candleTime);
        if (triggerCandle) {
          const markers: SeriesMarker<Time>[] = [
            {
              time: signal.candleTime as Time,
              position: signal.type === 'LONG' ? 'belowBar' : 'aboveBar',
              color: signal.type === 'LONG' ? CHART_COLORS.up : CHART_COLORS.down,
              shape: signal.type === 'LONG' ? 'arrowUp' : 'arrowDown',
              text: `${signal.type} ${signal.confidence}%`,
              size: 2,
            },
          ];
          candleSeries.setMarkers(markers);
        }

        // ── Stop Loss / Take Profit price lines ───────────────────────────────
        candleSeries.createPriceLine({
          price: signal.entry,
          color: '#58a6ff',
          lineWidth: 1,
          lineStyle: LineStyle.Dotted,
          axisLabelVisible: true,
          title: 'Entry',
        });
        candleSeries.createPriceLine({
          price: signal.stopLoss,
          color: CHART_COLORS.down,
          lineWidth: 1,
          lineStyle: LineStyle.Dashed,
          axisLabelVisible: true,
          title: 'SL',
        });
        candleSeries.createPriceLine({
          price: signal.takeProfit,
          color: CHART_COLORS.up,
          lineWidth: 1,
          lineStyle: LineStyle.Dashed,
          axisLabelVisible: true,
          title: 'TP',
        });

        // Fit chart to show last 100 candles
        const visibleCandles = candles.slice(-100);
        if (visibleCandles.length >= 2) {
          chart.timeScale().setVisibleRange({
            from: visibleCandles[0].time as Time,
            to: visibleCandles[visibleCandles.length - 1].time as Time,
          });
        }

        // Resize observer
        const observer = new ResizeObserver(() => {
          if (containerRef.current && chartRef.current) {
            chartRef.current.applyOptions({
              width: containerRef.current.clientWidth,
              height: containerRef.current.clientHeight,
            });
          }
        });
        if (containerRef.current) observer.observe(containerRef.current);

        setLoading(false);
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : 'Failed to load chart');
          setLoading(false);
        }
      }
    };

    loadAndRender();

    return () => {
      cancelled = true;
      if (chartRef.current) { chartRef.current.remove(); chartRef.current = null; }
    };
  }, [signal]);

  const isLong = signal.type === 'LONG';

  function formatPrice(price: number): string {
    if (price >= 1000) return price.toLocaleString('en-US', { maximumFractionDigits: 2 });
    if (price >= 1) return price.toFixed(4);
    return price.toFixed(6);
  }

  return (
    <div className="chart-view">
      {/* Back nav */}
      <div className="chart-view__back" onClick={onBack} role="button" tabIndex={0}
        onKeyDown={(e) => e.key === 'Enter' && onBack()}>
        ← Back to signals
      </div>

      {/* Signal info bar */}
      <div className="chart-view__info">
        <div className="chart-view__title">
          {signal.pair.replace('USDT', '/USDT')} · {signal.timeframe.toUpperCase()}
        </div>
        <span className={`signal-card__badge signal-card__badge--${isLong ? 'long' : 'short'}`}>
          {isLong ? '▲ LONG' : '▼ SHORT'} · {signal.confidence}%
        </span>
      </div>

      {/* Chart */}
      <div className="chart-view__container" style={{ flex: 1, minHeight: 300 }}>
        {loading && (
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', height: '100%' }}>
            <div className="loading__spinner" />
          </div>
        )}
        {error && (
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', height: '100%', color: '#ef5350', fontSize: 13, padding: 16 }}>
            {error}
          </div>
        )}
        <div ref={containerRef} style={{ width: '100%', height: '100%' }} />
      </div>

      {/* Details */}
      <div className="chart-view__details">
        <div className="chart-details__levels">
          <div className="chart-detail">
            <span className="chart-detail__label">Entry</span>
            <span className="chart-detail__value" style={{ color: '#58a6ff' }}>${formatPrice(signal.entry)}</span>
          </div>
          <div className="chart-detail">
            <span className="chart-detail__label">Stop Loss</span>
            <span className="chart-detail__value" style={{ color: '#ef5350' }}>${formatPrice(signal.stopLoss)}</span>
          </div>
          <div className="chart-detail">
            <span className="chart-detail__label">Take Profit</span>
            <span className="chart-detail__value" style={{ color: '#26a69a' }}>${formatPrice(signal.takeProfit)}</span>
          </div>
        </div>
        <div className="chart-details__reasons">
          <div className="chart-details__reasons-title">Signal Reasons</div>
          {signal.reasons.map((r, i) => (
            <div key={i} className="reason-item">{r}</div>
          ))}
        </div>
      </div>
    </div>
  );
};

export default ChartView;
