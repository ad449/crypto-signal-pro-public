import React, { useState, useEffect } from 'react';
import browser from 'webextension-polyfill';
import type { UserSettings, BinanceConfig } from '../../shared/types';
import { DEFAULT_BINANCE_CONFIG, DEFAULT_SETTINGS } from '../../shared/types';

interface Props {
  settings: UserSettings;
  onSave:   (s: UserSettings) => void;
  onCancel: () => void;
}

const ENGINE_URL = 'http://localhost:8732';

const SettingsPanel: React.FC<Props> = ({ settings, onSave, onCancel }) => {
  const [binance, setBinance] = useState<BinanceConfig>(
    settings.binance ?? DEFAULT_BINANCE_CONFIG
  );
  const [notif,  setNotif]  = useState(settings.notificationsEnabled);
  const [sound,  setSound]  = useState(settings.soundEnabled);
  const [showSecret, setShowSecret] = useState(false);
  const [testing,    setTesting]    = useState(false);
  const [connResult, setConnResult] = useState<{ ok: boolean; balance?: number; error?: string } | null>(null);

  // Engine stats (read-only display)
  const [engineInfo, setEngineInfo] = useState<{
    online: boolean; pairs: number; tfs: string[]; mlReady: boolean; oobScore: number;
  } | null>(null);

  useEffect(() => {
    let dead = false;
    const load = async () => {
      try {
        const ctrl  = new AbortController();
        const t     = setTimeout(() => ctrl.abort(), 3500);
        const [hr, mr] = await Promise.all([
          fetch(`${ENGINE_URL}/health`,    { signal: ctrl.signal }),
          fetch(`${ENGINE_URL}/ml-stats`,  { signal: ctrl.signal }),
        ]);
        clearTimeout(t);
        if (dead) return;
        const h = hr.ok ? await hr.json() : null;
        const m = mr.ok ? await mr.json() : null;
        if (h) setEngineInfo({
          online:   !h.bootstrapping,
          pairs:    h.pairs_monitored ?? 0,
          tfs:      h.timeframes ?? [],
          mlReady:  m?.model_ready   ?? false,
          oobScore: m?.oob_score     ?? 0,
        });
      } catch { /* offline */ }
    };
    load();
    return () => { dead = true; };
  }, []);

  const testConnection = async () => {
    if (!binance.apiKey || !binance.apiSecret) {
      setConnResult({ ok: false, error: 'Enter API key and secret first' });
      return;
    }
    setTesting(true); setConnResult(null);
    try {
      const r = await browser.runtime.sendMessage({
        type: 'TEST_BINANCE_CONNECTION', config: binance,
      }) as { ok: boolean; balance?: number; error?: string };
      setConnResult(r);
    } catch { setConnResult({ ok: false, error: 'Extension error' }); }
    finally { setTesting(false); }
  };

  const save = () => {
    // Backend controls pairs/TFs/confidence — save full settings keeping backend values intact
    onSave({
      ...DEFAULT_SETTINGS,
      activePairs:         settings.activePairs,
      activeTimeframes:    settings.activeTimeframes,
      confidenceThreshold: settings.confidenceThreshold,
      notificationsEnabled: notif,
      soundEnabled:        sound,
      binance,
    });
  };

  return (
    <div className="settings">

      {/* ── Engine status (read-only) ──────────────────────────────────────── */}
      <div className="settings__section">
        <div className="settings__section-header">
          <span className="settings__section-icon">⚙️</span>
          <span className="settings__section-title">Signal Engine</span>
          <span style={{
            marginLeft: 'auto', fontSize: 10, fontWeight: 700,
            padding: '2px 8px', borderRadius: 20,
            background: engineInfo?.online ? 'rgba(0,200,150,0.1)' : 'rgba(240,82,79,0.1)',
            border: `1px solid ${engineInfo?.online ? 'rgba(0,200,150,0.3)' : 'rgba(240,82,79,0.3)'}`,
            color: engineInfo?.online ? 'var(--long)' : 'var(--short)',
          }}>
            {engineInfo == null ? '⏳ Checking' : engineInfo.online ? '🟢 Online' : '🔴 Offline'}
          </span>
        </div>
        <div className="settings__section-body" style={{ gap: 8 }}>
          {engineInfo?.online ? (
            <>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 8 }}>
                {[
                  { label: 'Pairs',      value: engineInfo.pairs.toString() },
                  { label: 'Timeframes', value: engineInfo.tfs.join(' · ') || '—' },
                  { label: 'ML Model',   value: engineInfo.mlReady ? `✅ OOB ${(engineInfo.oobScore * 100).toFixed(0)}%` : '⏳ Training' },
                ].map(({ label, value }) => (
                  <div key={label} style={{ background: 'var(--bg-inset)', borderRadius: 8, padding: '8px 10px', border: '1px solid var(--border-subtle)' }}>
                    <div style={{ fontSize: 10, color: 'var(--text-muted)', textTransform: 'uppercase', letterSpacing: '0.5px', marginBottom: 4 }}>{label}</div>
                    <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--text-primary)' }}>{value}</div>
                  </div>
                ))}
              </div>
              <div className="settings__hint">
                🤖 The engine automatically scans all pairs × timeframes using RSI Reversal, EMA Pullback, Candle Reversal and Pattern strategies. ML filters signals before they appear.
              </div>
            </>
          ) : (
            <div className="settings__hint" style={{ color: 'var(--short)' }}>
              Engine offline — run: <code style={{ background: 'var(--bg-inset)', padding: '1px 5px', borderRadius: 4 }}>sudo systemctl start crypto-signal-engine</code>
            </div>
          )}
        </div>
      </div>

      {/* ── Alerts ────────────────────────────────────────────────────────── */}
      <div className="settings__section">
        <div className="settings__section-header">
          <span className="settings__section-icon">🔔</span>
          <span className="settings__section-title">Alerts</span>
        </div>
        <div className="settings__section-body">
          <div className="settings__toggle-row">
            <div>
              <div className="settings__toggle-label">Browser Notifications</div>
              <div className="settings__toggle-sub">Desktop pop-ups when a signal fires</div>
            </div>
            <label className="toggle-switch">
              <input type="checkbox" checked={notif} onChange={e => setNotif(e.target.checked)} aria-label="Notifications" />
              <span className="toggle-slider" />
            </label>
          </div>
          <div className="settings__toggle-row">
            <div>
              <div className="settings__toggle-label">Sound Alerts</div>
              <div className="settings__toggle-sub">Voice + tone on GOLDEN/SILVER signals</div>
            </div>
            <label className="toggle-switch">
              <input type="checkbox" checked={sound} onChange={e => setSound(e.target.checked)} aria-label="Sound" />
              <span className="toggle-slider" />
            </label>
          </div>
        </div>
      </div>

      {/* ── Binance Integration ───────────────────────────────────────────── */}
      <div className="settings__section">
        <div className="settings__section-header">
          <span className="settings__section-icon">🔗</span>
          <span className="settings__section-title">Binance Futures</span>
        </div>
        <div className="settings__section-body">

          {/* Connection result banner */}
          {connResult && (
            <div className={`conn-banner ${connResult.ok ? 'conn-banner--ok' : 'conn-banner--fail'}`}>
              <span style={{ fontSize: 16 }}>{connResult.ok ? '✅' : '❌'}</span>
              <div>
                <div style={{ fontWeight: 700, marginBottom: 2 }}>
                  {connResult.ok ? 'Connected successfully' : 'Connection failed'}
                </div>
                {connResult.ok && connResult.balance !== undefined && (
                  <div style={{ fontSize: 11, opacity: 0.8 }}>
                    Balance: <strong>${connResult.balance.toFixed(2)} USDT</strong>
                  </div>
                )}
                {!connResult.ok && (
                  <div style={{ fontSize: 11, opacity: 0.8 }}>{connResult.error}</div>
                )}
              </div>
            </div>
          )}

          {/* API Key */}
          <div className="settings__field">
            <label className="settings__label">API Key</label>
            <input
              className="settings__input"
              type="text"
              placeholder="Binance Futures API key…"
              value={binance.apiKey}
              onChange={e => setBinance(b => ({ ...b, apiKey: e.target.value.trim() }))}
              autoComplete="off" spellCheck={false}
            />
          </div>

          {/* API Secret */}
          <div className="settings__field">
            <label className="settings__label">API Secret</label>
            <div style={{ position: 'relative' }}>
              <input
                className="settings__input"
                type={showSecret ? 'text' : 'password'}
                placeholder="Binance Futures API secret…"
                value={binance.apiSecret}
                onChange={e => setBinance(b => ({ ...b, apiSecret: e.target.value.trim() }))}
                style={{ paddingRight: 34 }}
                autoComplete="off" spellCheck={false}
              />
              <button
                onClick={() => setShowSecret(s => !s)}
                aria-label={showSecret ? 'Hide' : 'Show'}
                style={{
                  position: 'absolute', right: 9, top: '50%', transform: 'translateY(-50%)',
                  background: 'none', border: 'none', cursor: 'pointer',
                  fontSize: 13, color: 'var(--text-muted)', padding: 0,
                }}
              >{showSecret ? '🙈' : '👁️'}</button>
            </div>
          </div>

          {/* Leverage + Margin row */}
          <div className="settings__row-2">
            <div className="settings__field">
              <label className="settings__label">Leverage</label>
              <select
                className="settings__select"
                value={binance.leverage}
                onChange={e => setBinance(b => ({ ...b, leverage: Number(e.target.value) }))}
              >
                {[1,2,3,5,10,15,20,25].map(l => (
                  <option key={l} value={l}>{l}x</option>
                ))}
              </select>
            </div>
            <div className="settings__field">
              <label className="settings__label">Margin</label>
              <select
                className="settings__select"
                value={binance.marginType}
                onChange={e => setBinance(b => ({ ...b, marginType: e.target.value as 'ISOLATED' | 'CROSSED' }))}
              >
                <option value="ISOLATED">Isolated</option>
                <option value="CROSSED">Cross</option>
              </select>
            </div>
          </div>

          {/* Size mode */}
          <div className="settings__field">
            <label className="settings__label">Position Sizing</label>
            <div className="mode-tabs">
              {(['capital', 'risk'] as const).map(m => (
                <button
                  key={m}
                  className={`mode-tab${binance.sizeMode === m ? ' mode-tab--active' : ''}`}
                  onClick={() => setBinance(b => ({ ...b, sizeMode: m }))}
                >
                  {m === 'capital' ? '💰 My Capital' : '🎯 Fixed Risk'}
                </button>
              ))}
            </div>
          </div>

          {/* Capital / Risk amounts */}
          {binance.sizeMode === 'capital' ? (
            <div className="settings__field">
              <label className="settings__label">Capital per trade (USDT)</label>
              <div className="chip-row">
                {[5, 10, 20, 50, 100, 200].map(v => (
                  <button
                    key={v}
                    className={`chip${binance.capitalPerTrade === v ? ' chip--active' : ''}`}
                    onClick={() => setBinance(b => ({ ...b, capitalPerTrade: v }))}
                  >${v}</button>
                ))}
              </div>
              <div className="settings__hint" style={{ marginTop: 6 }}>
                ${binance.capitalPerTrade} × {binance.leverage}x = <strong style={{ color: 'var(--long)' }}>${binance.capitalPerTrade * binance.leverage} notional</strong>
              </div>
            </div>
          ) : (
            <div className="settings__field">
              <label className="settings__label">Max loss if SL hits (USDT)</label>
              <div className="chip-row">
                {[1, 2, 5, 10, 20, 50].map(v => (
                  <button
                    key={v}
                    className={`chip${binance.riskPerTrade === v ? ' chip--red' : ''}`}
                    onClick={() => setBinance(b => ({ ...b, riskPerTrade: v }))}
                  >${v}</button>
                ))}
              </div>
              <div className="settings__hint" style={{ marginTop: 6 }}>
                Max loss: <strong style={{ color: 'var(--short)' }}>${binance.riskPerTrade}</strong> · position size auto-calculated per signal SL%
              </div>
            </div>
          )}

          {/* Testnet toggle */}
          <div className="settings__toggle-row">
            <div>
              <div className="settings__toggle-label">Use Testnet</div>
              <div className="settings__toggle-sub">No real funds — safe for testing</div>
            </div>
            <label className="toggle-switch">
              <input type="checkbox" checked={binance.testnet} onChange={e => setBinance(b => ({ ...b, testnet: e.target.checked }))} aria-label="Testnet" />
              <span className="toggle-slider" />
            </label>
          </div>

          {/* Test connection */}
          <button
            className="btn-test-conn"
            onClick={testConnection}
            disabled={testing}
          >
            {testing ? '⏳ Testing…' : '🔌 Test Connection'}
          </button>

          <div className="settings__hint">
            🔒 Keys stored locally. Never transmitted anywhere except Binance API.
            Use <strong>Futures</strong> API keys with IP whitelist enabled.
          </div>
        </div>
      </div>

      {/* ── Actions ───────────────────────────────────────────────────────── */}
      <div className="settings__actions">
        <button className="btn-cancel" onClick={onCancel}>Cancel</button>
        <button className="btn-save"   onClick={save}>Save Settings</button>
      </div>
    </div>
  );
};

export default SettingsPanel;
