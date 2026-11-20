import React from 'react';
import type { Signal } from '../../shared/types';
import SignalCard from './SignalCard';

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
          <div style={{
            marginTop: 16,
            padding: '10px 16px',
            background: 'var(--bg-card)',
            border: '1px solid var(--border)',
            borderRadius: 10,
            width: '100%',
            maxWidth: 280,
          }}>
            <div style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 8, textAlign: 'center', textTransform: 'uppercase', letterSpacing: '0.6px', fontWeight: 600 }}>
              Active Strategies
            </div>
            {[
              { icon: '🔁', name: 'RSI Confluence',  desc: 'Extreme RSI zones on 4h/6h' },
              { icon: '🐻', name: 'Bear EMA Pullback', desc: '30m/4h/6h SHORT — EMA21/50 reject' },
              { icon: '🐂', name: 'Bull EMA Pullback', desc: '30m/4h/6h LONG — EMA21/50 bounce' },
              { icon: '🕯️', name: 'Candle Reversal', desc: '4h/6h pattern + ML filter' },
              { icon: '📐', name: 'Pattern Engine',   desc: 'Flags, triangles, H&S on 4h/6h' },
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
