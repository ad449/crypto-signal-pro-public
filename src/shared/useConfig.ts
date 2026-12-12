/**
 * useConfig — fetches /config from the engine once per session.
 * All thresholds, strategy metadata, feature flags, and UI labels
 * come from the server. Zero hardcoding in the extension.
 *
 * Usage:
 *   const { config, loading } = useConfig();
 *   const thresh = config?.ml?.threshold ?? 0.55;
 */

import { useState, useEffect, useRef } from 'react';

const ENGINE_URL = 'http://localhost:8732';
const CACHE_TTL  = 5 * 60 * 1000;   // re-fetch every 5 minutes

export interface StrategyInfo {
  active:     boolean;
  timeframes: string[];
  min_conf:   number;
  wr:         number;
  note:       string;
}

export interface EngineConfig {
  ml: {
    threshold:        number;
    threshold_spike:  number;
    threshold_fvg:    number;
    threshold_ema_pb: number;
    model_samples:    number;
    model_wr:         number;
    model_status:     string;
  };
  strategies: Record<string, StrategyInfo>;
  signal_display: {
    ml_color_high:      number;
    ml_color_mid:       number;
    conf_dead_zone_lo:  number;
    conf_dead_zone_hi:  number;
    no_ml_strategies:   string[];
  };
  trading: {
    capital:        number;
    leverage:       number;
    margin_pct:     number;
    max_concurrent: number;
    daily_loss_pct: number;
    daily_tp_pct:   number;
    paper_mode:     boolean;
  };
  ui: {
    app_name:     string;
    version_note: string;
    engine_url:   string;
  };
  features: Record<string, boolean>;
}

// Module-level cache so all components share one fetch
let _cache: EngineConfig | null = null;
let _fetchedAt = 0;
let _promise: Promise<EngineConfig | null> | null = null;

async function fetchConfig(): Promise<EngineConfig | null> {
  if (_cache && Date.now() - _fetchedAt < CACHE_TTL) return _cache;
  if (_promise) return _promise;

  _promise = fetch(`${ENGINE_URL}/config`, { signal: AbortSignal.timeout(4000) })
    .then(r => r.json())
    .then((data: EngineConfig) => {
      _cache     = data;
      _fetchedAt = Date.now();
      _promise   = null;
      return data;
    })
    .catch(() => {
      _promise = null;
      return _cache;   // return stale cache on error
    });

  return _promise;
}

// Force a refresh (called after engine restart, settings change, etc.)
export function invalidateConfig() {
  _cache     = null;
  _fetchedAt = 0;
  _promise   = null;
}

export function useConfig() {
  const [config,  setConfig]  = useState<EngineConfig | null>(_cache);
  const [loading, setLoading] = useState(!_cache);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    if (_cache && Date.now() - _fetchedAt < CACHE_TTL) {
      setConfig(_cache);
      setLoading(false);
      return;
    }
    setLoading(true);
    fetchConfig().then(cfg => {
      if (mounted.current) {
        setConfig(cfg);
        setLoading(false);
      }
    });
    return () => { mounted.current = false; };
  }, []);

  // Convenience helpers (safe defaults if engine offline)
  const mlThreshold    = config?.ml?.threshold        ?? 0.55;
  const mlThreshSpike  = config?.ml?.threshold_spike  ?? 0.70;
  const noMlStrategies = new Set(config?.signal_display?.no_ml_strategies ?? ['VOLUME_SPIKE_PUMP','BREAKOUT_LONG']);
  const paperMode      = config?.trading?.paper_mode  ?? true;

  const mlColor = (score: number) => {
    const hi  = config?.signal_display?.ml_color_high ?? 0.70;
    const mid = config?.signal_display?.ml_color_mid  ?? 0.55;
    if (score >= hi)  return '#34d399';
    if (score >= mid) return '#fbbf24';
    return '#f87171';
  };

  const activeStrategies = Object.entries(config?.strategies ?? {})
    .filter(([, s]) => s.active)
    .map(([name, s]) => ({ name, ...s }));

  const disabledStrategies = Object.entries(config?.strategies ?? {})
    .filter(([, s]) => !s.active)
    .map(([name, s]) => ({ name, ...s }));

  return {
    config,
    loading,
    mlThreshold,
    mlThreshSpike,
    noMlStrategies,
    paperMode,
    mlColor,
    activeStrategies,
    disabledStrategies,
  };
}
