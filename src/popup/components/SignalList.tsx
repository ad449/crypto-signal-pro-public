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
        ? 'Loading 140 pairs × 4 timeframes from Binance.\nThis takes ~90 seconds after startup.'
        : 'Monitoring live markets across multiple timeframes.\nYou\'ll be notified when a high-confidence signal appears.';

    return (
      <div className="signal-list signal-list--empty">
        <div className="signal-list--empty-icon">{icon}</div>
        <div className="signal-list--empty-text" style={{ fontWeight: 600, marginBottom: 6 }}>
          {title}
        </div>
        <div className="signal-list--empty-text" style={{ fontSize: 12, whiteSpace: 'pre-line' }}>
          {body}
        </div>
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
