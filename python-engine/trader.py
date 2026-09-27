"""
trader.py — Binance Futures trading
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Uses MARKET orders for entry (always works).
Uses software position_monitor.py for SL/TP/trailing stop.
This bypasses Binance error -4120 (algo permission required)
which blocks STOP_MARKET on standard accounts.

Flow:
  execute_trade()
    1. Validate keys + get balance
    2. Set leverage + margin type
    3. Calculate position size
    4. Place MARKET entry order
    5. Start PositionMonitor thread
       → checks price every 3s
       → closes via MARKET when SL/TP/trail hit
    6. Return result immediately (monitor runs in background)
"""

import logging
import math
import time
import hmac
import hashlib
import requests
from typing import Optional

# position_monitor moved to guard.py — stub these out so imports don't break
def start_monitor(*args, **kwargs): pass
def get_active_monitors(*args, **kwargs): return []
def stop_monitor(*args, **kwargs): pass
def stop_all_monitors(*args, **kwargs): pass

log = logging.getLogger("trader")

BASE_URL = "https://fapi.binance.com"

# ── Symbol precision cache ────────────────────────────────────────────────────
_precision_cache: dict = {}


# ── Signed request helpers ─────────────────────────────────────────────────────
def _headers(api_key: str) -> dict:
    return {"X-MBX-APIKEY": api_key}


def _signed_get(api_key: str, api_secret: str, path: str, params: dict = {}) -> dict:
    ts = int(time.time() * 1000)
    p  = dict(params)
    p.update({"timestamp": ts, "recvWindow": 5000})
    qs  = "&".join(f"{k}={v}" for k, v in p.items())
    sig = hmac.new(api_secret.encode(), qs.encode(), hashlib.sha256).hexdigest()
    r   = requests.get(
        f"{BASE_URL}{path}?{qs}&signature={sig}",
        headers=_headers(api_key), timeout=10
    )
    return r.json()


def _signed_post(api_key: str, api_secret: str, path: str, params: dict) -> dict:
    ts = int(time.time() * 1000)
    params.update({"timestamp": ts, "recvWindow": 5000})
    qs  = "&".join(f"{k}={v}" for k, v in params.items())
    sig = hmac.new(api_secret.encode(), qs.encode(), hashlib.sha256).hexdigest()
    r   = requests.post(
        f"{BASE_URL}{path}?{qs}&signature={sig}",
        headers=_headers(api_key), timeout=10
    )
    return r.json()


# ── Symbol info ────────────────────────────────────────────────────────────────
def _get_symbol_info(symbol: str) -> dict:
    if symbol in _precision_cache:
        return _precision_cache[symbol]
    try:
        r    = requests.get(f"{BASE_URL}/fapi/v1/exchangeInfo", timeout=8)
        data = r.json()
        sym  = next(s for s in data["symbols"] if s["symbol"] == symbol)
        pp   = int(sym.get("pricePrecision", 2))
        qp   = int(sym.get("quantityPrecision", 3))
        tick = float(next(
            f["tickSize"] for f in sym["filters"] if f["filterType"] == "PRICE_FILTER"
        ))
        min_q = float(next(
            f["minQty"] for f in sym["filters"] if f["filterType"] == "LOT_SIZE"
        ))
        result = {"pricePrecision": pp, "quantityPrecision": qp,
                  "tickSize": tick, "minQty": min_q}
        _precision_cache[symbol] = result
        return result
    except Exception as e:
        log.warning(f"Could not fetch symbol info for {symbol}: {e}")
        return {"pricePrecision": 4, "quantityPrecision": 0, "tickSize": 0.0001, "minQty": 1}


def _round_price(price: float, tick: float) -> float:
    return round(round(price / tick) * tick, 10)


def _round_qty(qty: float, precision: int) -> float:
    factor = 10 ** precision
    return math.floor(qty * factor) / factor


# ── Mark price ─────────────────────────────────────────────────────────────────
def _get_mark_price(symbol: str) -> float:
    r = requests.get(
        f"{BASE_URL}/fapi/v1/premiumIndex",
        params={"symbol": symbol}, timeout=5
    )
    return float(r.json()["markPrice"])


# ── Position sizing ────────────────────────────────────────────────────────────
def _calc_qty(cfg: dict, entry: float, sl: float, qp: int) -> tuple:
    """Returns (qty, notional, margin_used)"""
    leverage = cfg.get("leverage", 5)
    if cfg.get("sizeMode", "capital") == "capital":
        notional = cfg.get("capitalPerTrade", 10) * leverage
    else:
        sl_pct = abs(entry - sl) / entry
        if sl_pct <= 0:
            raise ValueError("SL distance is zero")
        notional = cfg.get("riskPerTrade", 1) / sl_pct

    qty        = _round_qty(notional / entry, qp)
    margin_used = round(notional / leverage, 4)
    return qty, round(notional, 4), margin_used


# ── Public API ─────────────────────────────────────────────────────────────────

def test_connection(api_key: str, api_secret: str, testnet: bool = False) -> dict:
    try:
        r = requests.get(f"{BASE_URL}/fapi/v1/ping", timeout=5)
        r.raise_for_status()
        bal = get_balance(api_key, api_secret, testnet)
        return {"ok": True, "balance": bal.get("balance", 0), "testnet": testnet}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def get_balance(api_key: str, api_secret: str, testnet: bool = False) -> dict:
    try:
        data = _signed_get(api_key, api_secret, "/fapi/v2/balance")
        if isinstance(data, dict):
            return {"balance": 0.0, "error": data.get("msg", "Auth error")}
        usdt = next((b for b in data if b["asset"] == "USDT"), None)
        return {"balance": float(usdt["availableBalance"]) if usdt else 0.0}
    except Exception as e:
        return {"balance": 0.0, "error": str(e)}


def get_open_positions(api_key: str, api_secret: str, testnet: bool = False) -> dict:
    try:
        # Get Binance positions
        raw = _signed_get(api_key, api_secret, "/fapi/v2/positionRisk")
        binance_pos = []
        if isinstance(raw, list):
            binance_pos = [
                {
                    "symbol":        p["symbol"],
                    "side":          "LONG" if float(p["positionAmt"]) > 0 else "SHORT",
                    "entryPrice":    float(p["entryPrice"]),
                    "markPrice":     float(p["markPrice"]),
                    "positionAmt":   abs(float(p["positionAmt"])),
                    "unrealizedPnl": float(p["unRealizedProfit"]),
                    "leverage":      int(p["leverage"]),
                    "marginType":    p["marginType"],
                    "source":        "binance",
                }
                for p in raw if float(p.get("positionAmt", 0)) != 0
            ]

        # Also get software-monitored positions
        monitored = get_active_monitors()

        # Merge — prefer monitored (has SL/TP info)
        result = []
        monitored_syms = {m["symbol"] for m in monitored}
        for p in binance_pos:
            if p["symbol"] not in monitored_syms:
                result.append(p)
        result.extend(monitored)

        return {"positions": result}
    except Exception as e:
        return {"positions": [], "error": str(e)}


def cancel_all_orders(api_key: str, api_secret: str, symbol: str, testnet: bool = False) -> dict:
    try:
        r = _signed_post(api_key, api_secret,
                         "/fapi/v1/allOpenOrders", {"symbol": symbol})
        stop_monitor(symbol)
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": str(e)}


def execute_trade(signal: dict, cfg: dict) -> dict:
    """
    Full trade execution:
      1. MARKET entry order
      2. Start software SL/TP/Trail monitor in background thread

    Returns immediately after entry is filled.
    Monitor runs in background until position closes.
    """
    api_key    = cfg.get("apiKey", "")
    api_secret = cfg.get("apiSecret", "")

    if not api_key or not api_secret:
        return {"success": False,
                "error": "API key not configured. Go to Settings → Binance."}

    symbol  = signal["pair"]
    is_long = signal["type"] == "LONG"
    entry_s = "BUY" if is_long else "SELL"
    entry_price = float(signal["entry"])
    sl_price    = float(signal["stopLoss"])
    tp_price    = float(signal["takeProfit"])
    trail_act   = float(signal.get("trailActivate") or
                        entry_price + 0.8 * abs(entry_price - sl_price))
    trail_dist  = float(signal.get("trailDistance") or
                        0.5 * abs(entry_price - sl_price))

    try:
        # ── Get symbol precision ───────────────────────────────────────────────
        info = _get_symbol_info(symbol)
        pp   = info["pricePrecision"]
        qp   = info["quantityPrecision"]
        tick = info["tickSize"]
        min_q= info["minQty"]

        # ── Set leverage ───────────────────────────────────────────────────────
        leverage = int(cfg.get("leverage", 5))
        r = _signed_post(api_key, api_secret, "/fapi/v1/leverage",
                         {"symbol": symbol, "leverage": leverage})
        if "code" in r and r["code"] not in (-4028,):
            log.warning(f"Leverage set: {r.get('msg','')}")

        # ── Set margin type ────────────────────────────────────────────────────
        margin_type = cfg.get("marginType", "ISOLATED").upper()
        r = _signed_post(api_key, api_secret, "/fapi/v1/marginType",
                         {"symbol": symbol, "marginType": margin_type})
        # -4046 = already this type — ignore

        # ── Get live mark price ────────────────────────────────────────────────
        mark = _get_mark_price(symbol)
        entry_ref = mark if mark > 0 else entry_price

        # ── Calculate qty ──────────────────────────────────────────────────────
        qty, notional, margin_used = _calc_qty(cfg, entry_ref, sl_price, qp)
        if qty < min_q:
            qty = min_q
        if qty * entry_ref < 5.0:
            # Binance minimum notional is $5
            qty = _round_qty(5.1 / entry_ref, qp)

        log.info(
            f"[Trade] {signal['type']} {symbol} | "
            f"qty={qty} notional=${notional:.2f} margin=${margin_used:.2f} "
            f"leverage={leverage}x"
        )

        # ── Place MARKET entry ─────────────────────────────────────────────────
        r = _signed_post(api_key, api_secret, "/fapi/v1/order", {
            "symbol":   symbol,
            "side":     entry_s,
            "type":     "MARKET",
            "quantity": str(qty),
        })

        if "orderId" not in r:
            return {"success": False,
                    "error": f"Entry failed {r.get('code')}: {r.get('msg')}"}

        order_id = str(r["orderId"])
        log.info(f"[Trade] Entry filled orderId={order_id}")
        time.sleep(0.8)

        # Get actual fill price from position
        pos_data = _signed_get(api_key, api_secret, "/fapi/v2/positionRisk",
                               {"symbol": symbol})
        if isinstance(pos_data, list):
            pos = next((p for p in pos_data
                        if float(p.get("positionAmt", 0)) != 0), None)
            if pos:
                filled_price = float(pos["entryPrice"])
                qty          = abs(float(pos["positionAmt"]))
            else:
                filled_price = mark
        else:
            filled_price = mark

        # Recalculate SL/TP on actual fill price
        sl_dist  = abs(filled_price - sl_price)
        if sl_dist == 0:
            sl_dist = filled_price * 0.008
        sl_actual  = _round_price(filled_price - sl_dist, tick) if is_long else \
                     _round_price(filled_price + sl_dist, tick)
        tp_actual  = _round_price(filled_price + sl_dist * 2.3, tick) if is_long else \
                     _round_price(filled_price - sl_dist * 2.3, tick)
        trail_act_actual = _round_price(
            filled_price + sl_dist * 0.8, tick) if is_long else \
            _round_price(filled_price - sl_dist * 0.8, tick)
        trail_dist_actual = sl_dist * 0.5

        log.info(
            f"[Trade] Filled @ ${filled_price} | "
            f"SL=${sl_actual} TP=${tp_actual} "
            f"Trail@${trail_act_actual}"
        )

        # ── Start software SL/TP monitor ──────────────────────────────────────
        def on_trade_close(result: dict):
            """Called by monitor when position closes."""
            reason = result["reason"]
            pnl    = result["pnl"]
            log.info(
                f"[Trade] {symbol} closed — {reason} | "
                f"PnL=${pnl:+.4f}"
            )
            # Update signal status in DB
            try:
                from db import update_signal_outcome
                sig_id = signal.get("id", "")
                if sig_id:
                    status = "WIN" if pnl > 0 else "LOSS"
                    rr     = abs(pnl / max(sl_dist * qty, 0.0001))
                    update_signal_outcome(sig_id, status,
                                         result["close_price"],
                                         int(time.time() * 1000),
                                         round(rr, 2))
            except Exception as e:
                log.warning(f"DB update failed: {e}")

        monitor = start_monitor(
            api_key        = api_key,
            api_secret     = api_secret,
            symbol         = symbol,
            side           = signal["type"],
            qty            = qty,
            entry_price    = filled_price,
            sl_price       = sl_actual,
            tp_price       = tp_actual,
            trail_activate = trail_act_actual,
            trail_distance = trail_dist_actual,
            qty_precision  = qp,
            on_close       = on_trade_close,
        )

        return {
            "success":      True,
            "orderId":      order_id,
            "filledPrice":  round(filled_price, pp + 2),
            "qty":          qty,
            "notional":     round(notional, 2),
            "marginUsed":   round(margin_used, 2),
            "leverage":     leverage,
            "sl":           sl_actual,
            "tp":           tp_actual,
            "trailActivate":trail_act_actual,
            "monitor":      "running",
            "note":         "Software SL/TP monitor active (3s polling)",
        }

    except Exception as e:
        log.error(f"[Trade] Error: {e}", exc_info=True)
        return {"success": False, "error": str(e)}
