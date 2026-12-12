"""
demo_trader.py — Paper Trading Account
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
$200 starting balance · $10 margin × 5x leverage = $50 notional per trade
Real Binance prices for P&L tracking
0.04% taker fee on entry + exit
Trailing stop support
Persistent storage in demo_account.json
"""

import json
import time
import uuid
import asyncio
import aiohttp
import logging
import os

log = logging.getLogger(__name__)

ACCOUNT_FILE     = os.path.join(os.path.dirname(__file__), 'demo_account.json')
STARTING_BALANCE = 200.0
MARGIN_PER_TRADE = 10.0
LEVERAGE         = 5
TAKER_FEE        = 0.0004   # 0.04%
CHECK_INTERVAL   = 10       # seconds between position checks

# ── Account state ─────────────────────────────────────────────────────────────

_account = {
    "balance":          STARTING_BALANCE,
    "starting_balance": STARTING_BALANCE,
    "open_positions":   [],
    "trade_history":    [],
    "total_fees":       0.0,
}


def _load():
    global _account
    try:
        if os.path.exists(ACCOUNT_FILE):
            with open(ACCOUNT_FILE) as f:
                _account = json.load(f)
                # ensure all keys exist (migration)
                _account.setdefault("starting_balance", STARTING_BALANCE)
                _account.setdefault("total_fees", 0.0)
    except Exception as e:
        log.warning(f"[DEMO] Failed to load account: {e}")


def _save():
    try:
        with open(ACCOUNT_FILE, 'w') as f:
            json.dump(_account, f, indent=2)
    except Exception as e:
        log.warning(f"[DEMO] Failed to save account: {e}")


def init_demo():
    _load()
    log.info(f"[DEMO] Account loaded — balance=${_account['balance']:.2f}, "
             f"positions={len(_account['open_positions'])}")


# ── Price fetching ─────────────────────────────────────────────────────────────

async def _get_price(symbol: str) -> float | None:
    url = f"https://api.binance.com/api/v3/ticker/price?symbol={symbol}"
    try:
        async with aiohttp.ClientSession() as s:
            async with s.get(url, timeout=aiohttp.ClientTimeout(total=5)) as r:
                if r.status == 200:
                    d = await r.json()
                    return float(d["price"])
    except Exception:
        pass
    return None


def _get_price_sync(symbol: str) -> float | None:
    import urllib.request
    try:
        url = f"https://api.binance.com/api/v3/ticker/price?symbol={symbol}"
        with urllib.request.urlopen(url, timeout=5) as r:
            return float(json.loads(r.read())["price"])
    except Exception:
        return None


# ── Open position ──────────────────────────────────────────────────────────────

def open_position(sig: dict) -> dict:
    """
    Open a demo position from a signal dict.
    Returns {"success": True/False, ...}
    """
    _load()

    pair      = sig.get("pair", "")
    side      = sig.get("type", "LONG")           # LONG or SHORT
    entry     = float(sig.get("entry", 0))
    sl        = float(sig.get("stopLoss",  sig.get("stop_loss", 0)))
    tp        = float(sig.get("takeProfit", sig.get("take_profit", 0)))
    tf        = sig.get("timeframe", "4h")
    conf      = sig.get("confidence", 70)
    trail_act = float(sig.get("trailActivate", sig.get("trail_activate", 0)))
    trail_dist= float(sig.get("trailDistance", sig.get("trail_distance", 0)))

    if not pair or not entry or not sl or not tp:
        return {"success": False, "error": "Missing required signal fields"}

    # Check balance
    if _account["balance"] < MARGIN_PER_TRADE:
        return {"success": False, "error": f"Insufficient balance (${_account['balance']:.2f})"}

    # Check max positions (5 at a time)
    if len(_account["open_positions"]) >= 5:
        return {"success": False, "error": "Max 5 open positions"}

    # Check no duplicate pair+side
    for p in _account["open_positions"]:
        if p["symbol"] == pair and p["side"] == side:
            return {"success": False, "error": f"Already have {side} on {pair}"}

    notional  = MARGIN_PER_TRADE * LEVERAGE
    qty       = notional / entry if entry > 0 else 0
    fee_entry = notional * TAKER_FEE

    _account["balance"]     -= MARGIN_PER_TRADE
    _account["total_fees"]  += fee_entry

    pos = {
        "id":           str(uuid.uuid4())[:8],
        "symbol":       pair,
        "side":         side,
        "qty":          round(qty, 6),
        "entry":        entry,
        "mark":         entry,
        "sl":           sl,
        "tp":           tp,
        "trailAct":     trail_act,
        "trail_dist":   trail_dist,
        "trail_active": False,
        "trail_sl":     sl,
        "peak":         entry,
        "margin":       MARGIN_PER_TRADE,
        "notional":     notional,
        "leverage":     LEVERAGE,
        "marginType":   "isolated",
        "pnl":          0.0,
        "gross_pnl":    0.0,
        "fees":         fee_entry,
        "guardActive":  True,
        "confidence":   conf,
        "timeframe":    tf,
        "opened_at":    int(time.time() * 1000),
    }

    _account["open_positions"].append(pos)
    _save()

    log.info(f"[DEMO] Opened {side} {pair} @ ${entry} | margin=${MARGIN_PER_TRADE} | qty={qty:.4f}")
    return {"success": True, "position": pos}


# ── Close position ─────────────────────────────────────────────────────────────

async def close_manual_async(symbol: str, reason: str = "manual", close_price: float | None = None) -> dict:
    _load()

    pos = next((p for p in _account["open_positions"] if p["symbol"] == symbol), None)
    if not pos:
        return {"success": False, "error": f"No open position for {symbol}"}

    if close_price is None:
        close_price = await _get_price(symbol)
    if close_price is None:
        return {"success": False, "error": "Could not fetch current price"}

    return _close_position(pos, close_price, reason)


def _close_position(pos: dict, close_price: float, reason: str = "tp") -> dict:
    symbol   = pos["symbol"]
    side     = pos["side"]
    entry    = pos["entry"]
    qty      = pos["qty"]
    margin   = pos["margin"]
    notional = pos["notional"]

    # Gross P&L
    if side == "LONG":
        gross_pnl = (close_price - entry) * qty
    else:
        gross_pnl = (entry - close_price) * qty

    fee_exit  = notional * TAKER_FEE
    net_pnl   = gross_pnl - fee_exit - pos.get("fees", 0)
    pnl_pct   = net_pnl / margin * 100

    result = "WIN" if net_pnl >= 0 else "LOSS"

    # Return margin + net pnl
    _account["balance"]    += margin + net_pnl
    _account["total_fees"] += fee_exit

    trade = {
        "id":         pos["id"],
        "symbol":     symbol,
        "side":       side,
        "result":     result,
        "entry":      entry,
        "exit":       close_price,
        "pnl":        round(net_pnl, 6),
        "gross_pnl":  round(gross_pnl, 6),
        "pnl_pct":    round(pnl_pct, 2),
        "fees":       round(fee_exit + pos.get("fees", 0), 6),
        "margin":     margin,
        "leverage":   pos["leverage"],
        "notional":   notional,
        "confidence": pos.get("confidence", 70),
        "timeframe":  pos.get("timeframe", "4h"),
        "reason":     reason,
        "opened_at":  pos.get("opened_at", 0),
        "closed_at":  int(time.time() * 1000),
        # R-multiple: how many R units gained/lost vs SL distance
        "r_multiple": round(net_pnl / abs(entry - pos.get("sl", entry)) / pos.get("qty", 1)
                            if pos.get("sl") and pos.get("qty") and abs(entry - pos.get("sl", entry)) > 0
                            else 0, 2),
    }

    _account["open_positions"] = [p for p in _account["open_positions"] if p["symbol"] != symbol]
    _account["trade_history"].insert(0, trade)
    _account["trade_history"] = _account["trade_history"][:100]  # keep last 100
    _save()

    # ── Sync signals DB to match demo account outcome ─────────────────────────
    # The signals DB checks TP independently (may mark WIN before trail exit).
    # Override with the actual demo trade result so both stay in sync.
    try:
        from db import update_signal_outcome, get_conn as _get_conn
        rr_achieved = round(net_pnl / (margin / LEVERAGE * abs(entry - pos.get("sl", entry)) / entry)
                            if pos.get("sl") and abs(entry - pos.get("sl", entry)) > 0
                            else (1.0 if result == "WIN" else -1.0), 2)
        # Find matching signal by pair + type + status
        conn = _get_conn()
        sig_row = conn.execute(
            "SELECT id FROM signals WHERE pair=? AND type=? AND status IN ('PENDING','WIN','LOSS') "
            "ORDER BY timestamp DESC LIMIT 1",
            (symbol, side)
        ).fetchone()
        conn.close()
        if sig_row:
            rr_val = round(net_pnl / abs(close_price - entry) * abs(pos.get("risk_reward", 2.3)), 2) \
                     if net_pnl > 0 else -1.0
            update_signal_outcome(sig_row[0], result, close_price, rr_achieved)
            log.info(f"[DEMO] Synced signals DB: {symbol} {result} rr={rr_achieved}")
    except Exception as e:
        log.debug(f"[DEMO] Signal DB sync failed: {e}")

    log.info(f"[DEMO] Closed {side} {symbol} @ ${close_price} | PnL=${net_pnl:+.4f} ({result}) | reason={reason}")
    return {"success": True, "trade": trade, "pnl": net_pnl, "result": result}


# ── Account snapshot ───────────────────────────────────────────────────────────

async def get_account_snapshot() -> dict:
    _load()

    # Update mark prices for all open positions
    unrealized = 0.0
    for pos in _account["open_positions"]:
        price = await _get_price(pos["symbol"])
        if price:
            pos["mark"] = price
            qty   = pos["qty"]
            entry = pos["entry"]
            side  = pos["side"]

            gross_pnl = (price - entry) * qty if side == "LONG" else (entry - price) * qty
            net_pnl   = gross_pnl - pos.get("fees", 0)
            pos["gross_pnl"] = round(gross_pnl, 6)
            pos["pnl"]       = round(net_pnl, 6)
            unrealized      += net_pnl

            # Trailing stop logic
            if pos.get("trailAct", 0) > 0:
                if side == "LONG" and price >= pos["trailAct"]:
                    pos["trail_active"] = True
                elif side == "SHORT" and price <= pos["trailAct"]:
                    pos["trail_active"] = True

            if pos["trail_active"] and pos.get("trail_dist", 0) > 0:
                dist = pos["trail_dist"]
                if side == "LONG":
                    new_peak = max(pos.get("peak", price), price)
                    pos["peak"]     = new_peak
                    pos["trail_sl"] = new_peak - dist
                    pos["sl"]       = max(pos["sl"], pos["trail_sl"])
                else:
                    new_peak = min(pos.get("peak", price), price)
                    pos["peak"]     = new_peak
                    pos["trail_sl"] = new_peak + dist
                    pos["sl"]       = min(pos["sl"], pos["trail_sl"])

    _save()

    # Compute stats from trade history
    history = _account.get("trade_history", [])
    wins    = [t for t in history if t.get("result") == "WIN"]
    losses  = [t for t in history if t.get("result") == "LOSS"]
    total   = len(wins) + len(losses)
    win_rate = round(len(wins) / total * 100, 1) if total else 0

    total_pnl = sum(t.get("pnl", 0) for t in history)
    avg_win   = sum(t.get("pnl", 0) for t in wins)   / len(wins)   if wins   else 0
    avg_loss  = sum(t.get("pnl", 0) for t in losses) / len(losses) if losses else 0
    best      = max((t.get("pnl", 0) for t in wins),   default=0)
    worst     = min((t.get("pnl", 0) for t in losses), default=0)

    balance        = _account["balance"]
    starting       = _account.get("starting_balance", STARTING_BALANCE)
    equity         = balance + unrealized
    total_pnl_pct  = round((equity - starting) / starting * 100, 2)

    return {
        "demo_mode":        True,
        "connected":        True,
        "balance":          round(balance, 4),
        "starting_balance": starting,
        "equity":           round(equity, 4),
        "unrealized_pnl":   round(unrealized, 4),
        "closed_pnl":       round(total_pnl, 4),               # closed trades only
        "total_pnl":        round(total_pnl + unrealized, 4),  # closed + unrealized
        "total_pnl_pct":    total_pnl_pct,
        "locked_margin":    round(sum(p.get("margin",0) for p in _account["open_positions"]), 2),
        "total_fees":       round(_account.get("total_fees", 0), 6),
        "open_positions":   _account["open_positions"],
        "trade_history":    history[:20],
        "stats": {
            "wins":        len(wins),
            "losses":      len(losses),
            "total":       total,
            "win_rate":    win_rate,
            "closed_pnl":  round(total_pnl, 4),
            "total_pnl":   round(total_pnl + unrealized, 4),
            "avg_win":     round(avg_win, 4),
            "avg_loss":    round(avg_loss, 4),
            "best_trade":  round(best, 4),
            "worst_trade": round(worst, 4),
        },
    }


# ── Reset account ──────────────────────────────────────────────────────────────

def reset_account() -> dict:
    global _account
    _account = {
        "balance":          STARTING_BALANCE,
        "starting_balance": STARTING_BALANCE,
        "open_positions":   [],
        "trade_history":    [],
        "total_fees":       0.0,
    }
    _save()
    log.info("[DEMO] Account reset to $200")
    return {"success": True, "message": "Demo account reset to $200"}


# ── Background position checker ────────────────────────────────────────────────

async def demo_position_checker():
    """
    Background task — checks all open positions every 10s.
    Closes at SL, TP, or trailing stop automatically.
    """
    log.info("[DEMO] Position checker started")
    while True:
        try:
            await asyncio.sleep(CHECK_INTERVAL)
            _load()

            if not _account["open_positions"]:
                continue

            to_close = []

            for pos in list(_account["open_positions"]):
                symbol = pos["symbol"]
                price  = await _get_price(symbol)
                if not price:
                    continue

                side = pos["side"]
                sl   = pos["sl"]
                tp   = pos["tp"]

                # Update mark price
                pos["mark"] = price

                # Trailing stop update
                if pos["trail_active"] and pos.get("trail_dist", 0) > 0:
                    dist = pos["trail_dist"]
                    if side == "LONG":
                        new_peak = max(pos.get("peak", price), price)
                        pos["peak"]   = new_peak
                        new_trail_sl  = new_peak - dist
                        if new_trail_sl > pos["sl"]:
                            pos["sl"] = new_trail_sl
                        sl = pos["sl"]
                    else:
                        new_peak = min(pos.get("peak", price), price)
                        pos["peak"]   = new_peak
                        new_trail_sl  = new_peak + dist
                        if new_trail_sl < pos["sl"]:
                            pos["sl"] = new_trail_sl
                        sl = pos["sl"]

                # Trail activation
                if not pos["trail_active"] and pos.get("trailAct", 0) > 0:
                    if side == "LONG"  and price >= pos["trailAct"]: pos["trail_active"] = True
                    if side == "SHORT" and price <= pos["trailAct"]: pos["trail_active"] = True

                # Minimum hold time per timeframe — don't check SL/TP until at
                # least one full candle period has elapsed since position opened.
                # This prevents instant closes caused by gap-open on the first
                # candle after the signal fires (same issue as check_outcomes).
                _tf_secs = {'15m':900,'30m':1800,'1h':3600,'4h':14400,'6h':21600}
                _min_hold = _tf_secs.get(pos.get("timeframe","4h"), 3600)
                _age_secs = (time.time() * 1000 - pos.get("opened_at", 0)) / 1000
                if _age_secs < _min_hold:
                    continue   # too young — wait at least one candle period

                # Check SL / TP
                hit_sl = (side == "LONG" and price <= sl) or (side == "SHORT" and price >= sl)
                hit_tp = (side == "LONG" and price >= tp) or (side == "SHORT" and price <= tp)

                if hit_sl:
                    to_close.append((pos, sl, "sl"))
                elif hit_tp:
                    to_close.append((pos, tp, "tp"))

            for pos, close_price, reason in to_close:
                _close_position(pos, close_price, reason)
                log.info(f"[DEMO CHECKER] {pos['side']} {pos['symbol']} closed at {reason} ${close_price:.4f}")

            if to_close:
                _save()

        except asyncio.CancelledError:
            break
        except Exception as e:
            log.debug(f"[DEMO] Checker error: {e}")
