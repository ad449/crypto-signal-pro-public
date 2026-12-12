import React, { useState, useEffect } from 'react';
import type { UserSettings } from '../../shared/types';
import { DEFAULT_SETTINGS } from '../../shared/types';

interface Props {
  settings: UserSettings;
  onSave:   (s: UserSettings) => void;
  onCancel: () => void;
}

const ENGINE_URL = 'http://localhost:8732';

const SettingsPanel: React.FC<Props> = ({ settings, onSave, onCancel }) => {
  const [notif,  setNotif]  = useState(settings.notificationsEnabled);
  const [sound,  setSound]  = useState(settings.soundEnabled);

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

  const save = () => {
    onSave({
      ...DEFAULT_SETTINGS,
      activePairs:         settings.activePairs,
      activeTimeframes:    settings.activeTimeframes,
      confidenceThreshold: settings.confidenceThreshold,
      notificationsEnabled: notif,
      soundEnabled:        sound,
      binance:             settings.binance,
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
                🤖 The engine automatically scans 300+ pairs × 4 timeframes (30m · 4h · 6h) using EMA Bear/Bull Pullback, RSI Confluence, Candle Reversal and Pattern strategies. ML filters every signal before it appears.
              </div>

              {/* Plan & Chart links */}
              <div style={{ marginTop: 20, display: 'flex', gap: 10, flexWrap: 'wrap' }}>
                <button
                  onClick={() => window.open(`${ENGINE_URL}/plan`, '_blank', 'noopener,noreferrer')}
                  style={{
                    padding: '8px 14px',
                    borderRadius: 8,
                    border: '1px solid #238636',
                    background: 'rgba(35,134,54,0.15)',
                    color: '#7ee787',
                    fontSize: 13,
                    fontWeight: 700,
                    cursor: 'pointer',
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: 6,
                  }}
                  title="Open full trading plan with rules, risk limits and projections"
                >
                  📊 View Trading Plan
                </button>
                <button
                  onClick={() => window.open(`${ENGINE_URL}/chart`, '_blank', 'noopener,noreferrer')}
                  style={{
                    padding: '8px 14px',
                    borderRadius: 8,
                    border: '1px solid #1f6feb',
                    background: 'rgba(31,111,235,0.15)',
                    color: '#58a6ff',
                    fontSize: 13,
                    fontWeight: 700,
                    cursor: 'pointer',
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: 6,
                  }}
                  title="Open our TradingView-like chart for open signals"
                >
                  🚀 Signal Chart
                </button>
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

      {/* ── Demo Trading ──────────────────────────────────────────────────── */}
      <div className="settings__section">
        <div className="settings__section-header">
          <span className="settings__section-icon">💹</span>
          <span className="settings__section-title">Demo Trading</span>
          <span style={{
            marginLeft: 'auto', fontSize: 10, fontWeight: 700,
            padding: '2px 8px', borderRadius: 20,
            background: 'rgba(163,113,247,0.1)',
            border: '1px solid rgba(163,113,247,0.3)',
            color: '#a371f7',
          }}>🎮 Active</span>
        </div>
        <div className="settings__section-body">
          <div className="settings__hint">
            💰 Demo account: $200 starting balance<br/>
            📊 $10 margin × 5x leverage = $50 per trade<br/>
            ✅ Real Binance prices · Fees included (0.04% per side)<br/>
            🛡️ Auto SL/TP/Trailing stop on every signal<br/><br/>
            Click 💹 in the header to open the full trading dashboard.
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
