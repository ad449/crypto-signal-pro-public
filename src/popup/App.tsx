import React, { useState, useEffect, useCallback } from 'react';
import browser from 'webextension-polyfill';
import type { Signal, UserSettings } from '../shared/types';
import { DEFAULT_SETTINGS } from '../shared/types';
import SignalList from './components/SignalList';
import SettingsPanel from './components/SettingsPanel';

type View = 'signals' | 'settings';
type EngineStatus = 'online' | 'bootstrapping' | 'offline';

const App: React.FC = () => {
  const [view, setView] = useState<View>('signals');
  const [signals, setSignals] = useState<Signal[]>([]);
  const [settings, setSettings] = useState<UserSettings>(DEFAULT_SETTINGS);
  const [loading, setLoading] = useState(true);
  const [engineStatus, setEngineStatus] = useState<EngineStatus>('offline');
  const [enginePairsMonitored, setEnginePairsMonitored] = useState<number>(0);

  // Load signals on init
  useEffect(() => {
    const init = async () => {
      try {
        const resp = await browser.runtime.sendMessage({ type: 'GET_SIGNALS' });
        if (resp && (resp as { signals: Signal[] }).signals) {
          setSignals((resp as { signals: Signal[] }).signals);
        }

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

  // Refresh signals + engine status periodically
  useEffect(() => {
    const interval = setInterval(async () => {
      try {
        const resp = await browser.runtime.sendMessage({ type: 'GET_SIGNALS' });
        if (resp && (resp as { signals: Signal[] }).signals) {
          setSignals((resp as { signals: Signal[] }).signals);
        }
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
        }
      } catch {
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
            onClick={() => setView(view === 'settings' ? 'signals' : 'settings')}
          >
            {view === 'settings' ? '← Back' : '⚙'}
          </button>
          <div
            className={`header__status`}
            title={
              engineStatus === 'online'        ? `Engine online — scanning ${enginePairsMonitored > 0 ? enginePairsMonitored : '…'} pairs` :
              engineStatus === 'bootstrapping' ? 'Engine warming up…' :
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

      {/* Scrollable content area */}
      <div className="app__scroll">
        {view === 'signals' && (
          <SignalList
            signals={signals}
            onSelectSignal={() => {}}
            onApplyToTV={handleApplyToTV}
            engineStatus={engineStatus}
          />
        )}
        {view === 'settings' && (
          <SettingsPanel />
        )}
      </div>
    </div>
  );
};

export default App;
