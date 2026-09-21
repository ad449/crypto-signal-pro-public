import React, { useState } from 'react';
import browser from 'webextension-polyfill';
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

  // ── Trade modal state ──────────────────────────────────────────────────────
  const [showTradeModal, setShowTradeModal] = useState(false);
  const [trading,   setTrading]   = useState(false);
  const [tradeResult, setTradeResult] = useState<{
    success: boolean;
    filledPrice?: number;
    positionSize?: number;
    notional?: number;
    marginUsed?: number;
    slOrderId?: string;
    tpOrderId?: string;
    trailOrderId?: string;
    error?: string;
  } | null>(null);

  const handleTrade = async () => {
    setTrading(true);
    setTradeResult(null);
    try {
      const resp = await browser.runtime.sendMessage({
        type:   'TRADE_ON_BINANCE',
        signal,
        params: {},   // background uses saved settings for leverage/margin/risk
      }) as typeof tradeResult;
      setTradeResult(resp);
    } catch (e: any) {
      setTradeResult({ success: false, error: e?.message ?? 'Extension error' });
    } finally {
      setTrading(false);
    }
  };

  const openModal  = (e: React.MouseEvent) => { e.stopPropagation(); setShowTradeModal(true); setTradeResult(null); };
  const closeModal = (e: React.MouseEvent) => { e.stopPropagation(); setShowTradeModal(false); setTradeResult(null); };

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
        <div style={{ display: 'flex', gap: 6 }}>
          <button
            className={`signal-card__tv-btn signal-card__tv-btn--${sideClass}`}
            onClick={e => { e.stopPropagation(); onApplyToTV(); }}
            title={`Draw ${signal.type} on TradingView`}
            aria-label="Apply to TradingView"
          >
            📈 Apply to TV
          </button>
          <button
            onClick={openModal}
            title="Trade on Binance Futures"
            aria-label="Trade on Binance"
            style={{
              padding: '5px 10px', borderRadius: 6, fontSize: 11,
              fontWeight: 700, cursor: 'pointer', border: 'none',
              background: isLong
                ? 'linear-gradient(135deg,#0d4f1c,#1a7a2e)'
                : 'linear-gradient(135deg,#4f0d0d,#7a1a1a)',
              color: '#fff',
              boxShadow: isLong ? '0 0 8px rgba(63,185,80,0.3)' : '0 0 8px rgba(248,81,73,0.3)',
            }}
          >
            🔶 Trade
          </button>
        </div>
      </div>

      {/* ── Trade Modal ── */}
      {showTradeModal && (
        <div
          onClick={e => e.stopPropagation()}
          style={{
            position: 'fixed', inset: 0, zIndex: 999,
            background: 'rgba(0,0,0,0.75)',
            display: 'flex', alignItems: 'center', justifyContent: 'center',
          }}
        >
          <div style={{
            background: '#161b22', border: '1px solid #30363d',
            borderRadius: 14, padding: 20, width: 340, maxWidth: '95vw',
            boxShadow: '0 8px 32px rgba(0,0,0,0.6)',
          }}>
            {/* Modal header */}
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14 }}>
              <div>
                <div style={{ fontSize: 16, fontWeight: 700, color: '#e6edf3' }}>
                  {isLong ? '📈 LONG' : '📉 SHORT'} {signal.pair.replace('USDT', '/USDT')}
                </div>
                <div style={{ fontSize: 11, color: '#8b949e', marginTop: 2 }}>
                  Binance Futures · {signal.timeframe.toUpperCase()} · {signal.confidence}% confidence
                </div>
              </div>
              <button onClick={closeModal} style={{
                background: 'none', border: 'none', color: '#8b949e',
                fontSize: 18, cursor: 'pointer', lineHeight: 1,
              }}>✕</button>
            </div>

            {/* Order summary */}
            {!tradeResult && (
              <>
                <div style={{
                  background: '#0d1117', borderRadius: 10, padding: 12,
                  border: '1px solid #21262d', marginBottom: 12,
                }}>
                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '8px 12px' }}>
                    {[
                      { label: 'Entry',       value: `$${formatPrice(signal.entry)}`,      color: '#e6edf3' },
                      { label: 'Stop Loss',   value: `$${formatPrice(signal.stopLoss)}`,   color: '#f85149' },
                      { label: 'Take Profit', value: `$${formatPrice(signal.takeProfit)}`, color: '#3fb950' },
                      { label: 'R:R',         value: `1:${signal.riskReward.toFixed(1)}`,  color: '#58a6ff' },
                    ].map(({ label, value, color }) => (
                      <div key={label}>
                        <div style={{ fontSize: 10, color: '#484f58', marginBottom: 2 }}>{label}</div>
                        <div style={{ fontSize: 13, fontWeight: 700, color }}>{value}</div>
                      </div>
                    ))}
                  </div>
                  {hasTrail && (
                    <div style={{
                      marginTop: 10, paddingTop: 8, borderTop: '1px solid #21262d',
                      fontSize: 11, color: '#26a69a',
                    }}>
                      🎯 Trailing stop activates @ <strong>${formatPrice(signal.trailActivate!)}</strong>
                      {' '}· gap <strong>{trailDistR}R</strong>
                    </div>
                  )}
                </div>

                {/* Orders that will be placed */}
                <div style={{ marginBottom: 14 }}>
                  <div style={{ fontSize: 11, color: '#8b949e', marginBottom: 6, fontWeight: 600 }}>
                    Orders that will be placed:
                  </div>
                  {[
                    { icon: '⚡', label: 'Market Entry',          desc: `${isLong ? 'BUY' : 'SELL'} at market price` },
                    { icon: '🛑', label: 'Stop Loss (STOP_MARKET)', desc: `$${formatPrice(signal.stopLoss)}` },
                    { icon: '✅', label: 'Take Profit (TP_MARKET)', desc: `$${formatPrice(signal.takeProfit)}` },
                    ...(hasTrail ? [{ icon: '🎯', label: 'Trailing Stop',             desc: `Activates @ $${formatPrice(signal.trailActivate!)}` }] : []),
                  ].map(({ icon, label, desc }) => (
                    <div key={label} style={{
                      display: 'flex', alignItems: 'center', gap: 8,
                      padding: '5px 0', borderBottom: '1px solid #21262d',
                    }}>
                      <span style={{ fontSize: 14 }}>{icon}</span>
                      <div style={{ flex: 1 }}>
                        <span style={{ fontSize: 12, color: '#e6edf3' }}>{label}</span>
                      </div>
                      <span style={{ fontSize: 11, color: '#8b949e' }}>{desc}</span>
                    </div>
                  ))}
                </div>

                <div style={{
                  fontSize: 11, color: '#484f58', marginBottom: 14,
                  padding: '6px 10px', background: '#0d1117', borderRadius: 6,
                }}>
                  ⚠️ Position size calculated from <strong style={{ color: '#8b949e' }}>Risk per Trade</strong> in Settings.
                  Leverage + margin type applied automatically.
                </div>

                {/* Confirm button */}
                <div style={{ display: 'flex', gap: 8 }}>
                  <button onClick={closeModal} style={{
                    flex: 1, padding: '10px', borderRadius: 8, cursor: 'pointer',
                    background: 'none', border: '1px solid #30363d', color: '#8b949e', fontSize: 13,
                  }}>
                    Cancel
                  </button>
                  <button
                    onClick={handleTrade}
                    disabled={trading}
                    style={{
                      flex: 2, padding: '10px', borderRadius: 8, fontSize: 14,
                      fontWeight: 700, cursor: trading ? 'wait' : 'pointer', border: 'none',
                      background: isLong
                        ? 'linear-gradient(135deg,#0d4f1c,#1a7a2e)'
                        : 'linear-gradient(135deg,#4f0d0d,#7a1a1a)',
                      color: '#fff',
                      opacity: trading ? 0.7 : 1,
                    }}
                  >
                    {trading ? '⏳ Placing orders…' : `🔶 Confirm ${signal.type}`}
                  </button>
                </div>
              </>
            )}

            {/* Result screen */}
            {tradeResult && (
              <div style={{ textAlign: 'center' }}>
                <div style={{ fontSize: 48, marginBottom: 12 }}>
                  {tradeResult.success ? '✅' : '❌'}
                </div>
                {tradeResult.success ? (
                  <>
                    <div style={{ fontSize: 16, fontWeight: 700, color: '#3fb950', marginBottom: 8 }}>
                      Trade Placed Successfully!
                    </div>
                    <div style={{
                      background: '#0d2818', border: '1px solid #238636',
                      borderRadius: 10, padding: 12, marginBottom: 14, textAlign: 'left',
                    }}>
                      {[
                        { label: 'Filled @',      value: tradeResult.filledPrice ? `$${formatPrice(tradeResult.filledPrice)}` : '—' },
                        { label: 'Position size', value: tradeResult.positionSize ? `${tradeResult.positionSize} coins` : '—' },
                        { label: 'Notional',      value: tradeResult.notional     ? `$${tradeResult.notional.toFixed(2)}` : '—' },
                        { label: 'Margin used',   value: tradeResult.marginUsed   ? `$${tradeResult.marginUsed.toFixed(2)}` : '—' },
                        { label: 'SL order',      value: tradeResult.slOrderId ?? '—' },
                        { label: 'TP order',      value: tradeResult.tpOrderId  ?? '—' },
                        ...(tradeResult.trailOrderId
                          ? [{ label: 'Trailing stop', value: tradeResult.trailOrderId }]
                          : []),
                      ].map(({ label, value }) => (
                        <div key={label} style={{
                          display: 'flex', justifyContent: 'space-between',
                          fontSize: 12, padding: '4px 0', borderBottom: '1px solid rgba(255,255,255,0.05)',
                        }}>
                          <span style={{ color: '#8b949e' }}>{label}</span>
                          <span style={{ color: '#e6edf3', fontFamily: 'monospace', fontSize: 11 }}>{value}</span>
                        </div>
                      ))}
                    </div>
                    <div style={{ fontSize: 11, color: '#8b949e', marginBottom: 14 }}>
                      All orders active. Check Binance Futures for details.
                    </div>
                  </>
                ) : (
                  <>
                    <div style={{ fontSize: 16, fontWeight: 700, color: '#f85149', marginBottom: 8 }}>
                      Trade Failed
                    </div>
                    <div style={{
                      background: '#2d1b1b', border: '1px solid #f85149',
                      borderRadius: 10, padding: 12, marginBottom: 14,
                      fontSize: 12, color: '#f85149', textAlign: 'left',
                    }}>
                      {tradeResult.error}
                    </div>
                    <div style={{ fontSize: 11, color: '#8b949e', marginBottom: 14 }}>
                      Check Settings → Binance for API key and balance.
                    </div>
                  </>
                )}
                <button onClick={closeModal} style={{
                  width: '100%', padding: '10px', borderRadius: 8, cursor: 'pointer',
                  background: tradeResult.success ? '#238636' : '#30363d',
                  border: 'none', color: '#fff', fontSize: 13, fontWeight: 600,
                }}>
                  {tradeResult.success ? '🎉 Done' : '← Back'}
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
