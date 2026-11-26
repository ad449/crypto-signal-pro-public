import React, { useState, useEffect } from 'react';
import type { Signal } from '../../shared/types';
import SignalCard from './SignalCard';

const ENGINE_URL = 'http://localhost:8732';

// ── Near Signal types ─────────────────────────────────────────────────────────

interface NearPair {
  pair:         string;
  timeframe:    string;
  type:         'LONG' | 'SHORT';
  score:        number;
  price_str:    string;
  rsi:          number;
  adx:          number;
  pct_to_ema21: number;
  slope:        number;
  reasons:      string[];
}

interface NearSignalsData {
  pairs:     NearPair[];
  mode:      'LONG' | 'SHORT';
  checked:   number;
  timestamp: number;
}

// ── Helpers ───────────────────────────────────────────────────────────────────

function rsiColor(v: number): string {
  if (v >= 65) return '#f85149';
  if (v >= 55) return '#d29922';
  if (v <= 35) return '#58a6ff';
  return '#8b949e';
}

function scoreColor(s: number): string {
  if (s >= 80) return '#3fb950';
  if (s >= 60) return '#d29922';
  return '#8b949e';
}

function scoreBg(s: number): string {
  if (s >= 80) return 'rgba(63,185,80,.1)';
  if (s >= 60) return 'rgba(210,153,34,.1)';
  return 'rgba(139,148,158,.08)';
}

// ── NearSignals component ────────────────────────────────────────────────────

const NearSignals: React.FC = () => {
  const [data,    setData]    = useState<NearSignalsData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error,   setError]   = useState(false);

  const load = async () => {
    try {
      const r = await fetch(`${ENGINE_URL}/near-signals?limit=5`, {
        signal: AbortSignal.timeout(5000),
      });
      if (!r.ok) { setError(true); return; }
      const d: NearSignalsData = await r.json();
      setData(d);
      setError(false);
    } catch {
      setError(true);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    load();
    // Refresh every 2 minutes
    const t = setInterval(load, 2 * 60 * 1000);
    return () => clearInterval(t);
  }, []);

  if (loading) {
    return (
      <div style={{ marginTop: 12, padding: '10px 14px', borderRadius: 8,
        background: 'var(--bg-card)', border: '1px solid var(--border)' }}>
        <div style={{ fontSize: 10, color: 'var(--text-muted)', textAlign: 'center',
          animation: 'pulse 1.5s infinite' }}>
          🔍 Scanning pairs…
        </div>
      </div>
    );
  }

  if (error || !data || data.pairs.length === 0) return null;

  const isShort = data.mode === 'SHORT';
  const modeColor = isShort ? '#f85149' : '#3fb950';
  const modeBg    = isShort ? 'rgba(248,81,73,.08)' : 'rgba(63,185,80,.08)';
  const modeBorder = isShort ? 'rgba(248,81,73,.25)' : 'rgba(63,185,80,.25)';

  return (
    <div style={{ marginTop: 14, width: '100%', maxWidth: 280 }}>

      {/* Header */}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between',
        marginBottom: 7 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 5 }}>
          <span style={{ fontSize: 11 }}>👀</span>
          <span style={{ fontSize: 10, fontWeight: 700, color: 'var(--text-muted)',
            textTransform: 'uppercase', letterSpacing: '0.6px' }}>
            Pairs to Watch
          </span>
        </div>
        <span style={{
          fontSize: 9, fontWeight: 700, padding: '2px 7px', borderRadius: 10,
          background: modeBg, color: modeColor, border: `1px solid ${modeBorder}`,
        }}>
          {isShort ? '▼' : '▲'} {data.mode} mode · {data.checked} scanned
        </span>
      </div>

      {/* Pair rows */}
      <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
        {data.pairs.map((p, idx) => (
          <div key={`${p.pair}_${p.timeframe}`} style={{
            background: 'var(--bg-card)',
            border: '1px solid var(--border)',
            borderRadius: 8,
            padding: '7px 10px',
            display: 'flex',
            flexDirection: 'column',
            gap: 4,
            position: 'relative',
            overflow: 'hidden',
          }}>
            {/* Rank accent */}
            <div style={{
              position: 'absolute', left: 0, top: 0, bottom: 0, width: 3,
              background: idx === 0 ? modeColor : idx === 1 ? `${modeColor}99` : `${modeColor}44`,
              borderRadius: '8px 0 0 8px',
            }} />

            {/* Top row: pair + score */}
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between',
              paddingLeft: 4 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 5 }}>
                <span style={{ fontSize: 12, fontWeight: 800, color: 'var(--text-primary)' }}>
                  {p.pair.replace('USDT', '')}
                </span>
                <span style={{ fontSize: 9, fontWeight: 600, color: 'var(--text-muted)',
                  background: 'var(--bg-hover)', border: '1px solid var(--border)',
                  padding: '1px 5px', borderRadius: 4 }}>
                  {p.timeframe.toUpperCase()}
                </span>
                <span style={{
                  fontSize: 9, fontWeight: 700,
                  color: isShort ? '#f85149' : '#3fb950',
                  background: isShort ? 'rgba(248,81,73,.1)' : 'rgba(63,185,80,.1)',
                  padding: '1px 5px', borderRadius: 4,
                  border: `1px solid ${isShort ? 'rgba(248,81,73,.3)' : 'rgba(63,185,80,.3)'}`,
                }}>
                  {isShort ? '▼' : '▲'} {p.type}
                </span>
              </div>
              {/* Score badge */}
              <div style={{
                fontSize: 11, fontWeight: 900,
                color: scoreColor(p.score),
                background: scoreBg(p.score),
                padding: '2px 7px', borderRadius: 6,
                border: `1px solid ${scoreColor(p.score)}44`,
              }}>
                {p.score}%
              </div>
            </div>

            {/* Middle row: price + indicators */}
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, paddingLeft: 4 }}>
              <span style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-secondary)',
                fontVariantNumeric: 'tabular-nums' }}>
                {p.price_str}
              </span>
              <span style={{ fontSize: 9, color: rsiColor(p.rsi) }}>
                RSI {p.rsi.toFixed(0)}
              </span>
              {p.adx >= 20 && (
                <span style={{ fontSize: 9, color: p.adx >= 25 ? '#3fb950' : '#d29922' }}>
                  ADX {p.adx.toFixed(0)}
                </span>
              )}
              <span style={{ fontSize: 9, color: 'var(--text-muted)', marginLeft: 'auto' }}>
                {p.pct_to_ema21.toFixed(1)}% to EMA21
              </span>
            </div>

            {/* Score bar */}
            <div style={{ paddingLeft: 4 }}>
              <div style={{ height: 3, background: 'var(--border)', borderRadius: 2, overflow: 'hidden' }}>
                <div style={{
                  height: '100%',
                  width: `${p.score}%`,
                  background: `linear-gradient(90deg, ${scoreColor(p.score)}66, ${scoreColor(p.score)})`,
                  borderRadius: 2,
                  transition: 'width .6s ease',
                }} />
              </div>
            </div>

            {/* Reasons */}
            {p.reasons.length > 0 && (
              <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', paddingLeft: 4 }}>
                {p.reasons.map((r, i) => (
                  <span key={i} style={{
                    fontSize: 9, color: 'var(--text-muted)',
                    background: 'var(--bg-hover)',
                    border: '1px solid var(--border-subtle)',
                    padding: '1px 5px', borderRadius: 4,
                  }}>
                    {r}
                  </span>
                ))}
              </div>
            )}
          </div>
        ))}
      </div>

      {/* Footer note */}
      <div style={{ marginTop: 6, fontSize: 9, color: 'var(--text-muted)',
        textAlign: 'center', lineHeight: 1.5 }}>
        Not signals — pairs approaching entry zone. Refreshes every 2 min.
      </div>
    </div>
  );
};

// ── SignalList ────────────────────────────────────────────────────────────────

interface Props {
  signals: Signal[];
  onSelectSignal: (signal: Signal) => void;
  onApplyToTV: (signal: Signal) => void;
  engineStatus?: 'online' | 'bootstrapping' | 'offline';
}

const SignalList: React.FC<Props> = ({ signals, onSelectSignal, onApplyToTV, engineStatus }) => {
  if (signals.length === 0) {
    const icon =
      engineStatus === 'offline'        ? '🔴' :
      engineStatus === 'bootstrapping'  ? '⏳' : '📡';

    const title =
      engineStatus === 'offline'        ? 'Engine offline' :
      engineStatus === 'bootstrapping'  ? 'Engine warming up…' :
                                          'No signals yet';

    const body =
      engineStatus === 'offline'
        ? 'Backend engine is not running.\nRun: sudo systemctl start crypto-signal-engine'
        : engineStatus === 'bootstrapping'
        ? 'Loading 300+ pairs × 4 timeframes from Binance.\nThis takes ~3 minutes after startup.'
        : 'Monitoring live markets. Signals fire on 30m · 4h · 6h when all gates pass.\nYou\'ll be notified when a high-confidence signal appears.';

    return (
      <div className="signal-list signal-list--empty">
        <div className="signal-list--empty-icon">{icon}</div>
        <div className="signal-list--empty-text" style={{ fontWeight: 700, fontSize: 14, marginBottom: 4 }}>
          {title}
        </div>
        <div className="signal-list--empty-text" style={{ fontSize: 11, whiteSpace: 'pre-line', lineHeight: 1.7 }}>
          {body}
        </div>

        {engineStatus === 'online' && (
          <>
            {/* Active Strategies */}
            <div style={{
              marginTop: 16,
              padding: '10px 16px',
              background: 'var(--bg-card)',
              border: '1px solid var(--border)',
              borderRadius: 10,
              width: '100%',
              maxWidth: 280,
            }}>
              <div style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 8,
                textAlign: 'center', textTransform: 'uppercase',
                letterSpacing: '0.6px', fontWeight: 600 }}>
                Active Strategies
              </div>
              {[
                { icon: '🔁', name: 'RSI Confluence',    desc: 'Extreme RSI zones on 4h/6h' },
                { icon: '🐻', name: 'Bear EMA Pullback', desc: '30m/4h/6h SHORT — EMA21/50 reject' },
                { icon: '🐂', name: 'Bull EMA Pullback', desc: '30m/4h/6h LONG — EMA21/50 bounce' },
                { icon: '🕯️', name: 'Candle Reversal',  desc: '4h/6h pattern + ML filter' },
                { icon: '📐', name: 'Pattern Engine',    desc: 'Flags, triangles, H&S on 4h/6h' },
              ].map(s => (
                <div key={s.name} style={{
                  display: 'flex', alignItems: 'center', gap: 8,
                  padding: '5px 0',
                  borderBottom: '1px solid var(--border-subtle)',
                }}>
                  <span style={{ fontSize: 13 }}>{s.icon}</span>
                  <div>
                    <div style={{ fontSize: 11, fontWeight: 600, color: 'var(--text-primary)' }}>{s.name}</div>
                    <div style={{ fontSize: 10, color: 'var(--text-muted)' }}>{s.desc}</div>
                  </div>
                </div>
              ))}
            </div>

            {/* Near Signal pairs */}
            <NearSignals />
          </>
        )}
      </div>
    );
  }

  return (
    <div className="signal-list">
      {signals.map(signal => (
        <SignalCard
          key={signal.id}
          signal={signal}
          onClick={() => onSelectSignal(signal)}
          onApplyToTV={() => onApplyToTV(signal)}
        />
      ))}
    </div>
  );
};

export default SignalList;
