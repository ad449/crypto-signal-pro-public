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
  if (s.includes('EMA_PULLBACK') || s.includes('EMA21') || s.includes('EMA50'))
    return { icon: '📈', label: 'EMA Pullback' };
  if (s.includes('CANDLE_REV') || s.includes('CANDLE'))
    return { icon: '🕯️', label: 'Candle Rev' };
  if (s.includes('PATTERN') || s.includes('FLAG') || s.includes('TRIANGLE'))
    return { icon: '📐', label: 'Pattern' };
  return { icon: '🔁', label: 'RSI Reversal' };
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

  // ── Trade modal ────────────────────────────────────────────────────────────
  const [showModal, setShowModal] = useState(false);
  const [trading,   setTrading]   = useState(false);
  const [result, setResult] = useState<{
    success: boolean;
    filledPrice?: number; positionSize?: number;
    notional?: number;   marginUsed?: number;
    slOrderId?: string;  tpOrderId?: string;
    trailOrderId?: string; error?: string;
  } | null>(null);

  const openModal  = (e: React.MouseEvent) => { e.stopPropagation(); setShowModal(true); setResult(null); };
  const closeModal = (e: React.MouseEvent) => { e.stopPropagation(); setShowModal(false); setResult(null); };

  const doTrade = async () => {
    setTrading(true); setResult(null);
    try {
      const r = await browser.runtime.sendMessage({ type: 'TRADE_ON_BINANCE', signal, params: {} }) as typeof result;
      setResult(r);
    } catch (e: any) {
      setResult({ success: false, error: e?.message ?? 'Extension error' });
    } finally {
      setTrading(false);
    }
  };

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
              onClick={e => { e.stopPropagation(); onApplyToTV(); }}
              title={`Draw ${signal.type} on TradingView`}
              aria-label="Apply to TradingView"
            >
              📈 TV
            </button>
            <button
              className={`btn-trade btn-trade--${side}`}
              onClick={openModal}
              aria-label="Trade on Binance"
            >
              🔶 Trade
            </button>
          </div>
        </div>
      </div>

      {/* ── Trade Modal ── */}
      {showModal && (
        <div
          onClick={e => e.stopPropagation()}
          style={{
            position: 'fixed', inset: 0, zIndex: 999,
            background: 'rgba(0,0,0,0.82)',
            display: 'flex', alignItems: 'center', justifyContent: 'center',
          }}
        >
          <div style={{
            background: 'var(--bg-surface)',
            border: '1px solid var(--border)',
            borderRadius: 16,
            padding: 20,
            width: 330,
            maxWidth: '95vw',
            boxShadow: '0 12px 48px rgba(0,0,0,0.7)',
          }}>
            {/* Modal header */}
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16 }}>
              <div>
                <div style={{ fontSize: 15, fontWeight: 800, color: 'var(--text-primary)' }}>
                  {isLong ? '📈 LONG' : '📉 SHORT'} {signal.pair.replace('USDT', '/USDT')}
                </div>
                <div style={{ fontSize: 11, color: 'var(--text-muted)', marginTop: 3 }}>
                  Binance Futures · {signal.timeframe.toUpperCase()} · {signal.confidence}% conf
                </div>
              </div>
              <button onClick={closeModal} style={{
                background: 'none', border: 'none', color: 'var(--text-muted)',
                fontSize: 18, cursor: 'pointer', padding: '0 4px', lineHeight: 1,
              }}>✕</button>
            </div>

            {!result && (
              <>
                {/* Price grid */}
                <div style={{
                  display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '8px 14px',
                  background: 'var(--bg-inset)', borderRadius: 10, padding: 12,
                  border: '1px solid var(--border-subtle)', marginBottom: 14,
                }}>
                  {[
                    { label: 'Entry',       value: `$${fmt(signal.entry)}`,      color: 'var(--accent)' },
                    { label: 'Stop Loss',   value: `$${fmt(signal.stopLoss)}`,   color: 'var(--short)' },
                    { label: 'Take Profit', value: `$${fmt(signal.takeProfit)}`, color: 'var(--long)' },
                    { label: 'R:R',         value: `1:${signal.riskReward.toFixed(1)}`, color: 'var(--text-primary)' },
                  ].map(({ label, value, color }) => (
                    <div key={label}>
                      <div style={{ fontSize: 10, color: 'var(--text-muted)', marginBottom: 3 }}>{label}</div>
                      <div style={{ fontSize: 13, fontWeight: 700, color }}>{value}</div>
                    </div>
                  ))}
                </div>

                {/* Orders list */}
                <div style={{ marginBottom: 14 }}>
                  <div style={{ fontSize: 10, color: 'var(--text-muted)', marginBottom: 6, textTransform: 'uppercase', letterSpacing: '0.5px', fontWeight: 600 }}>
                    Orders to place
                  </div>
                  {[
                    { icon: '⚡', label: 'Market Entry',           desc: `${isLong ? 'BUY' : 'SELL'} now` },
                    { icon: '🛑', label: 'Stop Loss',              desc: `$${fmt(signal.stopLoss)}` },
                    { icon: '✅', label: 'Take Profit',            desc: `$${fmt(signal.takeProfit)}` },
                    ...(hasTrail ? [{ icon: '🎯', label: 'Trailing Stop', desc: `Activates +${trailR}R` }] : []),
                  ].map(({ icon, label, desc }) => (
                    <div key={label} style={{
                      display: 'flex', alignItems: 'center', gap: 8,
                      padding: '5px 0', borderBottom: '1px solid var(--border-subtle)',
                    }}>
                      <span style={{ fontSize: 13 }}>{icon}</span>
                      <span style={{ flex: 1, fontSize: 12, color: 'var(--text-primary)' }}>{label}</span>
                      <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>{desc}</span>
                    </div>
                  ))}
                </div>

                <div style={{ fontSize: 10, color: 'var(--text-muted)', marginBottom: 14, lineHeight: 1.5 }}>
                  ⚠️ Size calculated from your Risk per Trade setting. Leverage applied automatically.
                </div>

                <div style={{ display: 'flex', gap: 8 }}>
                  <button onClick={closeModal} className="btn-cancel" style={{ flex: 1 }}>Cancel</button>
                  <button
                    onClick={doTrade}
                    disabled={trading}
                    className={`btn-trade btn-trade--${side}`}
                    style={{ flex: 2, padding: '10px', fontSize: 13, borderRadius: 8 }}
                  >
                    {trading ? '⏳ Placing…' : `🔶 Confirm ${signal.type}`}
                  </button>
                </div>
              </>
            )}

            {result && (
              <div style={{ textAlign: 'center' }}>
                <div style={{ fontSize: 44, marginBottom: 12 }}>{result.success ? '✅' : '❌'}</div>
                {result.success ? (
                  <>
                    <div style={{ fontSize: 15, fontWeight: 700, color: 'var(--long)', marginBottom: 10 }}>
                      Trade Placed!
                    </div>
                    <div style={{
                      background: 'var(--bg-inset)', border: '1px solid var(--long-border)',
                      borderRadius: 10, padding: 12, marginBottom: 14, textAlign: 'left',
                    }}>
                      {[
                        ['Filled @',    result.filledPrice  ? `$${fmt(result.filledPrice)}`          : '—'],
                        ['Position',    result.positionSize ? `${result.positionSize} coins`          : '—'],
                        ['Notional',    result.notional     ? `$${result.notional.toFixed(2)}`        : '—'],
                        ['Margin',      result.marginUsed   ? `$${result.marginUsed.toFixed(2)}`      : '—'],
                        ['SL order',    result.slOrderId    ?? '—'],
                        ['TP order',    result.tpOrderId    ?? '—'],
                        ...(result.trailOrderId ? [['Trail', result.trailOrderId]] : []),
                      ].map(([l, v]) => (
                        <div key={l} style={{
                          display: 'flex', justifyContent: 'space-between',
                          fontSize: 11, padding: '4px 0', borderBottom: '1px solid var(--border-subtle)',
                        }}>
                          <span style={{ color: 'var(--text-muted)' }}>{l}</span>
                          <span style={{ color: 'var(--text-primary)', fontFamily: 'monospace' }}>{v}</span>
                        </div>
                      ))}
                    </div>
                  </>
                ) : (
                  <>
                    <div style={{ fontSize: 14, fontWeight: 700, color: 'var(--short)', marginBottom: 8 }}>Trade Failed</div>
                    <div style={{
                      background: 'var(--short-dim)', border: '1px solid var(--short-border)',
                      borderRadius: 8, padding: 10, marginBottom: 14,
                      fontSize: 11, color: 'var(--short)', textAlign: 'left',
                    }}>
                      {result.error}
                    </div>
                    <div style={{ fontSize: 10, color: 'var(--text-muted)', marginBottom: 14 }}>
                      Check Settings → Binance for API key and balance.
                    </div>
                  </>
                )}
                <button onClick={closeModal} style={{
                  width: '100%', padding: '10px', borderRadius: 8, cursor: 'pointer',
                  background: result.success ? 'var(--long-dim)' : 'var(--bg-card)',
                  border: `1px solid ${result.success ? 'var(--long-border)' : 'var(--border)'}`,
                  color: result.success ? 'var(--long)' : 'var(--text-secondary)',
                  fontSize: 13, fontWeight: 600,
                }}>
                  {result.success ? '🎉 Done' : '← Back'}
                </button>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
};

export default SignalCard;
