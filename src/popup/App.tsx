import React, { useState, useEffect, useCallback } from 'react';
import browser from 'webextension-polyfill';
import type { Signal, UserSettings } from '../shared/types';
import { DEFAULT_SETTINGS } from '../shared/types';
import SignalList from './components/SignalList';
import ChartView from './components/ChartView';
import SettingsPanel from './components/SettingsPanel';

type View = 'signals' | 'chart' | 'settings';

type EngineStatus = 'online' | 'bootstrapping' | 'offline';

const App: React.FC = () => {
  const [view, setView] = useState<View>('signals');
  const [signals, setSignals] = useState<Signal[]>([]);
  const [selectedSignal, setSelectedSignal] = useState<Signal | null>(null);
  const [settings, setSettings] = useState<UserSettings>(DEFAULT_SETTINGS);
  const [loading, setLoading] = useState(true);
  const [wsActive, setWsActive] = useState(true);
  const [engineStatus, setEngineStatus] = useState<EngineStatus>('offline');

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
            onClick={handleOpenPerformance}
            title="Performance Dashboard"
            style={{ color: '#ffd700', borderColor: 'rgba(255,215,0,0.3)' }}
          >
            📊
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
              engineStatus === 'online'        ? 'Engine online — scanning 140 pairs' :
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
