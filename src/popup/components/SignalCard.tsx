import React, { useState } from 'react';
import browser from 'webextension-polyfill';
import type { Signal, SignalTier } from '../../shared/types';

interface Props {
  signal:     Signal;
  onClick:    () => void;
  onApplyToTV: () => void;
}

// ── Helpers ──────────────────────────────────────────────────────────────────
function fmt(p: number): string {
  if (p >= 10000) return p.toLocaleString('en-US', { maximumFractionDigits: 0 });
  if (p >= 1000)  return p.toLocaleString('en-US', { maximumFractionDigits: 2 });
  if (p >= 1)     return p.toFixed(4);
  return p.toFixed(6);
}

function age(ts: number): string {
  const d = Date.now() - ts;
  if (d < 60_000)   return 'Just now';
  if (d < 3_600_000) return `${Math.floor(d / 60_000)}m ago`;
  if (d < 86_400_000) return `${Math.floor(d / 3_600_000)}h ago`;
  return new Date(ts).toLocaleDateString();
}

function rsiColor(v: number): string {
  if (v < 25) return '#f85149';
  if (v < 33) return '#ff7b72';
  if (v < 42) return '#ffa657';
  if (v < 58) return '#7d8898';
  if (v < 67) return '#d2a8ff';
  if (v < 75) return '#a371f7';
  return '#f85149';
}

function strategyLabel(ind: Record<string, any>): { icon: string; label: string } {
  const s = (ind?.strategy ?? '').toString().toUpperCase();
  if (s.includes('30M_BEAR') || s.includes('30M'))
    return { icon: '⚡', label: '30m Pullback' };
  if (s.includes('EMA_BEAR') || (s.includes('EMA21') && s.includes('SHORT')) || (s.includes('EMA50') && s.includes('SHORT')))
    return { icon: '🐻', label: 'Bear Pullback' };
  if (s.includes('EMA_BULL') || s.includes('EMA_PULLBACK') || s.includes('EMA21') || s.includes('EMA50'))
    return { icon: '🐂', label: 'Bull Pullback' };
  if (s.includes('CANDLE_REV') || s.includes('CANDLE'))
    return { icon: '🕯️', label: 'Candle Rev' };
  if (s.includes('PATTERN') || s.includes('FLAG') || s.includes('TRIANGLE'))
    return { icon: '📐', label: 'Pattern' };
  return { icon: '🔁', label: 'RSI Confluence' };
}

// ── Component ─────────────────────────────────────────────────────────────────
const SignalCard: React.FC<Props> = ({ signal, onClick, onApplyToTV }) => {
  const isLong   = signal.type === 'LONG';
  const side     = isLong ? 'long' : 'short';
  const tier     = (signal.tier ?? 'NORMAL') as SignalTier;
  const ind      = (signal.indicators ?? {}) as Record<string, any>;
  const patterns = (ind.patterns ?? []) as string[];
  const rsi4h    = ind.rsi_4h  as number | null ?? null;
  const rsi1d    = ind.rsi_1d  as number | null ?? null;
  const mlScore  = ind.ml_score as number | undefined;
  const hasTrail = !!signal.trailActivate && signal.trailActivate > 0;
  const trailR   = signal.trailActivateR  ?? 0.5;
  const trailDistR = signal.trailDistanceR ?? 0.35;

  const rrClass  = signal.riskReward >= 3
    ? 'rr-badge--high'
    : signal.riskReward >= 2
    ? 'rr-badge--medium'
    : 'rr-badge--low';

  const strat = strategyLabel(ind);

  // Tier badge label
  const tierLabels: Record<SignalTier, string> = { GOLDEN: '🏆 Golden', SILVER: '🥈 Silver', NORMAL: '⚡ Normal' };

  return (
    <div
      className={`signal-card signal-card--${side}`}
      onClick={onClick}
      role="button"
      tabIndex={0}
      onKeyDown={e => e.key === 'Enter' && onClick()}
    >
      <div className="signal-card__inner">

        {/* ── Header ── */}
        <div className="signal-card__header">
          <div className="signal-card__left">
            <span className="signal-card__pair">
              {signal.pair.replace('USDT', '')}
            </span>
            <span className="signal-card__tf">{signal.timeframe.toUpperCase()}</span>
            <span className={`tier-badge tier-badge--${tier}`}>
              {tierLabels[tier]}
            </span>
          </div>
          <span className={`dir-pill dir-pill--${side}`}>
            {isLong ? '▲ LONG' : '▼ SHORT'}
          </span>
        </div>

        {/* ── Strategy tag ── */}
        <div className="strategy-tag">
          <span>{strat.icon}</span>
          <span>{strat.label}</span>
        </div>

        {/* ── Price grid ── */}
        <div className="signal-card__prices">
          <div className="price-cell">
            <span className="price-cell__label">Entry</span>
            <span className="price-cell__value price-cell__value--entry">${fmt(signal.entry)}</span>
          </div>
          <div className="price-cell">
            <span className="price-cell__label">Stop Loss</span>
            <span className="price-cell__value price-cell__value--sl">${fmt(signal.stopLoss)}</span>
          </div>
          <div className="price-cell">
            <span className="price-cell__label">Take Profit</span>
            <span className="price-cell__value price-cell__value--tp">${fmt(signal.takeProfit)}</span>
          </div>
        </div>

        {/* ── Stats row: RR + confidence bar + ML badge ── */}
        <div className="signal-card__stats">
          <span className={`rr-badge ${rrClass}`}>
            1:{signal.riskReward.toFixed(1)}R
          </span>

          <div className="conf-bar-wrap">
            <div className="conf-bar">
              <div
                className={`conf-bar__fill conf-bar__fill--${side}`}
                style={{ width: `${signal.confidence}%` }}
              />
            </div>
            <span className="conf-label">{signal.confidence}%</span>
          </div>

          {mlScore !== undefined && (
            <span className={`ml-badge ${mlScore >= 0.52 ? 'ml-badge--pass' : 'ml-badge--low'}`}>
              ML {mlScore.toFixed(2)}
            </span>
          )}
        </div>

        {/* ── RSI multi-TF ── */}
        {(ind.rsi !== undefined || rsi4h !== null || rsi1d !== null) && (
          <div className="signal-card__rsi">
            {ind.rsi !== undefined && ind.rsi !== null && (
              <div className="rsi-cell">
                <span className="rsi-cell__label">RSI</span>
                <span className="rsi-cell__value" style={{ color: rsiColor(ind.rsi as number) }}>
                  {(ind.rsi as number).toFixed(1)}
                </span>
              </div>
            )}
            {rsi4h !== null && (
              <div className="rsi-cell">
                <span className="rsi-cell__label">4H</span>
                <span className="rsi-cell__value" style={{ color: rsiColor(rsi4h) }}>
                  {rsi4h.toFixed(1)}
                </span>
              </div>
            )}
            {rsi1d !== null && (
              <div className="rsi-cell">
                <span className="rsi-cell__label">1D</span>
                <span className="rsi-cell__value" style={{ color: rsiColor(rsi1d) }}>
                  {rsi1d.toFixed(1)}
                </span>
              </div>
            )}
            {ind.emaStack && (
              <div className="rsi-cell" style={{ marginLeft: 'auto' }}>
                <span className="rsi-cell__label" style={{ fontSize: 9, maxWidth: 120, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {(ind.emaStack as string).replace('Full ', '')}
                </span>
              </div>
            )}
          </div>
        )}

        {/* ── Trailing stop ── */}
        {hasTrail && (
          <div className="trail-bar">
            <span className="trail-bar__label">🎯 Trail</span>
            <span className="trail-bar__text">
              Activates <strong>${fmt(signal.trailActivate!)}</strong>
              {' '}(+{trailR}R) · trails <strong>{trailDistR}R</strong>
            </span>
          </div>
        )}

        {/* ── Pattern chips ── */}
        {patterns.length > 0 && (
          <div className="pattern-chips">
            {patterns.slice(0, 4).map((p, i) => (
              <span key={i} className="pattern-chip">{p}</span>
            ))}
          </div>
        )}

        {/* ── Top reasons (max 2) ── */}
        {signal.reasons.length > 0 && (
          <div className="signal-card__reasons">
            {signal.reasons.slice(1, 3).map((r, i) => (
              <span key={i} className="reason-tag">{r}</span>
            ))}
          </div>
        )}

        {/* ── Footer ── */}
        <div className="signal-card__footer">
          <span className="signal-card__time">{age(signal.timestamp)}</span>
          <div className="signal-card__actions">
            <button
              className="btn-tv"
              onClick={e => {
                e.stopPropagation();
                // Open TradingView and draw Entry/SL/TP horizontal lines
                browser.runtime.sendMessage({ type: 'APPLY_TO_TV', signal, drawMode: 'lines' });
              }}
              title={`Open on TradingView — draws Entry, SL & TP lines`}
              aria-label="Open chart on TradingView"
            >
              📊 Chart
            </button>
            <button
              className="btn-tv"
              onClick={e => { e.stopPropagation(); onApplyToTV(); }}
              title={`Draw ${signal.type} position zone on TradingView`}
              aria-label="Apply to TradingView"
              style={{ fontSize: 11, padding: '5px 8px' }}
            >
              📈 Zone
            </button>
            {/* Our own Signal Chart */}
            <button
              className="btn-tv"
              onClick={e => {
                e.stopPropagation();
                window.open('http://localhost:8732/chart', '_blank', 'noopener,noreferrer');
              }}
              title="Open our Signal Chart with entry/SL/TP lines on separate page"
              aria-label="Open Signal Chart"
              style={{ fontSize: 11, padding: '5px 8px', background: 'rgba(52,211,153,0.15)', borderColor: 'rgba(52,211,153,0.4)' }}
            >
              🚀 ChartPro
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};

export default SignalCard;
