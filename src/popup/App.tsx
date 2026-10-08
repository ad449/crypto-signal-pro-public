import React, { useState, useEffect, useCallback } from 'react';
import browser from 'webextension-polyfill';
import type { Signal, UserSettings } from '../shared/types';
import { DEFAULT_SETTINGS } from '../shared/types';
import SignalList from './components/SignalList';
import ChartView from './components/ChartView';
import SettingsPanel from './components/SettingsPanel';
import TradingPanel from './components/TradingPanel';

type View = 'signals' | 'chart' | 'settings';
type EngineStatus = 'online' | 'bootstrapping' | 'offline';

interface UrgentSignal extends Signal {
  isUrgent: boolean;
  detectedAt: number;
}

// ── Sound player — runs in popup DOM context (background can't play audio) ────
function playSignalSound(type: 'long' | 'short' | 'urgent'): void {
  try {
    // ── Voice announcement via Web Speech API ────────────────────────────────
    if ('speechSynthesis' in window) {
      window.speechSynthesis.cancel(); // stop any current speech
      const msg = new SpeechSynthesisUtterance(
        type === 'urgent' ? 'Urgent! Alert! Signal found!' :
        type === 'long'   ? 'Alert. Buy signal found.' :
                            'Alert. Sell signal found.'
      );
      msg.rate   = type === 'urgent' ? 1.3 : 1.0;
      msg.pitch  = type === 'long'   ? 1.2 : 0.8;
      msg.volume = 1.0;
      window.speechSynthesis.speak(msg);
    }

    // ── Also play a tone for extra alert ─────────────────────────────────────
    const ctx = new AudioContext();
    const playTone = (freq: number, start: number, dur: number, vol = 0.35) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.connect(gain); gain.connect(ctx.destination);
      osc.frequency.value = freq; osc.type = 'sine';
      gain.gain.setValueAtTime(0, start);
      gain.gain.linearRampToValueAtTime(vol, start + 0.02);
      gain.gain.linearRampToValueAtTime(0, start + dur);
      osc.start(start); osc.stop(start + dur + 0.05);
    };
    const t = ctx.currentTime;
    if (type === 'urgent') {
      playTone(880, t+0.00, 0.12, 0.5); playTone(660, t+0.15, 0.12, 0.5);
      playTone(880, t+0.30, 0.12, 0.5); playTone(660, t+0.45, 0.12, 0.5);
    } else if (type === 'long') {
      playTone(523, t+0.00, 0.12); playTone(659, t+0.15, 0.12); playTone(784, t+0.30, 0.2);
    } else {
      playTone(784, t+0.00, 0.12); playTone(659, t+0.15, 0.12); playTone(523, t+0.30, 0.2);
    }
    setTimeout(() => ctx.close(), 1500);
  } catch { /* ignore */ }
}

const App: React.FC = () => {
  const [view, setView] = useState<View>('signals');
  const [signals, setSignals] = useState<Signal[]>([]);
  const [selectedSignal, setSelectedSignal] = useState<Signal | null>(null);
  const [settings, setSettings] = useState<UserSettings>(DEFAULT_SETTINGS);
  const [loading, setLoading] = useState(true);
  const [wsActive, setWsActive] = useState(true);
  const [engineStatus, setEngineStatus] = useState<EngineStatus>('offline');
  const [urgentSignal, setUrgentSignal] = useState<UrgentSignal | null>(null);
  const [enginePairsMonitored, setEnginePairsMonitored] = useState<number>(0);

  // Load signals and check for pending signal from notification click
  useEffect(() => {
    const init = async () => {
      try {
        // Load signals from background
        const resp = await browser.runtime.sendMessage({ type: 'GET_SIGNALS' });
        if (resp && (resp as { signals: Signal[] }).signals) {
          setSignals((resp as { signals: Signal[] }).signals);
        }

        // Check if opened from a notification click
        const stored = await browser.storage.local.get('pendingSignalId');
        if (stored.pendingSignalId) {
          const sigId = stored.pendingSignalId as string;
          await browser.storage.local.remove('pendingSignalId');
          const detail = await browser.runtime.sendMessage({ type: 'GET_SIGNAL_DETAIL', signalId: sigId });
          if (detail) {
            setSelectedSignal((detail as { signal: Signal }).signal);
            setView('chart');
          }
        }

        // Load settings
        const settingsData = await browser.storage.sync.get('settings');
        if (settingsData.settings) {
          setSettings({ ...DEFAULT_SETTINGS, ...(settingsData.settings as UserSettings) });
        }
      } catch (err) {
        console.error('[Popup] Init error:', err);
      } finally {
        setLoading(false);
      }
    };
    init();
  }, []);

  // ── Poll for pending sounds (background stores, popup plays) ─────────────
  useEffect(() => {
    const checkSound = async () => {
      try {
        const d = await browser.storage.local.get('pendingSound') as any;
        const ps = d.pendingSound;
        if (ps && Date.now() - ps.ts < 10000) {  // only play if <10s old
          await browser.storage.local.remove('pendingSound');
          playSignalSound(ps.type as 'long' | 'short' | 'urgent');
        }
      } catch { /* ignore */ }
    };
    const t = setInterval(checkSound, 1000);
    return () => clearInterval(t);
  }, []);

  // Refresh signals + engine status periodically
  useEffect(() => {
    const interval = setInterval(async () => {
      try {
        const resp = await browser.runtime.sendMessage({ type: 'GET_SIGNALS' });
        if (resp && (resp as { signals: Signal[] }).signals) {
          setSignals((resp as { signals: Signal[] }).signals);
        }
        // Check engine status
        const statusResp = await browser.runtime.sendMessage({ type: 'GET_ENGINE_STATUS' }) as any;
        if (statusResp) {
          if (!statusResp.pythonEngineAvailable) {
            setEngineStatus('offline');
          } else if (statusResp.pythonEngineBootstrapping) {
            setEngineStatus('bootstrapping');
          } else {
            setEngineStatus('online');
          }
          if (statusResp.pairsMonitored) {
            setEnginePairsMonitored(statusResp.pairsMonitored);
          }
          // Urgent signal banner
          if (statusResp.urgentSignal) {
            setUrgentSignal(statusResp.urgentSignal as UrgentSignal);
          }
        }
      } catch {
        setWsActive(false);
        setEngineStatus('offline');
      }
    }, 5000);
    return () => clearInterval(interval);
  }, []);


  const handleApplyToTV = useCallback(async (signal: Signal) => {
    try {
      const resp = await browser.runtime.sendMessage({ type: 'APPLY_TO_TV', signal });
      if (resp && !(resp as any).success) {
        console.warn('[Popup] Apply to TV failed:', (resp as any).error);
      }
    } catch (e) {
      console.error('[Popup] Apply to TV error:', e);
    }
  }, []);


  const handleOpenPerformance = useCallback(async () => {
    await browser.tabs.create({ url: browser.runtime.getURL('performance.html') });
  }, []);

  const handleOpenDashboard = useCallback(async () => {
    await browser.tabs.create({ url: 'http://127.0.0.1:8732/dashboard' });
  }, []);

  const handleTestSound = useCallback(() => {
    playSignalSound('long');
    setTimeout(() => playSignalSound('short'), 1000);
    setTimeout(() => playSignalSound('urgent'), 2200);
  }, []);

  const handleSelectSignal = useCallback((signal: Signal) => {
    setSelectedSignal(signal);
    setView('chart');
  }, []);

  const handleBackFromChart = useCallback(() => {
    setView('signals');
    setSelectedSignal(null);
  }, []);

  const handleSaveSettings = useCallback(async (newSettings: UserSettings) => {
    setSettings(newSettings);
    await browser.runtime.sendMessage({ type: 'UPDATE_SETTINGS', settings: newSettings });
    setView('signals');
  }, []);

  const handleDebugSignal = useCallback(async () => {
    await browser.runtime.sendMessage({ type: 'DEBUG_SIGNAL' });
    setTimeout(async () => {
      const resp = await browser.runtime.sendMessage({ type: 'GET_SIGNALS' });
      if (resp && (resp as { signals: Signal[] }).signals) {
        setSignals((resp as { signals: Signal[] }).signals);
      }
    }, 500);
  }, []);

  if (loading) {
    return (
      <div className="app">
        <div className="loading">
          <div className="loading__spinner" />
          <div className="loading__text">Loading signals...</div>
        </div>
      </div>
    );
  }

  // ── Urgent signal banner helpers ───────────────────────────────────────────
  const fmt = (n: number) => n >= 1000 ? n.toLocaleString('en-US', { maximumFractionDigits: 2 }) : n >= 1 ? n.toFixed(4) : n.toFixed(6);
  const ageMin = urgentSignal ? Math.floor((Date.now() - urgentSignal.detectedAt) / 60000) : 0;

  return (
    <div className="app">
      {/* Header */}
      <div className="header">
        <div className="header__logo">
          <span className="header__logo-icon">📊</span>
          <div>
            <div className="header__title">Crypto Signal Pro</div>
            <div className="header__subtitle">
              {settings.activePairs.length} pairs · {settings.activeTimeframes.length} timeframes
            </div>
          </div>
        </div>
        <div className="header__actions">
          {view === 'signals' && (
            <button className="header__btn" onClick={handleDebugSignal} title="Generate test signal">
              🔔 Test
            </button>
          )}
          <button
            className="header__btn"
            onClick={handleTestSound}
            title="Test sound alerts"
            style={{ color: '#d29922', borderColor: 'rgba(210,153,34,0.3)' }}
          >
            🔊
          </button>
          <button
            className="header__btn"
            onClick={handleOpenPerformance}
            title="Performance Dashboard"
            style={{ color: '#ffd700', borderColor: 'rgba(255,215,0,0.3)' }}
          >
            📊
          </button>
          <button
            className="header__btn"
            onClick={handleOpenDashboard}
            title="RSI Heatmap Dashboard"
            style={{ color: '#58a6ff', borderColor: 'rgba(88,166,255,0.3)' }}
          >
            🌡
          </button>
          <button
            className="header__btn"
            onClick={async () => { await browser.tabs.create({ url: browser.runtime.getURL('trader.html') }); }}
            title="Trader Dashboard"
            style={{ color: '#3fb950', borderColor: 'rgba(63,185,80,0.3)' }}
          >
            💹
          </button>
          <button
            className="header__btn"
            onClick={() => setView(view === 'settings' ? 'signals' : 'settings')}
          >
            {view === 'settings' ? '← Back' : '⚙'}
          </button>
          <div
            className={`header__status${wsActive ? '' : ' header__status--error'}`}
            title={
              engineStatus === 'online'        ? `Engine online — scanning ${enginePairsMonitored > 0 ? enginePairsMonitored : '…'} pairs` :
              engineStatus === 'bootstrapping' ? 'Engine warming up…'                 :
                                                 'Engine offline'
            }
            style={{
              background:
                engineStatus === 'online'        ? '#3fb950' :
                engineStatus === 'bootstrapping' ? '#d29922' :
                                                   '#f85149',
              width: 10, height: 10, borderRadius: '50%',
              display: 'inline-block', marginLeft: 4,
              boxShadow: engineStatus === 'online' ? '0 0 6px #3fb950' :
                         engineStatus === 'bootstrapping' ? '0 0 6px #d29922' : 'none',
            }}
          />
        </div>
      </div>

      {/* ── URGENT SIGNAL BANNER ── */}
      {urgentSignal && (
        <div style={{
          background: urgentSignal.isUrgent
            ? 'linear-gradient(135deg, #1a0505, #2d0a0a)'
            : 'linear-gradient(135deg, #0d1f0a, #132b0d)',
          border: `2px solid ${urgentSignal.isUrgent ? '#f85149' : '#3fb950'}`,
          borderRadius: 0,
          padding: '10px 14px',
          animation: 'urgentPulse 1s ease-in-out infinite alternate',
          cursor: 'pointer',
          position: 'relative',
        }}
        onClick={() => {
          setSelectedSignal(urgentSignal as Signal);
          setView('chart');
        }}>
          <style>{`
            @keyframes urgentPulse {
              from { border-color: ${urgentSignal.isUrgent ? '#f85149' : '#3fb950'}; box-shadow: 0 0 8px ${urgentSignal.isUrgent ? '#f8514944' : '#3fb95044'}; }
              to   { border-color: ${urgentSignal.isUrgent ? '#ff7b72' : '#56d364'}; box-shadow: 0 0 16px ${urgentSignal.isUrgent ? '#f85149aa' : '#3fb950aa'}; }
            }
          `}</style>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <span style={{ fontSize: 20 }}>{urgentSignal.isUrgent ? '🚨' : '🔥'}</span>
              <div>
                <div style={{ fontSize: 13, fontWeight: 800, color: urgentSignal.isUrgent ? '#f85149' : '#3fb950', letterSpacing: 0.5 }}>
                  {urgentSignal.isUrgent ? 'URGENT' : 'HOT'} {urgentSignal.type} — {urgentSignal.pair.replace('USDT', '/USDT')}
                </div>
                <div style={{ fontSize: 11, color: '#8b949e', marginTop: 2 }}>
                  {urgentSignal.timeframe.toUpperCase()} · {urgentSignal.tier} · {urgentSignal.confidence}% · {ageMin === 0 ? 'just now' : `${ageMin}m ago`}
                </div>
              </div>
            </div>
            <div style={{ textAlign: 'right' }}>
              <div style={{ fontSize: 12, fontWeight: 700, color: '#e6edf3' }}>
                ${fmt(urgentSignal.entry)}
              </div>
              <div style={{ fontSize: 10, color: '#3fb950' }}>TP ${fmt(urgentSignal.takeProfit)}</div>
              <div style={{ fontSize: 10, color: '#f85149' }}>SL ${fmt(urgentSignal.stopLoss)}</div>
            </div>
            <button
              onClick={e => { e.stopPropagation(); setUrgentSignal(null); browser.storage.local.remove('urgentSignal').catch(() => {}); }}
              style={{ background: 'none', border: 'none', color: '#484f58', fontSize: 16, cursor: 'pointer', padding: '2px 6px' }}
            >✕</button>
          </div>
          <div style={{ marginTop: 6, display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            {(urgentSignal.reasons || []).slice(0, 3).map((r, i) => (
              <span key={i} style={{ fontSize: 10, padding: '2px 6px', borderRadius: 4,
                background: 'rgba(255,255,255,0.07)', color: '#8b949e', border: '1px solid #30363d' }}>
                {r}
              </span>
            ))}
            <span style={{ fontSize: 10, padding: '2px 8px', borderRadius: 4, fontWeight: 700,
              background: urgentSignal.isUrgent ? '#f8514922' : '#3fb95022',
              color: urgentSignal.isUrgent ? '#f85149' : '#3fb950',
              border: `1px solid ${urgentSignal.isUrgent ? '#f85149' : '#3fb950'}`,
              marginLeft: 'auto' }}>
              RR {urgentSignal.riskReward.toFixed(1)}x → tap to view
            </span>
          </div>
        </div>
      )}

      {/* Tabs — only on signals view */}
      {view === 'signals' && (
        <div className="tabs">
          <div className="tab tab--active">
            📡 Signals ({signals.length})
          </div>
          <div
            className="tab"
            onClick={() => setView('settings')}
          >
            ⚙ Settings
          </div>
        </div>
      )}

      {/* Trading Panel — account status, guard, positions, trade history */}
      {view === 'signals' && <TradingPanel />}

      {/* Views */}
      {view === 'signals' && (
        <SignalList signals={signals} onSelectSignal={handleSelectSignal} onApplyToTV={handleApplyToTV} engineStatus={engineStatus} />
      )}
      {view === 'chart' && selectedSignal && (
        <ChartView signal={selectedSignal} onBack={handleBackFromChart} />
      )}
      {view === 'settings' && (
        <SettingsPanel
          settings={settings}
          onSave={handleSaveSettings}
          onCancel={() => setView('signals')}
        />
      )}
    </div>
  );
};

export default App;
