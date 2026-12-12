import React, { useState, useEffect, useCallback, useRef } from 'react';
import browser from 'webextension-polyfill';
import type { Signal, UserSettings } from '../shared/types';
import { DEFAULT_SETTINGS } from '../shared/types';
import SignalList from './components/SignalList';
import ChartView from './components/ChartView';
import SettingsPanel from './components/SettingsPanel';
type View = 'signals' | 'chart' | 'settings';
type EngineStatus = 'online' | 'bootstrapping' | 'offline';

interface UrgentSignal extends Signal {
  isUrgent: boolean;
  detectedAt: number;
}

interface NearSignal {
  pair: string;
  timeframe: string;
  type: 'LONG' | 'SHORT';
  score: number;
  price: number;
  price_str: string;
  rsi: number;
  adx: number;
  pct_to_ema21: number;
  slope: number;
  reasons: string[];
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
  const [watchlistOpen, setWatchlistOpen]   = useState(false);
  const [nearSignals,   setNearSignals]     = useState<NearSignal[]>([]);
  const [nearLoading,   setNearLoading]     = useState(false);
  const [nearFilter,    setNearFilter]      = useState<'ALL'|'LONG'|'SHORT'>('ALL');
  const nearIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const fetchNearSignals = useCallback(async () => {
    setNearLoading(true);
    try {
      const r = await fetch('http://localhost:8732/near-signals?limit=50', { signal: AbortSignal.timeout(6000) });
      if (r.ok) {
        const d = await r.json();
        setNearSignals((d.pairs || []) as NearSignal[]);
      }
    } catch { /* engine may be bootstrapping */ }
    setNearLoading(false);
  }, []);

  // Open/close watchlist drawer + auto-refresh
  useEffect(() => {
    if (watchlistOpen) {
      fetchNearSignals();
      nearIntervalRef.current = setInterval(fetchNearSignals, 30_000);
    } else {
      if (nearIntervalRef.current) clearInterval(nearIntervalRef.current);
    }
    return () => { if (nearIntervalRef.current) clearInterval(nearIntervalRef.current); };
  }, [watchlistOpen, fetchNearSignals]);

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
              300+ pairs · 30m · 4h · 6h
            </div>
          </div>
        </div>
        <div className="header__actions">
          <button
            className="header__btn"
            onClick={() => setWatchlistOpen(o => !o)}
            title="Upcoming Signals Watchlist"
            style={{ color: '#a78bfa', borderColor: 'rgba(167,139,250,0.3)', position: 'relative' }}
          >
            👁{nearSignals.length > 0 && !watchlistOpen && (
              <span style={{
                position: 'absolute', top: -4, right: -4,
                background: '#a78bfa', color: '#0d1117',
                fontSize: 9, fontWeight: 900, borderRadius: '50%',
                width: 14, height: 14, display: 'flex', alignItems: 'center', justifyContent: 'center'
              }}>{nearSignals.length > 99 ? '99' : nearSignals.length}</span>
            )}
          </button>
          <button
            className="header__btn"
            onClick={handleDebugSignal} title="Generate test signal">
            🔔 Test
          </button>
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
            onClick={() => window.open('http://localhost:8732/chart', '_blank', 'noopener,noreferrer')}
            title="Signal Chart — candlestick chart for open signals with Entry/SL/TP"
            style={{ color: '#34d399', borderColor: 'rgba(52,211,153,0.35)' }}
          >
            🚀
          </button>
          <button
            className="header__btn"
            onClick={() => window.open('http://localhost:8732/plan', '_blank', 'noopener,noreferrer')}
            title="Trading Plan — $70 capital × 10× leverage plan with rules & projections"
            style={{ color: '#fbbf24', borderColor: 'rgba(251,191,36,0.35)' }}
          >
            📋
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

      {/* Scrollable content area */}
      <div className="app__scroll">

        {/* Trading Panel moved to full-page trader.html — click 💹 in header */}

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

      {/* ── UPCOMING SIGNALS WATCHLIST DRAWER ─────────────────────────────── */}
      <div style={{
        position: 'fixed', top: 0, right: 0, bottom: 0,
        width: watchlistOpen ? '100%' : 0,
        overflow: 'hidden',
        transition: 'width 0.25s cubic-bezier(0.4,0,0.2,1)',
        background: '#0a0e17',
        zIndex: 1000,
        display: 'flex', flexDirection: 'column',
        borderLeft: watchlistOpen ? '1px solid rgba(167,139,250,0.2)' : 'none',
      }}>
        {watchlistOpen && (
          <>
            {/* Drawer header */}
            <div style={{
              padding: '12px 14px 10px',
              background: 'linear-gradient(135deg, #0f0d1a, #150f2a)',
              borderBottom: '1px solid rgba(167,139,250,0.15)',
              display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexShrink: 0
            }}>
              <div>
                <div style={{ fontSize: 14, fontWeight: 800, color: '#a78bfa' }}>👁 Upcoming Signals</div>
                <div style={{ fontSize: 10, color: '#475569', marginTop: 2 }}>
                  {nearLoading ? 'Scanning…' : `${nearSignals.length} pairs near trigger · auto-refresh 30s`}
                </div>
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                <button onClick={fetchNearSignals} style={{
                  background: 'rgba(167,139,250,.1)', border: '1px solid rgba(167,139,250,.2)',
                  borderRadius: 6, padding: '4px 10px', color: '#a78bfa', fontSize: 11,
                  fontWeight: 700, cursor: nearLoading ? 'wait' : 'pointer'
                }}>{nearLoading ? '…' : '↻'}</button>
                <button onClick={() => setWatchlistOpen(false)} style={{
                  background: 'rgba(255,255,255,.05)', border: '1px solid rgba(255,255,255,.1)',
                  borderRadius: 6, padding: '4px 10px', color: '#94a3b8', fontSize: 12,
                  fontWeight: 700, cursor: 'pointer'
                }}>✕</button>
              </div>
            </div>

            {/* Filter tabs */}
            <div style={{
              display: 'flex', gap: 4, padding: '8px 12px',
              borderBottom: '1px solid rgba(255,255,255,.05)', flexShrink: 0,
              background: '#0d1117'
            }}>
              {(['ALL','LONG','SHORT'] as const).map(f => (
                <button key={f} onClick={() => setNearFilter(f)} style={{
                  flex: 1, padding: '5px 0', border: 'none', borderRadius: 6,
                  fontSize: 11, fontWeight: 700, cursor: 'pointer', transition: 'all .15s',
                  background: nearFilter === f
                    ? (f === 'LONG' ? 'rgba(52,211,153,.18)' : f === 'SHORT' ? 'rgba(248,113,113,.18)' : 'rgba(167,139,250,.18)')
                    : 'rgba(255,255,255,.04)',
                  color: nearFilter === f
                    ? (f === 'LONG' ? '#34d399' : f === 'SHORT' ? '#f87171' : '#a78bfa')
                    : '#475569',
                }}>
                  {f === 'ALL' ? `All (${nearSignals.length})` :
                   f === 'LONG' ? `🟢 Long (${nearSignals.filter(s=>s.type==='LONG').length})` :
                                  `🔴 Short (${nearSignals.filter(s=>s.type==='SHORT').length})`}
                </button>
              ))}
            </div>

            {/* Signal list */}
            <div style={{ flex: 1, overflowY: 'auto', padding: '8px 10px' }}>
              {nearSignals
                .filter(s => nearFilter === 'ALL' || s.type === nearFilter)
                .sort((a, b) => b.score - a.score)
                .map((s, i) => {
                  const isLong = s.type === 'LONG';
                  const scoreColor = s.score >= 90 ? '#f87171' : s.score >= 75 ? '#fbbf24' : '#a78bfa';
                  return (
                    <div key={`${s.pair}_${s.timeframe}_${i}`} style={{
                      padding: '9px 10px', marginBottom: 6, borderRadius: 8,
                      background: '#111827', border: '1px solid rgba(255,255,255,.06)',
                      transition: 'border-color .15s',
                    }}>
                      {/* Top row */}
                      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 4 }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 5 }}>
                          <span style={{ fontSize: 13, fontWeight: 800, color: '#e2e8f0' }}>
                            {s.pair.replace('USDT', '')}
                          </span>
                          <span style={{
                            fontSize: 10, fontWeight: 700, padding: '1px 6px', borderRadius: 5,
                            background: isLong ? 'rgba(52,211,153,.12)' : 'rgba(248,113,113,.12)',
                            color: isLong ? '#34d399' : '#f87171'
                          }}>{s.type}</span>
                          <span style={{ fontSize: 10, color: '#475569', padding: '1px 5px',
                            background: 'rgba(255,255,255,.04)', borderRadius: 4 }}>{s.timeframe}</span>
                        </div>
                        <div style={{ textAlign: 'right' }}>
                          <div style={{ fontSize: 12, fontWeight: 700, color: '#e2e8f0' }}>{s.price_str}</div>
                        </div>
                      </div>

                      {/* Readiness bar */}
                      <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 5 }}>
                        <div style={{ flex: 1, height: 4, borderRadius: 2, background: 'rgba(255,255,255,.07)', overflow: 'hidden' }}>
                          <div style={{
                            height: '100%', borderRadius: 2,
                            width: `${s.score}%`, background: scoreColor,
                            transition: 'width .4s'
                          }} />
                        </div>
                        <span style={{ fontSize: 10, fontWeight: 800, color: scoreColor, flexShrink: 0 }}>
                          {s.score}%
                        </span>
                      </div>

                      {/* Stats chips */}
                      <div style={{ display: 'flex', gap: 5, flexWrap: 'wrap' }}>
                        {[
                          { lbl: 'RSI',  val: s.rsi?.toFixed(0),   color: (s.rsi>=60||s.rsi<=40) ? '#fbbf24' : '#64748b' },
                          { lbl: 'ADX',  val: s.adx?.toFixed(0),   color: s.adx>=25 ? '#34d399' : '#64748b' },
                          { lbl: 'EMA',  val: `${s.pct_to_ema21?.toFixed(1)}%`, color: '#94a3b8' },
                          { lbl: 'Slp',  val: `${s.slope?.toFixed(2)}%`, color: s.slope<0 ? '#f87171' : '#34d399' },
                        ].map(({ lbl, val, color }) => (
                          <div key={lbl} style={{
                            display: 'flex', gap: 3, alignItems: 'center',
                            padding: '2px 6px', borderRadius: 5,
                            background: 'rgba(255,255,255,.04)', fontSize: 10
                          }}>
                            <span style={{ color: '#475569' }}>{lbl}</span>
                            <span style={{ color, fontWeight: 700 }}>{val}</span>
                          </div>
                        ))}
                      </div>

                      {/* Reasons */}
                      {s.reasons?.length > 0 && (
                        <div style={{ marginTop: 5, fontSize: 10, color: '#475569', lineHeight: 1.5 }}>
                          {s.reasons.slice(0, 2).join(' · ')}
                        </div>
                      )}
                    </div>
                  );
                })}

              {nearSignals.filter(s => nearFilter === 'ALL' || s.type === nearFilter).length === 0 && !nearLoading && (
                <div style={{ textAlign: 'center', padding: '40px 20px', color: '#374151' }}>
                  <div style={{ fontSize: 28, marginBottom: 10 }}>📭</div>
                  <div style={{ fontSize: 12 }}>No pairs near signal threshold right now</div>
                </div>
              )}
            </div>

            {/* Footer */}
            <div style={{
              padding: '8px 14px', borderTop: '1px solid rgba(255,255,255,.05)',
              fontSize: 10, color: '#374151', background: '#0d1117', flexShrink: 0,
              display: 'flex', justifyContent: 'space-between'
            }}>
              <span>Score = proximity to EMA21 + RSI zone + ADX + slope</span>
              <span style={{ color: '#a78bfa' }}>≥90% = imminent 🔴</span>
            </div>
          </>
        )}
      </div>
    </div>
  );
};

export default App;
