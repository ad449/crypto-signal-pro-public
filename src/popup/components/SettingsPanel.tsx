import React, { useEffect, useState } from 'react';

interface Props {}

const ENGINE_URL = 'http://localhost:8732';

const SettingsPanel: React.FC<Props> = () => {
  const [engineInfo, setEngineInfo] = useState<{
    online: boolean; pairs: number; tfs: string[]; mlReady: boolean; oobScore: number;
  } | null>(null);

  useEffect(() => {
    let dead = false;
    const load = async () => {
      try {
        const ctrl = new AbortController();
        const t = setTimeout(() => ctrl.abort(), 3500);
        const [hr, mr] = await Promise.all([
          fetch(`${ENGINE_URL}/health`,   { signal: ctrl.signal }),
          fetch(`${ENGINE_URL}/ml-stats`, { signal: ctrl.signal }),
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

  return (
    <div className="settings">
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
            </>
          ) : (
            <div className="settings__hint" style={{ color: 'var(--short)' }}>
              Engine offline — run: <code style={{ background: 'var(--bg-inset)', padding: '1px 5px', borderRadius: 4 }}>sudo systemctl start crypto-signal-engine</code>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};

export default SettingsPanel;
