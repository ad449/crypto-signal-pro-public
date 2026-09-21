/**
 * binanceApi.ts — Binance Futures REST API service
 *
 * Handles:
 *   1. HMAC-SHA256 request signing
 *   2. Place market order (entry)
 *   3. Place stop-loss order (STOP_MARKET)
 *   4. Place take-profit order (TAKE_PROFIT_MARKET)
 *   5. Place trailing stop order (TRAILING_STOP_MARKET)
 *   6. Set leverage + margin type
 *   7. Get account balance
 *   8. Get open positions
 *
 * Flow when user clicks "Trade on Binance":
 *   setLeverage() → setMarginType() → placeMarketOrder() →
 *   placeStopLoss() → placeTakeProfit() → placeTrailingStop()
 */

import type { Signal, BinanceConfig, BinancePosition } from '../shared/types';

// ── Endpoints ─────────────────────────────────────────────────────────────────
const LIVE_BASE    = 'https://fapi.binance.com';
const TESTNET_BASE = 'https://testnet.binancefuture.com';

function base(cfg: BinanceConfig): string {
  return cfg.testnet ? TESTNET_BASE : LIVE_BASE;
}

// ── HMAC-SHA256 signing ───────────────────────────────────────────────────────
async function hmacSha256(secret: string, message: string): Promise<string> {
  const enc     = new TextEncoder();
  const keyData = enc.encode(secret);
  const msgData = enc.encode(message);
  const key = await crypto.subtle.importKey(
    'raw', keyData, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign'],
  );
  const sig  = await crypto.subtle.sign('HMAC', key, msgData);
  return Array.from(new Uint8Array(sig))
    .map(b => b.toString(16).padStart(2, '0'))
    .join('');
}

// ── Signed request helper ─────────────────────────────────────────────────────
async function signedRequest(
  cfg: BinanceConfig,
  method: 'GET' | 'POST' | 'PUT' | 'DELETE',
  path: string,
  params: Record<string, string | number | boolean> = {},
): Promise<any> {
  const timestamp = Date.now();
  const allParams = { ...params, timestamp, recvWindow: 5000 };

  // Build query string
  const qs = Object.entries(allParams)
    .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`)
    .join('&');

  const signature = await hmacSha256(cfg.apiSecret, qs);
  const fullQs    = `${qs}&signature=${signature}`;

  const url = method === 'GET' || method === 'DELETE'
    ? `${base(cfg)}${path}?${fullQs}`
    : `${base(cfg)}${path}`;

  const body = method === 'POST' || method === 'PUT' ? fullQs : undefined;

  const ctrl  = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 10000);

  try {
    const resp = await fetch(url, {
      method,
      headers: {
        'X-MBX-APIKEY': cfg.apiKey,
        ...(body ? { 'Content-Type': 'application/x-www-form-urlencoded' } : {}),
      },
      body,
      signal: ctrl.signal,
    });
    clearTimeout(timer);

    const data = await resp.json();
    if (!resp.ok) {
      const msg = data?.msg ?? `HTTP ${resp.status}`;
      throw new BinanceError(msg, data?.code ?? resp.status);
    }
    return data;
  } catch (e) {
    clearTimeout(timer);
    throw e;
  }
}

// ── Custom error ──────────────────────────────────────────────────────────────
export class BinanceError extends Error {
  code: number;
  constructor(message: string, code: number) {
    super(message);
    this.name  = 'BinanceError';
    this.code  = code;
  }
}

// ── Precision helpers ─────────────────────────────────────────────────────────
// Binance requires prices/quantities to match exact lot size / tick size
// We fetch exchange info once and cache it.
const _exchangeInfoCache: Map<string, { pricePrecision: number; quantityPrecision: number; tickSize: number }> = new Map();

async function getSymbolPrecision(
  cfg: BinanceConfig, symbol: string,
): Promise<{ pricePrecision: number; quantityPrecision: number; tickSize: number }> {
  if (_exchangeInfoCache.has(symbol)) return _exchangeInfoCache.get(symbol)!;

  try {
    const resp = await fetch(`${base(cfg)}/fapi/v1/exchangeInfo`, {
      signal: AbortSignal.timeout(8000),
    });
    const data = await resp.json();
    const sym  = data.symbols?.find((s: any) => s.symbol === symbol);
    if (!sym) throw new Error(`Symbol ${symbol} not found`);

    const priceFilter    = sym.filters?.find((f: any) => f.filterType === 'PRICE_FILTER');
    const lotFilter      = sym.filters?.find((f: any) => f.filterType === 'LOT_SIZE');
    const tickSize       = parseFloat(priceFilter?.tickSize ?? '0.01');
    const pricePrecision = sym.pricePrecision ?? 2;
    const quantityPrecision = sym.quantityPrecision ?? 3;

    const result = { pricePrecision, quantityPrecision, tickSize };
    _exchangeInfoCache.set(symbol, result);
    return result;
  } catch {
    // Fallback defaults
    return { pricePrecision: 2, quantityPrecision: 3, tickSize: 0.01 };
  }
}

function roundToTickSize(price: number, tickSize: number): number {
  return Math.round(price / tickSize) * tickSize;
}

function roundQty(qty: number, precision: number): number {
  const factor = Math.pow(10, precision);
  return Math.floor(qty * factor) / factor;
}

// ── 1. Set leverage ───────────────────────────────────────────────────────────
export async function setLeverage(
  cfg: BinanceConfig, symbol: string, leverage: number,
): Promise<void> {
  await signedRequest(cfg, 'POST', '/fapi/v1/leverage', { symbol, leverage });
}

// ── 2. Set margin type ────────────────────────────────────────────────────────
export async function setMarginType(
  cfg: BinanceConfig, symbol: string, marginType: 'ISOLATED' | 'CROSSED',
): Promise<void> {
  try {
    await signedRequest(cfg, 'POST', '/fapi/v1/marginType', { symbol, marginType });
  } catch (e: any) {
    // Code -4046 = "No need to change margin type" → ignore
    if (e?.code === -4046) return;
    throw e;
  }
}

// ── 3. Get current mark price ─────────────────────────────────────────────────
async function getMarkPrice(cfg: BinanceConfig, symbol: string): Promise<number> {
  const resp = await fetch(`${base(cfg)}/fapi/v1/premiumIndex?symbol=${symbol}`, {
    signal: AbortSignal.timeout(5000),
  });
  const data = await resp.json();
  return parseFloat(data.markPrice ?? '0');
}

// ── 4. Calculate position quantity ────────────────────────────────────────────
//
// Mode A — 'capital': user invests $X of own money × leverage = notional
//   qty = (capitalPerTrade × leverage) / entryPrice
//   e.g. $20 × 5x = $100 notional → qty at $0.058 = 1724 coins
//
// Mode B — 'risk': user sets max loss if SL hits
//   notional = riskPerTrade / SL%
//   qty = notional / entryPrice
//   e.g. $1 risk / 0.8% SL = $125 notional → qty at $0.058 = 2155 coins
//
export function calcPositionSize(
  cfg:        BinanceConfig,
  entryPrice: number,
  stopLoss:   number,
  quantityPrecision: number,
): { qty: number; notional: number; marginUsed: number } {
  let notional: number;

  if (cfg.sizeMode === 'capital') {
    // User invests capitalPerTrade of own money, leverage multiplies it
    notional = cfg.capitalPerTrade * cfg.leverage;
  } else {
    // Risk mode: size position so that SL hit = riskPerTrade
    const slDist = Math.abs(entryPrice - stopLoss);
    const slPct  = slDist / entryPrice;
    if (slPct <= 0) return { qty: 0, notional: 0, marginUsed: 0 };
    notional = cfg.riskPerTrade / slPct;
  }

  const qty       = roundQty(notional / entryPrice, quantityPrecision);
  const marginUsed = notional / cfg.leverage;   // actual USDT used from balance

  return { qty, notional, marginUsed };
}

// ── 5. Place market entry order ───────────────────────────────────────────────
export async function placeMarketOrder(
  cfg: BinanceConfig,
  symbol:   string,
  side:     'BUY' | 'SELL',
  quantity: number,
): Promise<{ orderId: string; filledPrice: number }> {
  const data = await signedRequest(cfg, 'POST', '/fapi/v1/order', {
    symbol,
    side,
    type:     'MARKET',
    quantity: String(quantity),
  });
  return {
    orderId:     String(data.orderId),
    filledPrice: parseFloat(data.avgPrice ?? data.price ?? '0'),
  };
}

// ── 6. Place stop-loss order (STOP_MARKET) ────────────────────────────────────
export async function placeStopLoss(
  cfg:        BinanceConfig,
  symbol:     string,
  side:       'BUY' | 'SELL',   // opposite of entry (LONG entry → SELL stop)
  stopPrice:  number,
  quantity:   number,
  pricePrecision: number,
  tickSize:   number,
): Promise<string> {
  const roundedStop = roundToTickSize(stopPrice, tickSize).toFixed(pricePrecision);
  const data = await signedRequest(cfg, 'POST', '/fapi/v1/order', {
    symbol,
    side,
    type:              'STOP_MARKET',
    stopPrice:         roundedStop,
    quantity:          String(quantity),
    closePosition:     'true',
    timeInForce:       'GTC',
    workingType:       'MARK_PRICE',
    priceProtect:      'true',
  });
  return String(data.orderId);
}

// ── 7. Place take-profit order (TAKE_PROFIT_MARKET) ───────────────────────────
export async function placeTakeProfit(
  cfg:        BinanceConfig,
  symbol:     string,
  side:       'BUY' | 'SELL',
  stopPrice:  number,
  quantity:   number,
  pricePrecision: number,
  tickSize:   number,
): Promise<string> {
  const roundedStop = roundToTickSize(stopPrice, tickSize).toFixed(pricePrecision);
  const data = await signedRequest(cfg, 'POST', '/fapi/v1/order', {
    symbol,
    side,
    type:              'TAKE_PROFIT_MARKET',
    stopPrice:         roundedStop,
    quantity:          String(quantity),
    closePosition:     'true',
    timeInForce:       'GTC',
    workingType:       'MARK_PRICE',
    priceProtect:      'true',
  });
  return String(data.orderId);
}

// ── 8. Place trailing stop order (TRAILING_STOP_MARKET) ───────────────────────
// callbackRate: percentage the trail follows (e.g. 1.0 = 1%)
// activationPrice: price at which trailing becomes active
export async function placeTrailingStop(
  cfg:             BinanceConfig,
  symbol:          string,
  side:            'BUY' | 'SELL',
  quantity:        number,
  activationPrice: number,
  callbackRate:    number,      // 0.1 – 5.0 (Binance minimum is 0.1%)
  pricePrecision:  number,
  tickSize:        number,
): Promise<string> {
  const roundedAct = roundToTickSize(activationPrice, tickSize).toFixed(pricePrecision);
  // Binance requires callbackRate between 0.1 and 5.0
  const safeRate   = Math.max(0.1, Math.min(5.0, parseFloat(callbackRate.toFixed(1))));

  const data = await signedRequest(cfg, 'POST', '/fapi/v1/order', {
    symbol,
    side,
    type:                 'TRAILING_STOP_MARKET',
    quantity:             String(quantity),
    activationPrice:      roundedAct,
    callbackRate:         String(safeRate),
    workingType:          'MARK_PRICE',
    closePosition:        'false',
  });
  return String(data.orderId);
}

// ── 9. Cancel all open orders (cleanup if needed) ─────────────────────────────
export async function cancelAllOrders(
  cfg: BinanceConfig, symbol: string,
): Promise<void> {
  await signedRequest(cfg, 'DELETE', '/fapi/v1/allOpenOrders', { symbol });
}

// ── 10. Get futures account balance ──────────────────────────────────────────
// ── 11+. getFuturesBalance and getOpenPositions now route through Python engine
// (defined below alongside executeTradeFromSignal)

// ── 12. MASTER FUNCTION — Place full trade via Python engine ──────────────────
// Routes to engine /trade endpoint which uses python-binance SDK
// API keys never leave localhost — only stored in Python engine memory
const PYTHON_ENGINE_URL = 'http://localhost:8732';

export async function executeTradeFromSignal(
  cfg:    BinanceConfig,
  signal: Signal,
): Promise<{
  success:       boolean;
  orderId?:      string;
  filledPrice?:  number;
  positionSize?: number;
  notional?:     number;
  marginUsed?:   number;
  leverage?:     number;
  slOrderId?:    string;
  tpOrderId?:    string;
  trailOrderId?: string;
  error?:        string;
}> {
  if (!cfg?.apiKey || !cfg?.apiSecret) {
    return { success: false, error: 'API key not configured. Go to Settings → Binance.' };
  }
  try {
    const ctrl  = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 30000);
    const resp  = await fetch(`${PYTHON_ENGINE_URL}/trade`, {
      method:  'POST',
      headers: { 'Content-Type': 'application/json' },
      body:    JSON.stringify({ signal, config: cfg }),
      signal:  ctrl.signal,
    });
    clearTimeout(timer);
    if (!resp.ok) {
      const err = await resp.text();
      return { success: false, error: `Engine error ${resp.status}: ${err}` };
    }
    const data = await resp.json() as any;
    return {
      success:      data.success,
      orderId:      data.orderId,
      filledPrice:  data.filledPrice,
      positionSize: data.qty,
      notional:     data.notional,
      marginUsed:   data.marginUsed,
      leverage:     data.leverage,
      slOrderId:    data.slOrderId,
      tpOrderId:    data.tpOrderId,
      trailOrderId: data.trailOrderId,
      error:        data.error,
    };
  } catch (e: any) {
    return { success: false, error: e?.message ?? 'Engine unreachable' };
  }
}

// ── 13. Test connectivity via Python engine ───────────────────────────────────
export async function testConnection(cfg: BinanceConfig): Promise<{
  ok: boolean; balance?: number; error?: string;
}> {
  try {
    const ctrl  = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 10000);
    const resp  = await fetch(`${PYTHON_ENGINE_URL}/test-connection`, {
      method:  'POST',
      headers: { 'Content-Type': 'application/json' },
      body:    JSON.stringify({ apiKey: cfg.apiKey, apiSecret: cfg.apiSecret, testnet: cfg.testnet }),
      signal:  ctrl.signal,
    });
    clearTimeout(timer);
    if (!resp.ok) return { ok: false, error: `Engine error ${resp.status}` };
    const data = await resp.json() as any;
    return { ok: data.ok, balance: data.balance, error: data.error };
  } catch (e: any) {
    return { ok: false, error: e?.message ?? 'Engine unreachable — make sure engine is running' };
  }
}

// ── 14. Get balance via Python engine ─────────────────────────────────────────
export async function getFuturesBalance(cfg: BinanceConfig): Promise<number> {
  try {
    const url  = `${PYTHON_ENGINE_URL}/balance?apiKey=${encodeURIComponent(cfg.apiKey)}&apiSecret=${encodeURIComponent(cfg.apiSecret)}&testnet=${cfg.testnet}`;
    const resp = await fetch(url, { signal: AbortSignal.timeout(8000) });
    if (!resp.ok) return 0;
    const data = await resp.json() as any;
    return data.balance ?? 0;
  } catch { return 0; }
}

// ── 15. Get open positions via Python engine ───────────────────────────────────
export async function getOpenPositions(cfg: BinanceConfig): Promise<BinancePosition[]> {
  try {
    const url  = `${PYTHON_ENGINE_URL}/positions?apiKey=${encodeURIComponent(cfg.apiKey)}&apiSecret=${encodeURIComponent(cfg.apiSecret)}&testnet=${cfg.testnet}`;
    const resp = await fetch(url, { signal: AbortSignal.timeout(8000) });
    if (!resp.ok) return [];
    const data = await resp.json() as any;
    return data.positions ?? [];
  } catch { return []; }
}
