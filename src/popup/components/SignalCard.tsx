import React from 'react';
import type { Signal, SignalTier } from '../../shared/types';
import { TIER_LABELS } from '../../shared/types';

interface Props {
  signal: Signal;
  onClick: () => void;
  onApplyToTV: () => void;
}

function formatPrice(price: number): string {
  if (price >= 10000) return price.toLocaleString('en-US', { maximumFractionDigits: 0 });
  if (price >= 1000)  return price.toLocaleString('en-US', { maximumFractionDigits: 2 });
  if (price >= 1)     return price.toFixed(4);
  return price.toFixed(6);
}

function formatTime(ts: number): string {
  const diff = Date.now() - ts;
  if (diff < 60000)    return 'Just now';
  if (diff < 3600000)  return `${Math.floor(diff / 60000)}m ago`;
  if (diff < 86400000) return `${Math.floor(diff / 3600000)}h ago`;
  return new Date(ts).toLocaleDateString();
}

const TIER_COLORS: Record<SignalTier, { bg: string; border: string; text: string }> = {
  NORMAL: { bg: 'rgba(88,166,255,0.12)',  border: 'rgba(88,166,255,0.4)',  text: '#58a6ff' },
  SILVER: { bg: 'rgba(192,192,192,0.15)', border: 'rgba(192,192,192,0.5)', text: '#c0c0c0' },
  GOLDEN: { bg: 'rgba(255,215,0,0.15)',   border: 'rgba(255,215,0,0.5)',   text: '#ffd700' },
};

// ── RSI colour helper ─────────────────────────────────────────────────────────
function rsiColor(rsi: number): string {
  if (rsi < 28) return '#f85149';       // extreme oversold — red
  if (rsi < 35) return '#ff7b72';       // oversold — orange-red
  if (rsi < 45) return '#ffa657';       // mild oversold — orange
  if (rsi < 60) return '#8b949e';       // neutral — grey
  if (rsi < 68) return '#d2a8ff';       // mild overbought — light purple
  if (rsi < 75) return '#a371f7';       // overbought — purple
  return '#d73a49';                     // extreme overbought — deep red
}

const SignalCard: React.FC<Props> = ({ signal, onClick, onApplyToTV }) => {
  const isLong      = signal.type === 'LONG';
  const sideClass   = isLong ? 'long' : 'short';
  const tier        = signal.tier ?? 'NORMAL';
  const tierColors  = TIER_COLORS[tier];
  const indicators  = signal.indicators ?? {};
  const patterns    = indicators.patterns ?? [];
  const fvg         = indicators.fvg ?? null;
  const rsi4h       = indicators.rsi_4h ?? null;
  const rsi1d       = indicators.rsi_1d ?? null;

  // Trailing stop display
  const hasTrail    = !!signal.trailActivate && signal.trailActivate > 0;
  const trailR      = signal.trailActivateR ?? 0.5;
  const trailDistR  = signal.trailDistanceR ?? 0.35;

  return (
    <div
      className={`signal-card signal-card--${sideClass}`}
      onClick={onClick}
      role="button"
      tabIndex={0}
      onKeyDown={e => e.key === 'Enter' && onClick()}
    >
      {/* ── Header ── */}
      <div className="signal-card__header">
        <div style={{ display:'flex', alignItems:'center', gap:6 }}>
          <span className="signal-card__pair">{signal.pair.replace('USDT', '')}</span>
          <span className="signal-card__tf">{signal.timeframe.toUpperCase()}</span>
          <span style={{
            fontSize:10, fontWeight:700,
            padding:'2px 7px', borderRadius:4,
            background: tierColors.bg,
            border: `1px solid ${tierColors.border}`,
            color: tierColors.text,
            letterSpacing:'0.3px',
          }}>
            {TIER_LABELS[tier]}
          </span>
        </div>
        <span className={`signal-card__badge signal-card__badge--${sideClass}`}>
          {isLong ? '▲ LONG' : '▼ SHORT'}
        </span>
      </div>

      {/* ── Price levels ── */}
      <div className="signal-card__levels">
        <div className="level">
          <span className="level__label">Entry</span>
          <span className="level__value level__value--entry">${formatPrice(signal.entry)}</span>
        </div>
        <div className="level">
          <span className="level__label">Stop Loss</span>
          <span className="level__value level__value--sl">${formatPrice(signal.stopLoss)}</span>
        </div>
        <div className="level">
          <span className="level__label">Take Profit</span>
          <span className="level__value level__value--tp">${formatPrice(signal.takeProfit)}</span>
        </div>
      </div>

      {/* ── Trailing Stop info ── */}
      {hasTrail && (
        <div style={{
          display:'flex', alignItems:'center', gap:6, marginTop:4, marginBottom:2,
          padding:'5px 8px', borderRadius:6,
          background:'rgba(38,166,154,0.12)',
          border:'1px solid rgba(38,166,154,0.3)',
        }}>
          <span style={{ fontSize:13 }}>🎯</span>
          <div style={{ flex:1 }}>
            <div style={{ fontSize:10, color:'#26a69a', fontWeight:700, letterSpacing:'0.4px' }}>
              TRAILING STOP
            </div>
            <div style={{ fontSize:11, color:'var(--text-secondary)', marginTop:1 }}>
              Activates at{' '}
              <span style={{ color:'#26a69a', fontWeight:700 }}>
                ${formatPrice(signal.trailActivate!)}
              </span>
              {' '}(+{trailR}R) · trails{' '}
              <span style={{ color:'#26a69a', fontWeight:700 }}>
                {trailDistR}R
              </span>
              {' '}below peak
            </div>
          </div>
        </div>
      )}

      {/* ── R:R + confidence row ── */}
      <div style={{ display:'flex', alignItems:'center', gap:10, marginTop:6, marginBottom:4 }}>
        {signal.riskReward && (
          <>
            <span style={{ fontSize:10, color:'var(--text-muted)', textTransform:'uppercase', letterSpacing:'0.5px' }}>R:R</span>
            <span style={{
              fontSize:12, fontWeight:700,
              color: signal.riskReward >= 3 ? '#26a69a' : signal.riskReward >= 2 ? '#ff9800' : '#8b949e',
            }}>
              1 : {signal.riskReward.toFixed(1)}
            </span>
          </>
        )}
        {/* Confidence bar */}
        <div className="signal-card__confidence" style={{ flex:1, margin:0 }}>
          <div className="confidence-bar">
            <div
              className={`confidence-bar__fill confidence-bar__fill--${sideClass}`}
              style={{ width:`${signal.confidence}%` }}
            />
          </div>
          <span className="confidence-label">{signal.confidence}%</span>
        </div>
      </div>

      {/* ── RSI Multi-Timeframe row ── */}
      {(indicators.rsi !== undefined || rsi4h !== null || rsi1d !== null) && (
        <div style={{
          display:'flex', gap:8, marginBottom:6, flexWrap:'wrap',
          padding:'4px 6px', borderRadius:5,
          background:'rgba(255,255,255,0.04)',
        }}>
          {indicators.rsi !== undefined && (
            <div style={{ fontSize:10 }}>
              <span style={{ color:'var(--text-muted)' }}>RSI </span>
              <span style={{ color: rsiColor(indicators.rsi), fontWeight:700 }}>
                {indicators.rsi.toFixed(1)}
              </span>
            </div>
          )}
          {rsi4h !== null && (
            <div style={{ fontSize:10 }}>
              <span style={{ color:'var(--text-muted)' }}>4H </span>
              <span style={{ color: rsiColor(rsi4h), fontWeight:700 }}>
                {rsi4h.toFixed(1)}
              </span>
            </div>
          )}
          {rsi1d !== null && (
            <div style={{ fontSize:10 }}>
              <span style={{ color:'var(--text-muted)' }}>1D </span>
              <span style={{ color: rsiColor(rsi1d), fontWeight:700 }}>
                {rsi1d.toFixed(1)}
              </span>
            </div>
          )}
        </div>
      )}

      {/* ── Reversal patterns ── */}
      {patterns.length > 0 && (
        <div style={{ display:'flex', gap:4, flexWrap:'wrap', marginBottom:5 }}>
          {patterns.slice(0, 4).map((p, i) => (
            <span key={i} style={{
              fontSize:10, padding:'2px 6px', borderRadius:4,
              background:'rgba(88,166,255,0.1)',
              border:'1px solid rgba(88,166,255,0.25)',
              color:'#79c0ff',
            }}>
              {p}
            </span>
          ))}
        </div>
      )}

      {/* ── FVG badge ── */}
      {fvg && (
        <div style={{
          fontSize:10, padding:'3px 7px', borderRadius:4, marginBottom:5,
          background:'rgba(210,168,255,0.1)',
          border:'1px solid rgba(210,168,255,0.3)',
          color:'#d2a8ff',
        }}>
          {fvg}
        </div>
      )}

      {/* ── EMA stack ── */}
      {indicators.emaStack && (
        <div style={{ fontSize:10, color:'var(--text-muted)', fontFamily:'monospace', marginBottom:4 }}>
          {indicators.emaStack}
        </div>
      )}

      {/* ── Reasons ── */}
      {signal.reasons.length > 0 && (
        <div className="signal-card__reasons" style={{ marginTop:4 }}>
          {signal.reasons.slice(0, 3).map((r, i) => (
            <span key={i} className="reason-tag">{r}</span>
          ))}
        </div>
      )}

      {/* ── Footer ── */}
      <div className="signal-card__footer">
        <span className="signal-card__time">{formatTime(signal.timestamp)}</span>
        <button
          className={`signal-card__tv-btn signal-card__tv-btn--${sideClass}`}
          onClick={e => { e.stopPropagation(); onApplyToTV(); }}
          title={`Draw ${signal.type} on TradingView`}
          aria-label="Apply to TradingView"
        >
          📈 Apply to TV
        </button>
      </div>
    </div>
  );
};

export default SignalCard;
