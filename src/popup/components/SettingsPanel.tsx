import React, { useState, useEffect } from 'react';
import browser from 'webextension-polyfill';
import type { UserSettings, CryptoPair, Timeframe, BinanceConfig } from '../../shared/types';
import { DEFAULT_BINANCE_CONFIG } from '../../shared/types';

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
    settings.activeTimeframes.filter(tf => ENGINE_TIMEFRAMES.includes(tf as Timeframe)).length > 0
      ? settings.activeTimeframes.filter(tf => ENGINE_TIMEFRAMES.includes(tf as Timeframe))
      : ENGINE_TIMEFRAMES
  );
  const [confidenceThreshold, setConfidenceThreshold] = useState(
    settings.confidenceThreshold < 60 ? 60 : settings.confidenceThreshold
  );
  const [notificationsEnabled, setNotificationsEnabled] = useState(settings.notificationsEnabled);
  const [soundEnabled, setSoundEnabled]               = useState(settings.soundEnabled);

  // Binance config state
  const [binance, setBinance] = useState<BinanceConfig>(
    settings.binance ?? DEFAULT_BINANCE_CONFIG
  );
  const [showSecret, setShowSecret]       = useState(false);
  const [testingConn, setTestingConn]     = useState(false);
  const [connResult, setConnResult]       = useState<{ ok: boolean; balance?: number; error?: string } | null>(null);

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
    onSave({ activePairs, activeTimeframes, confidenceThreshold, notificationsEnabled, soundEnabled, binance });
  };

  const handleTestConnection = async () => {
    if (!binance.apiKey || !binance.apiSecret) {
      setConnResult({ ok: false, error: 'Enter API key and secret first' });
      return;
    }
    setTestingConn(true);
    setConnResult(null);
    try {
      const resp = await browser.runtime.sendMessage({
        type: 'TEST_BINANCE_CONNECTION',
        config: binance,
      }) as { ok: boolean; balance?: number; error?: string };
      setConnResult(resp);
    } catch {
      setConnResult({ ok: false, error: 'Extension error — try again' });
    } finally {
      setTestingConn(false);
    }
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

      {/* ── Binance Integration ─────────────────────────────────────────────── */}
      <div>
        <div className="settings__section-title">🔗 Binance Futures Integration</div>

        {/* Connection status */}
        {connResult && (
          <div style={{
            display: 'flex', alignItems: 'center', gap: 8,
            background: connResult.ok ? '#0d2818' : '#2d1b1b',
            border: `1px solid ${connResult.ok ? '#238636' : '#f85149'}`,
            borderRadius: 8, padding: '8px 12px', marginBottom: 10,
          }}>
            <span>{connResult.ok ? '✅' : '❌'}</span>
            <div>
              <div style={{ fontSize: 12, fontWeight: 600, color: connResult.ok ? '#3fb950' : '#f85149' }}>
                {connResult.ok ? 'Connected successfully' : 'Connection failed'}
              </div>
              {connResult.ok && connResult.balance !== undefined && (
                <div style={{ fontSize: 11, color: '#8b949e' }}>
                  Available balance: <strong style={{ color: '#3fb950' }}>${connResult.balance.toFixed(2)} USDT</strong>
                </div>
              )}
              {!connResult.ok && (
                <div style={{ fontSize: 11, color: '#8b949e' }}>{connResult.error}</div>
              )}
            </div>
          </div>
        )}

        {/* API Key */}
        <div style={{ marginBottom: 8 }}>
          <label style={{ fontSize: 11, color: '#8b949e', display: 'block', marginBottom: 4 }}>
            API Key
          </label>
          <input
            type="text"
            placeholder="Paste your Binance Futures API key…"
            value={binance.apiKey}
            onChange={e => setBinance(b => ({ ...b, apiKey: e.target.value.trim() }))}
            style={{
              width: '100%', boxSizing: 'border-box',
              background: '#1c2128', border: '1px solid #30363d', borderRadius: 6,
              color: '#e6edf3', fontSize: 12, padding: '7px 10px',
              fontFamily: 'monospace',
            }}
            autoComplete="off"
            spellCheck={false}
          />
        </div>

        {/* API Secret */}
        <div style={{ marginBottom: 8 }}>
          <label style={{ fontSize: 11, color: '#8b949e', display: 'block', marginBottom: 4 }}>
            API Secret
          </label>
          <div style={{ position: 'relative' }}>
            <input
              type={showSecret ? 'text' : 'password'}
              placeholder="Paste your Binance Futures API secret…"
              value={binance.apiSecret}
              onChange={e => setBinance(b => ({ ...b, apiSecret: e.target.value.trim() }))}
              style={{
                width: '100%', boxSizing: 'border-box',
                background: '#1c2128', border: '1px solid #30363d', borderRadius: 6,
                color: '#e6edf3', fontSize: 12, padding: '7px 36px 7px 10px',
                fontFamily: 'monospace',
              }}
              autoComplete="off"
              spellCheck={false}
            />
            <button
              onClick={() => setShowSecret(s => !s)}
              style={{
                position: 'absolute', right: 8, top: '50%', transform: 'translateY(-50%)',
                background: 'none', border: 'none', cursor: 'pointer',
                fontSize: 14, color: '#8b949e', padding: 0,
              }}
              aria-label={showSecret ? 'Hide secret' : 'Show secret'}
            >
              {showSecret ? '🙈' : '👁️'}
            </button>
          </div>
        </div>

        {/* Leverage + Margin type row */}
        <div style={{ display: 'flex', gap: 10, marginBottom: 8 }}>
          <div style={{ flex: 1 }}>
            <label style={{ fontSize: 11, color: '#8b949e', display: 'block', marginBottom: 4 }}>
              Leverage
            </label>
            <select
              value={binance.leverage}
              onChange={e => setBinance(b => ({ ...b, leverage: Number(e.target.value) }))}
              style={{
                width: '100%', background: '#1c2128', border: '1px solid #30363d',
                borderRadius: 6, color: '#e6edf3', fontSize: 12, padding: '7px 10px',
              }}
            >
              {[1,2,3,5,10,15,20,25].map(l => (
                <option key={l} value={l}>{l}x</option>
              ))}
            </select>
          </div>
          <div style={{ flex: 1 }}>
            <label style={{ fontSize: 11, color: '#8b949e', display: 'block', marginBottom: 4 }}>
              Margin Type
            </label>
            <select
              value={binance.marginType}
              onChange={e => setBinance(b => ({ ...b, marginType: e.target.value as 'ISOLATED' | 'CROSSED' }))}
              style={{
                width: '100%', background: '#1c2128', border: '1px solid #30363d',
                borderRadius: 6, color: '#e6edf3', fontSize: 12, padding: '7px 10px',
              }}
            >
              <option value="ISOLATED">Isolated</option>
              <option value="CROSSED">Cross</option>
            </select>
          </div>
        </div>

        {/* Position sizing mode toggle */}
        <div style={{ marginBottom: 12 }}>
          <label style={{ fontSize: 11, color: '#8b949e', display: 'block', marginBottom: 6 }}>
            Position Sizing Mode
          </label>
          <div style={{ display: 'flex', gap: 8 }}>
            {(['capital', 'risk'] as const).map(mode => (
              <button
                key={mode}
                onClick={() => setBinance(b => ({ ...b, sizeMode: mode }))}
                style={{
                  flex: 1, padding: '8px', borderRadius: 8, fontSize: 12,
                  fontWeight: 600, cursor: 'pointer',
                  background: binance.sizeMode === mode ? 'rgba(88,166,255,0.2)' : '#0d1117',
                  border: `1px solid ${binance.sizeMode === mode ? '#58a6ff' : '#30363d'}`,
                  color: binance.sizeMode === mode ? '#58a6ff' : '#8b949e',
                }}
              >
                {mode === 'capital' ? '💰 My Capital' : '🎯 Fixed Risk'}
              </button>
            ))}
          </div>
        </div>

        {/* Capital mode */}
        {binance.sizeMode === 'capital' && (
          <div style={{ marginBottom: 10 }}>
            <label style={{ fontSize: 11, color: '#8b949e', display: 'block', marginBottom: 4 }}>
              My Capital per Trade (USDT)
            </label>
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 6 }}>
              {[5, 10, 20, 50, 100, 200].map(v => (
                <button key={v} onClick={() => setBinance(b => ({ ...b, capitalPerTrade: v }))}
                  style={{
                    padding: '5px 12px', borderRadius: 6, fontSize: 12, cursor: 'pointer',
                    background: binance.capitalPerTrade === v ? 'rgba(88,166,255,0.2)' : 'none',
                    border: `1px solid ${binance.capitalPerTrade === v ? '#58a6ff' : '#30363d'}`,
                    color: binance.capitalPerTrade === v ? '#58a6ff' : '#8b949e',
                  }}
                >${v}</button>
              ))}
            </div>
            <div style={{ fontSize: 11, color: '#484f58', padding: '6px 10px', background: '#0d1117', borderRadius: 6 }}>
              Invest <strong style={{ color: '#58a6ff' }}>${binance.capitalPerTrade}</strong> of your money
              {' '}× <strong style={{ color: '#58a6ff' }}>{binance.leverage}x</strong> leverage
              {' '}= <strong style={{ color: '#3fb950' }}>${binance.capitalPerTrade * binance.leverage}</strong> notional position
            </div>
          </div>
        )}

        {/* Risk mode */}
        {binance.sizeMode === 'risk' && (
          <div style={{ marginBottom: 10 }}>
            <label style={{ fontSize: 11, color: '#8b949e', display: 'block', marginBottom: 4 }}>
              Max Loss per Trade if SL Hits (USDT)
            </label>
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 6 }}>
              {[1, 2, 5, 10, 20, 50].map(v => (
                <button key={v} onClick={() => setBinance(b => ({ ...b, riskPerTrade: v }))}
                  style={{
                    padding: '5px 12px', borderRadius: 6, fontSize: 12, cursor: 'pointer',
                    background: binance.riskPerTrade === v ? 'rgba(248,81,73,0.2)' : 'none',
                    border: `1px solid ${binance.riskPerTrade === v ? '#f85149' : '#30363d'}`,
                    color: binance.riskPerTrade === v ? '#f85149' : '#8b949e',
                  }}
                >${v}</button>
              ))}
            </div>
            <div style={{ fontSize: 11, color: '#484f58', padding: '6px 10px', background: '#0d1117', borderRadius: 6 }}>
              If SL hits → lose max <strong style={{ color: '#f85149' }}>${binance.riskPerTrade}</strong>.
              {' '}Position size = ${binance.riskPerTrade} ÷ SL% (auto-calculated per signal)
            </div>
          </div>
        )}

        {/* Testnet toggle */}
        <div className="settings__toggle" style={{ marginBottom: 10 }}>
          <div>
            <span style={{ fontSize: 13, color: '#e6edf3' }}>Use Testnet</span>
            <div style={{ fontSize: 11, color: '#8b949e' }}>
              Safe for testing — no real funds
            </div>
          </div>
          <label className="toggle-switch">
            <input type="checkbox" checked={binance.testnet}
              onChange={e => setBinance(b => ({ ...b, testnet: e.target.checked }))}
              aria-label="Use Binance testnet" />
            <span className="toggle-slider" />
          </label>
        </div>

        {/* Test connection button */}
        <button
          onClick={handleTestConnection}
          disabled={testingConn}
          style={{
            width: '100%', padding: '9px', borderRadius: 8, fontSize: 13,
            cursor: testingConn ? 'wait' : 'pointer',
            background: 'rgba(88,166,255,0.12)',
            border: '1px solid rgba(88,166,255,0.4)',
            color: '#58a6ff', fontWeight: 600,
          }}
        >
          {testingConn ? '⏳ Testing connection…' : '🔌 Test Connection'}
        </button>

        {/* Security notice */}
        <div style={{
          fontSize: 11, color: '#484f58', marginTop: 8, padding: '6px 10px',
          background: '#161b22', borderRadius: 6, border: '1px solid #21262d',
        }}>
          🔒 Keys stored locally in browser storage only. Never sent anywhere except Binance API.
          Use <strong style={{ color: '#8b949e' }}>Futures API keys</strong> with IP whitelist enabled.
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
