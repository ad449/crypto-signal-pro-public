import React, { useState, useEffect } from 'react';
import type { UserSettings, CryptoPair, Timeframe } from '../../shared/types';

interface Props {
  settings: UserSettings;
  onSave: (settings: UserSettings) => void;
  onCancel: () => void;
}

const ENGINE_URL = 'http://localhost:8732';

// Engine timeframes only — no 1m/5m/1h/1d (engine doesn't use those)
const ENGINE_TIMEFRAMES: Timeframe[] = ['15m', '30m', '4h', '6h'];

const SettingsPanel: React.FC<Props> = ({ settings, onSave, onCancel }) => {
  const [activePairs, setActivePairs]         = useState<CryptoPair[]>(settings.activePairs);
  const [activeTimeframes, setActiveTimeframes] = useState<Timeframe[]>(
    // Only keep timeframes that the engine supports
    settings.activeTimeframes.filter(tf => ENGINE_TIMEFRAMES.includes(tf as Timeframe)).length > 0
      ? settings.activeTimeframes.filter(tf => ENGINE_TIMEFRAMES.includes(tf as Timeframe))
      : ENGINE_TIMEFRAMES
  );
  const [confidenceThreshold, setConfidenceThreshold] = useState(
    settings.confidenceThreshold < 60 ? 60 : settings.confidenceThreshold
  );
  const [notificationsEnabled, setNotificationsEnabled] = useState(settings.notificationsEnabled);
  const [soundEnabled, setSoundEnabled]               = useState(settings.soundEnabled);

  // Engine live data
  const [enginePairs, setEnginePairs]       = useState<CryptoPair[]>([]);
  const [engineOnline, setEngineOnline]     = useState<boolean | null>(null); // null = checking
  const [pairFilter, setPairFilter]         = useState('');
  const [loadingPairs, setLoadingPairs]     = useState(true);

  // Fetch live pairs from engine on mount
  useEffect(() => {
    let cancelled = false;
    const fetchEngine = async () => {
      try {
        const ctrl = new AbortController();
        const t = setTimeout(() => ctrl.abort(), 3000);
        const r = await fetch(`${ENGINE_URL}/health`, { signal: ctrl.signal });
        clearTimeout(t);
        if (!r.ok) throw new Error('not ok');
        const data = await r.json() as { pairs_list?: string[]; timeframes?: string[] };
        if (cancelled) return;
        const pairs = (data.pairs_list ?? []) as CryptoPair[];
        setEnginePairs(pairs);
        setEngineOnline(true);
        // If user's saved pairs aren't in the engine list, reset to all engine pairs
        setActivePairs(prev => {
          const valid = prev.filter(p => pairs.includes(p));
          return valid.length > 0 ? valid : pairs;
        });
      } catch {
        if (!cancelled) setEngineOnline(false);
      } finally {
        if (!cancelled) setLoadingPairs(false);
      }
    };
    fetchEngine();
    return () => { cancelled = true; };
  }, []);

  const togglePair = (pair: CryptoPair) => {
    setActivePairs(prev =>
      prev.includes(pair)
        ? prev.length > 1 ? prev.filter(p => p !== pair) : prev
        : [...prev, pair]
    );
  };

  const toggleTimeframe = (tf: Timeframe) => {
    setActiveTimeframes(prev =>
      prev.includes(tf)
        ? prev.length > 1 ? prev.filter(t => t !== tf) : prev
        : [...prev, tf]
    );
  };

  const selectAllPairs  = () => setActivePairs([...enginePairs]);
  const clearAllPairs   = () => setActivePairs(enginePairs.slice(0, 1));

  const handleSave = () => {
    onSave({ activePairs, activeTimeframes, confidenceThreshold, notificationsEnabled, soundEnabled });
  };

  // Pairs to display (filtered)
  const displayPairs = enginePairs.filter(p =>
    p.toLowerCase().includes(pairFilter.toLowerCase().replace('/', ''))
  );

  return (
    <div className="settings">

      {/* Engine status banner */}
      <div style={{
        display: 'flex', alignItems: 'center', gap: 8,
        background: engineOnline === false ? '#2d1b1b' : engineOnline === null ? '#1c2128' : '#0d2818',
        border: `1px solid ${engineOnline === false ? '#f85149' : engineOnline === null ? '#30363d' : '#238636'}`,
        borderRadius: 8, padding: '8px 12px', marginBottom: 4,
      }}>
        <span style={{ fontSize: 14 }}>
          {engineOnline === null ? '⏳' : engineOnline ? '🟢' : '🔴'}
        </span>
        <div>
          <div style={{ fontSize: 12, color: engineOnline === false ? '#f85149' : engineOnline === null ? '#8b949e' : '#3fb950', fontWeight: 600 }}>
            {engineOnline === null ? 'Connecting to engine…' : engineOnline ? 'Engine online' : 'Engine offline'}
          </div>
          {engineOnline && (
            <div style={{ fontSize: 11, color: '#8b949e' }}>
              {enginePairs.length} pairs · 15m/30m/4h/6h · localhost:8732
            </div>
          )}
          {engineOnline === false && (
            <div style={{ fontSize: 11, color: '#8b949e' }}>
              Showing cached settings · Start engine to refresh
            </div>
          )}
        </div>
      </div>

      {/* Timeframes — engine-only */}
      <div>
        <div className="settings__section-title">⏱ Timeframes</div>
        <div className="settings__grid">
          {ENGINE_TIMEFRAMES.map(tf => (
            <div
              key={tf}
              className={`settings__item${activeTimeframes.includes(tf) ? ' settings__item--active' : ''}`}
              onClick={() => toggleTimeframe(tf)}
              role="checkbox"
              aria-checked={activeTimeframes.includes(tf)}
              tabIndex={0}
              onKeyDown={e => e.key === 'Enter' && toggleTimeframe(tf)}
            >
              <span style={{ fontSize: 12, color: activeTimeframes.includes(tf) ? '#58a6ff' : '#484f58' }}>
                {activeTimeframes.includes(tf) ? '✓' : '○'}
              </span>
              <span className="settings__item-label">{tf.toUpperCase()}</span>
            </div>
          ))}
        </div>
        <div style={{ fontSize: 11, color: '#484f58', marginTop: 4 }}>
          Engine supports 15m · 30m · 4h · 6h only
        </div>
      </div>

      {/* Confidence threshold */}
      <div>
        <div className="settings__section-title">🎯 Minimum Confidence</div>
        <div className="settings__slider-container">
          <span style={{ fontSize: 12, color: '#8b949e' }}>60%</span>
          <input
            type="range" min={60} max={90} step={5}
            value={confidenceThreshold}
            onChange={e => setConfidenceThreshold(Number(e.target.value))}
            className="settings__slider"
            aria-label="Confidence threshold"
          />
          <span style={{ fontSize: 12, color: '#8b949e' }}>90%</span>
          <div className="settings__slider-value">{confidenceThreshold}%</div>
        </div>
        <div style={{ fontSize: 11, color: '#484f58', marginTop: 6 }}>
          Only show signals with ≥{confidenceThreshold}% confidence
        </div>
      </div>

      {/* Pairs */}
      <div>
        <div className="settings__section-title" style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
          <span>📈 Active Pairs</span>
          <div style={{ display: 'flex', gap: 6 }}>
            <button
              onClick={selectAllPairs}
              style={{ fontSize: 11, padding: '2px 8px', background: 'none', border: '1px solid #238636', borderRadius: 4, color: '#3fb950', cursor: 'pointer' }}
            >All</button>
            <button
              onClick={clearAllPairs}
              style={{ fontSize: 11, padding: '2px 8px', background: 'none', border: '1px solid #30363d', borderRadius: 4, color: '#8b949e', cursor: 'pointer' }}
            >Clear</button>
          </div>
        </div>

        {/* Search filter */}
        <input
          type="text"
          placeholder="Search pairs… e.g. BTC, ETH, PEPE"
          value={pairFilter}
          onChange={e => setPairFilter(e.target.value)}
          style={{
            width: '100%', boxSizing: 'border-box',
            background: '#1c2128', border: '1px solid #30363d', borderRadius: 6,
            color: '#e6edf3', fontSize: 12, padding: '6px 10px', marginBottom: 8,
          }}
        />

        {loadingPairs ? (
          <div style={{ textAlign: 'center', color: '#8b949e', fontSize: 12, padding: 12 }}>
            ⏳ Loading live pairs from engine…
          </div>
        ) : engineOnline === false ? (
          <div style={{ textAlign: 'center', color: '#8b949e', fontSize: 12, padding: 12 }}>
            Engine offline — pairs list unavailable
          </div>
        ) : (
          <>
            <div style={{ fontSize: 11, color: '#8b949e', marginBottom: 6 }}>
              {activePairs.length}/{enginePairs.length} selected
              {pairFilter && ` · showing ${displayPairs.length} matches`}
            </div>
            <div className="settings__grid" style={{ maxHeight: 200, overflowY: 'auto' }}>
              {displayPairs.map(pair => (
                <div
                  key={pair}
                  className={`settings__item${activePairs.includes(pair) ? ' settings__item--active' : ''}`}
                  onClick={() => togglePair(pair)}
                  role="checkbox"
                  aria-checked={activePairs.includes(pair)}
                  tabIndex={0}
                  onKeyDown={e => e.key === 'Enter' && togglePair(pair)}
                >
                  <span style={{ fontSize: 12, color: activePairs.includes(pair) ? '#58a6ff' : '#484f58' }}>
                    {activePairs.includes(pair) ? '✓' : '○'}
                  </span>
                  <span className="settings__item-label">{pair.replace('USDT', '')}</span>
                </div>
              ))}
            </div>
          </>
        )}
      </div>

      {/* Notifications */}
      <div>
        <div className="settings__section-title">🔔 Alerts</div>
        <div className="settings__toggle">
          <span style={{ fontSize: 13, color: '#e6edf3' }}>Browser Notifications</span>
          <label className="toggle-switch">
            <input type="checkbox" checked={notificationsEnabled}
              onChange={e => setNotificationsEnabled(e.target.checked)}
              aria-label="Enable browser notifications" />
            <span className="toggle-slider" />
          </label>
        </div>
        <div className="settings__toggle" style={{ marginTop: 6 }}>
          <span style={{ fontSize: 13, color: '#e6edf3' }}>Sound Alerts</span>
          <label className="toggle-switch">
            <input type="checkbox" checked={soundEnabled}
              onChange={e => setSoundEnabled(e.target.checked)}
              aria-label="Enable sound alerts" />
            <span className="toggle-slider" />
          </label>
        </div>
      </div>

      {/* Summary */}
      <div style={{ fontSize: 12, color: '#8b949e', background: '#1c2128', borderRadius: 6, padding: '8px 12px', border: '1px solid #30363d' }}>
        Monitoring <strong style={{ color: '#58a6ff' }}>{activePairs.length} pairs</strong> × <strong style={{ color: '#58a6ff' }}>{activeTimeframes.length} timeframes</strong> = {activePairs.length * activeTimeframes.length} streams
      </div>

      {/* Actions */}
      <div style={{ display: 'flex', gap: 8 }}>
        <button
          onClick={onCancel}
          style={{ flex: 1, padding: '10px', background: 'none', border: '1px solid #30363d', borderRadius: 8, color: '#8b949e', fontSize: 13, cursor: 'pointer' }}
        >
          Cancel
        </button>
        <button onClick={handleSave} className="settings__save-btn" style={{ flex: 2 }}>
          Save & Apply
        </button>
      </div>
    </div>
  );
};

export default SettingsPanel;
