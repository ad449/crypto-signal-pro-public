// ─── Core OHLCV ──────────────────────────────────────────────────────────────

export interface OHLCV {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

// ─── Timeframes ───────────────────────────────────────────────────────────────

// Active timeframes — 1h blocked (14.3% WR), 15m not used in production
// Engine scans: 15m, 30m, 4h, 6h — strategies fire on 30m/4h/6h only
export type Timeframe = '30m' | '4h' | '6h' | '15m' | '1m' | '5m' | '1h' | '1d';

export const TIMEFRAME_LABELS: Record<Timeframe, string> = {
  '30m':'30 Min','4h':'4 Hour','6h':'6 Hour','15m':'15 Min',
  '1m':'1 Min','5m':'5 Min','1h':'1 Hour','1d':'1 Day',
};

export const TF_TO_TV: Record<Timeframe, string> = {
  '30m':'30','4h':'240','6h':'360','15m':'15',
  '1m':'1','5m':'5','1h':'60','1d':'1D',
};

// Engine monitors 300+ USDT pairs dynamically — CryptoPair accepts any string
export type CryptoPair = string;

export const DEFAULT_TIMEFRAMES: Timeframe[] = ['30m', '4h', '6h'];

// ─── Signal Tier ─────────────────────────────────────────────────────────────
/**
 * Three-tier EMA cascade system:
 *
 * NORMAL — EMA7 crosses EMA21          → early warning, trend beginning to shift
 * SILVER — EMA21 crosses EMA50         → confirmed trend change, good entry
 * GOLDEN — EMA21+EMA50 both cross      → major trend reversal, highest confidence
 *          EMA100 AND EMA200
 */
export type SignalTier = 'NORMAL' | 'SILVER' | 'GOLDEN';

export const TIER_LABELS: Record<SignalTier, string> = {
  NORMAL: '⚡ Normal',
  SILVER: '🥈 Silver',
  GOLDEN: '🏆 Golden',
};

// ─── Technical Indicators ────────────────────────────────────────────────────

export interface IndicatorResult {
  ema7:   number[];
  ema21:  number[];
  ema50:  number[];
  ema100: number[];
  ema200: number[];
  rsi:    number[];
  macd:   MACDResult;
  atr:    number[];
  supportResistanceLevels: SupportResistanceLevel[];
  trendLines: TrendLine[];
}

export interface MACDResult {
  macd:      number[];
  signal:    number[];
  histogram: number[];
}

export interface SupportResistanceLevel {
  price:    number;
  strength: number;
  type:     'support' | 'resistance';
}

export interface TrendLine {
  slope:      number;
  intercept:  number;
  startIndex: number;
  endIndex:   number;
  type:       'uptrend' | 'downtrend';
  r2:         number;
}

// ─── Signal ───────────────────────────────────────────────────────────────────

export type SignalType = 'LONG' | 'SHORT';

export interface Signal {
  id:         string;
  pair:       CryptoPair;
  timeframe:  Timeframe;
  type:       SignalType;
  tier:       SignalTier;
  confidence: number;           // 0–100

  reasons:    string[];
  entry:      number;
  stopLoss:   number;
  takeProfit: number;
  riskReward: number;

  // ── Trailing stop (from RSI confluence strategy) ──────────────────────────
  // trailActivate: absolute price level where trailing kicks in
  // trailDistance: price gap the trail SL sits below the running peak
  // trailActivateR / trailDistanceR: same values expressed in R units
  trailActivate?:  number;
  trailDistance?:  number;
  trailActivateR?: number;
  trailDistanceR?: number;

  timestamp:  number;
  candleTime: number;

  indicators: {
    rsi:          number;
    emaStack:     string;
    macdCross:    boolean;
    nearLevel:    SupportResistanceLevel | null;
    // Extended fields from RSI confluence strategy
    rsi_4h?:      number | null;
    rsi_1d?:      number | null;
    patterns?:    string[];    // e.g. ["🔨 Hammer", "🟢 Bullish Engulfing"]
    fvg?:         string | null;  // Fair Value Gap description or null
    patternScore?: number;
    fvgScore?:    number;
    structScore?: number;
  };
}

// ─── Worker Messages ──────────────────────────────────────────────────────────

export interface WorkerRequest {
  id:        string;
  type:      'ANALYZE';
  pair:      CryptoPair;
  timeframe: Timeframe;
  candles:   OHLCV[];
}

export interface WorkerResponse {
  id:         string;
  type:       'RESULT' | 'ERROR';
  pair:       CryptoPair;
  timeframe:  Timeframe;
  indicators?: IndicatorResult;
  signals?:    Signal[];
  error?:      string;
}

// ─── Background ↔ Popup Messages ─────────────────────────────────────────────

export interface GetSignalsRequest   { type: 'GET_SIGNALS'; }
export interface GetSignalsResponse  { signals: Signal[]; }

export interface GetCandlesRequest   { type: 'GET_CANDLES'; pair: CryptoPair; timeframe: Timeframe; }
export interface GetCandlesResponse  { candles: OHLCV[]; indicators: IndicatorResult | null; }

export interface GetSignalDetailRequest  { type: 'GET_SIGNAL_DETAIL'; signalId: string; }
export interface GetSignalDetailResponse { signal: Signal; candles: OHLCV[]; indicators: IndicatorResult; }

export interface UpdateSettingsRequest { type: 'UPDATE_SETTINGS'; settings: UserSettings; }
export interface DebugSignalRequest    { type: 'DEBUG_SIGNAL'; }
export interface GetStatusRequest      { type: 'GET_STATUS'; }

export interface ApplyToTVRequest {
  type:   'APPLY_TO_TV';
  signal: Signal;
}
export interface ApplyToTVResponse {
  success: boolean;
  error?:  string;
}

export interface TVDrawRequest {
  type:   'TV_DRAW_POSITION';
  signal: Signal;
}
export interface TVDrawResponse {
  success: boolean;
  error?:  string;
}

// ─── Binance Trading ──────────────────────────────────────────────────────────

export interface TradeRequest {
  type:   'TRADE_ON_BINANCE';
  signal: Signal;
  params: TradeParams;
}

export interface TradeParams {
  positionSize: number;   // USDT notional (auto-calculated from riskPerTrade / SL%)
  leverage:     number;
  marginType:   'ISOLATED' | 'CROSSED';
}

export interface TradeResponse {
  success:       boolean;
  orderId?:      string;
  error?:        string;
  filledPrice?:  number;
  positionSize?: number;
}

export interface GetBinanceBalanceRequest  { type: 'GET_BINANCE_BALANCE'; }
export interface GetBinanceBalanceResponse { balance: number; error?: string; }

export interface GetOpenPositionsRequest   { type: 'GET_OPEN_POSITIONS'; }
export interface GetOpenPositionsResponse  { positions: BinancePosition[]; error?: string; }

export interface BinancePosition {
  symbol:        string;
  side:          'LONG' | 'SHORT';
  entryPrice:    number;
  markPrice:     number;
  positionAmt:   number;
  unrealizedPnl: number;
  leverage:      number;
  marginType:    string;
}


// ─── Signal Performance Tracking ─────────────────────────────────────────────

export type OutcomeStatus = 'PENDING' | 'WIN' | 'LOSS' | 'EXPIRED';

export interface SignalOutcome {
  signal:        Signal;
  status:        OutcomeStatus;
  openedAt:      number;   // timestamp signal fired
  closedAt?:     number;   // timestamp outcome resolved
  closePrice?:   number;   // price at resolution
  rrAchieved?:   number;   // actual R:R achieved (positive = win, negative = loss)
  maxDrawdown?:  number;   // max adverse excursion as % of SL distance
  maxRunup?:     number;   // max favorable excursion as % of TP distance
  source:        'forward' | 'backtest';
}

export interface PerformanceStats {
  totalSignals:    number;
  wins:            number;
  losses:          number;
  pending:         number;
  expired:         number;
  winRate:         number;   // 0-100
  avgRRAchieved:   number;
  avgRRTarget:     number;
  profitFactor:    number;   // total wins / total losses (in R units)
  netR?:           number;   // total R gained (wins) minus total R lost
  avgRRLoss?:      number;   // avg R on losses (negative)
  bestPair:        string;
  bestTimeframe:   string;
  bestTier:        string;
  avgConfidence:   number;
  byPair:          Record<string, { wins: number; losses: number; winRate: number }>;
  byTimeframe:     Record<string, { wins: number; losses: number; winRate: number }>;
  byTier:          Record<string, { wins: number; losses: number; winRate: number }>;
  byType:          Record<string, { wins: number; losses: number; winRate: number }>;
  last30Days:      SignalOutcome[];
  equityCurve:     { date: string; cumR: number }[];
}

export interface GetPerformanceRequest  { type: 'GET_PERFORMANCE'; }
export interface GetPerformanceResponse { stats: PerformanceStats; outcomes: SignalOutcome[]; }

export interface RunBacktestRequest   { type: 'RUN_BACKTEST'; }
export interface RunBacktestResponse  { success: boolean; added: number; error?: string; }

export interface ClearPerformanceRequest { type: 'CLEAR_PERFORMANCE'; }

export type BackgroundRequest =
  | GetSignalsRequest
  | GetCandlesRequest
  | GetSignalDetailRequest
  | UpdateSettingsRequest
  | DebugSignalRequest
  | GetStatusRequest
  | ApplyToTVRequest
  | GetPerformanceRequest
  | RunBacktestRequest
  | ClearPerformanceRequest
  | TradeRequest
  | GetBinanceBalanceRequest
  | GetOpenPositionsRequest
  | { type: 'GET_ENGINE_STATUS' }
  | { type: 'TV_CONTENT_READY' }
  | { type: 'OPEN_PERFORMANCE' }
  | { type: 'TEST_BINANCE_CONNECTION'; apiKey: string; apiSecret: string; testnet?: boolean };

// ─── Market Regime ───────────────────────────────────────────────────────────

export type MarketRegime =
  | 'TRENDING_BULL'
  | 'RECOVERING'
  | 'RANGING'
  | 'WEAKENING'
  | 'TRENDING_BEAR'
  | 'UNKNOWN';

export type SignalBias = 'LONG' | 'SHORT' | 'NEUTRAL';

export interface MarketPulseIndicators {
  rsi_4h:           number;
  rsi_6h:           number;
  adx:              number;
  ema200_slope:     number;   // % over 10 daily bars
  macd_hist:        number;
  vol_ratio:        number;
  pct_vs_ema20_4h:  number;
  pct_vs_ema50_4h:  number;
  pct_vs_ema20_1d:  number;
  pct_vs_ema50_1d:  number;
}

export interface MarketPulse {
  regime:          MarketRegime;
  regime_label:    string;        // e.g. "Trending Bear"
  regime_emoji:    string;        // e.g. "🐻"
  regime_color:    string;        // hex color for UI
  confidence:      number;        // 50–100
  signal_bias:     SignalBias;
  what_it_means:   string;        // plain-English one-liner

  bullish:         boolean;
  market_trend:    'bullish' | 'bearish';
  active_mode:     'LONG' | 'SHORT';
  btc_price:       number;

  indicators:      Partial<MarketPulseIndicators>;
  scores:          Partial<Record<MarketRegime, number>>;
  timestamp:       number;
}

// ─── User Settings ────────────────────────────────────────────────────────────

export interface BinanceConfig {
  apiKey:          string;
  apiSecret:       string;
  testnet:         boolean;
  leverage:        number;
  marginType:      'ISOLATED' | 'CROSSED';
  // ── Position sizing mode ──────────────────────────────────────────────────
  // 'risk'    → max $ to lose if SL hits. Position = riskPerTrade ÷ SL%
  // 'capital' → $ of own money to invest. Position = capitalPerTrade × leverage
  sizeMode:        'risk' | 'capital';
  riskPerTrade:    number;    // used when sizeMode='risk'    e.g. $1 → lose max $1 if SL hits
  capitalPerTrade: number;    // used when sizeMode='capital' e.g. $20 × 5x = $100 notional
}

export interface UserSettings {
  activePairs:          CryptoPair[];
  activeTimeframes:     Timeframe[];
  confidenceThreshold:  number;
  notificationsEnabled: boolean;
  soundEnabled:         boolean;
  binance:              BinanceConfig;
}

export const DEFAULT_BINANCE_CONFIG: BinanceConfig = {
  apiKey:          '',
  apiSecret:       '',
  testnet:         false,
  leverage:        5,
  marginType:      'ISOLATED',
  sizeMode:        'capital',
  riskPerTrade:    1,
  capitalPerTrade: 10,
};

export const DEFAULT_SETTINGS: UserSettings = {
  activePairs:          [],
  activeTimeframes:     DEFAULT_TIMEFRAMES,
  confidenceThreshold:  60,
  notificationsEnabled: true,
  soundEnabled:         false,
  binance:              DEFAULT_BINANCE_CONFIG,
};

export function makeCandleKey(pair: CryptoPair, tf: Timeframe): string {
  return `${pair}_${tf}`;
}
