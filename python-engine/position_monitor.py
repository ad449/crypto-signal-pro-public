"""
position_monitor.py — Software SL/TP/Trailing Stop Monitor
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Runs in a background thread for each open trade.
Checks mark price every POLL_INTERVAL seconds.
Closes position via MARKET order when SL/TP/trail triggers.

Why software instead of STOP_MARKET orders:
  Binance API error -4120 blocks conditional orders on
  standard accounts. Software monitor achieves same result
  with ~0.1% slippage (3s polling interval).
"""

import threading
import time
import logging
import requests
import hmac
import hashlib
from typing import Optional

log = logging.getLogger("monitor")

POLL_INTERVAL = 3      # seconds between price checks
MAX_RETRIES   = 5      # retries before giving up on a price fetch
BASE_URL      = "https://fapi.binance.com"


class PositionMonitor(threading.Thread):
    """
    Background thread that monitors one open position and
    closes it automatically via MARKET order when:
      - Price hits Stop Loss
      - Price hits Take Profit
      - Trailing stop activates and price reverses
    """

    def __init__(
        self,
        api_key:       str,
        api_secret:    str,
        symbol:        str,
        side:          str,   # 'LONG' or 'SHORT'
        qty:           float,
        entry_price:   float,
        sl_price:      float,
        tp_price:      float,
        trail_activate:float,
        trail_distance:float,
        qty_precision: int,
        on_close:      callable = None,  # callback(result_dict)
    ):
        super().__init__(daemon=True)
        self.api_key       = api_key
        self.api_secret    = api_secret
        self.symbol        = symbol
        self.side          = side
        self.qty           = qty
        self.entry         = entry_price
        self.sl            = sl_price
        self.tp            = tp_price
        self.trail_act     = trail_activate
        self.trail_dist    = trail_distance
        self.qty_prec      = qty_precision
        self.on_close      = on_close

        # State
        self.peak          = entry_price
        self.trail_active  = False
        self.trail_sl      = sl_price
        self.running       = True
        self.closed        = False
        self.close_reason  = None
        self.close_price   = None
        self.pnl           = 0.0

        self.headers = {"X-MBX-APIKEY": api_key}
        log.info(
            f"[Monitor] Started {symbol} {side} | "
            f"Entry=${entry_price} SL=${sl_price} TP=${tp_price} "
            f"Trail@${trail_activate}"
        )

    # ── Signed request helpers ─────────────────────────────────────────────────
    def _signed_post(self, path: str, params: dict) -> dict:
        ts = int(time.time() * 1000)
        params.update({"timestamp": ts, "recvWindow": 5000})
        qs  = "&".join(f"{k}={v}" for k, v in params.items())
        sig = hmac.new(self.api_secret.encode(), qs.encode(), hashlib.sha256).hexdigest()
        r   = requests.post(
            f"{BASE_URL}{path}?{qs}&signature={sig}",
            headers=self.headers, timeout=10
        )
        return r.json()

    def _get_mark_price(self) -> Optional[float]:
        for _ in range(MAX_RETRIES):
            try:
                r = requests.get(
                    f"{BASE_URL}/fapi/v1/premiumIndex",
                    params={"symbol": self.symbol}, timeout=5
                )
                return float(r.json()["markPrice"])
            except Exception:
                time.sleep(1)
        return None

    def _close_position(self, reason: str, mark: float):
        """Place MARKET order to close position."""
        is_long   = self.side == "LONG"
        close_side = "SELL" if is_long else "BUY"
        self.pnl   = (mark - self.entry) * self.qty if is_long else (self.entry - mark) * self.qty

        log.info(
            f"[Monitor] CLOSING {self.symbol} — {reason} | "
            f"mark=${mark} entry=${self.entry} PnL≈${self.pnl:+.4f}"
        )

        r = self._signed_post("/fapi/v1/order", {
            "symbol":    self.symbol,
            "side":      close_side,
            "type":      "MARKET",
            "quantity":  str(self.qty),
            "reduceOnly": "true",
        })

        self.closed      = True
        self.close_reason = reason
        self.close_price  = mark
        self.running     = False

        result = {
            "symbol":      self.symbol,
            "side":        self.side,
            "entry":       self.entry,
            "close_price": mark,
            "qty":         self.qty,
            "pnl":         round(self.pnl, 6),
            "reason":      reason,
            "order":       r,
        }

        if self.on_close:
            try:
                self.on_close(result)
            except Exception as e:
                log.warning(f"[Monitor] on_close callback error: {e}")

        log.info(
            f"[Monitor] {self.symbol} closed | "
            f"reason={reason} PnL=${self.pnl:+.4f} "
            f"orderId={r.get('orderId', '?')}"
        )

    def stop(self):
        self.running = False

    def run(self):
        """Main monitoring loop."""
        is_long = self.side == "LONG"

        while self.running and not self.closed:
            mark = self._get_mark_price()
            if mark is None:
                log.warning(f"[Monitor] {self.symbol} — failed to get price, retrying...")
                time.sleep(POLL_INTERVAL)
                continue

            # ── Update peak ────────────────────────────────────────────────────
            if is_long and mark > self.peak:
                self.peak = mark
            elif not is_long and mark < self.peak:
                self.peak = mark

            # ── Activate trailing stop ─────────────────────────────────────────
            if not self.trail_active:
                if is_long  and mark >= self.trail_act:
                    self.trail_active = True
                    log.info(f"[Monitor] {self.symbol} trail ACTIVATED @ ${mark}")
                elif not is_long and mark <= self.trail_act:
                    self.trail_active = True
                    log.info(f"[Monitor] {self.symbol} trail ACTIVATED @ ${mark}")

            # ── Move trailing SL ───────────────────────────────────────────────
            if self.trail_active:
                if is_long:
                    new_sl = self.peak - self.trail_dist
                    if new_sl > self.trail_sl:
                        self.trail_sl = new_sl
                else:
                    new_sl = self.peak + self.trail_dist
                    if new_sl < self.trail_sl:
                        self.trail_sl = new_sl

            # ── Effective SL (higher of original or trailing) ──────────────────
            if is_long:
                eff_sl = max(self.trail_sl, self.sl)
            else:
                eff_sl = min(self.trail_sl, self.sl)

            # ── Check SL hit ───────────────────────────────────────────────────
            sl_hit = (is_long and mark <= eff_sl) or (not is_long and mark >= eff_sl)
            if sl_hit:
                reason = "TRAIL_STOP" if self.trail_active else "STOP_LOSS"
                self._close_position(reason, mark)
                return

            # ── Check TP hit ───────────────────────────────────────────────────
            tp_hit = (is_long and mark >= self.tp) or (not is_long and mark <= self.tp)
            if tp_hit:
                self._close_position("TAKE_PROFIT", mark)
                return

            time.sleep(POLL_INTERVAL)

        log.info(f"[Monitor] {self.symbol} monitor stopped")


# ── Active monitors registry ──────────────────────────────────────────────────
_active_monitors: dict[str, PositionMonitor] = {}  # symbol → monitor

def start_monitor(
    api_key:       str,
    api_secret:    str,
    symbol:        str,
    side:          str,
    qty:           float,
    entry_price:   float,
    sl_price:      float,
    tp_price:      float,
    trail_activate:float,
    trail_distance:float,
    qty_precision: int,
    on_close:      callable = None,
) -> PositionMonitor:
    """Start a position monitor and register it."""
    # Stop existing monitor for this symbol if any
    stop_monitor(symbol)

    m = PositionMonitor(
        api_key, api_secret, symbol, side, qty,
        entry_price, sl_price, tp_price,
        trail_activate, trail_distance, qty_precision,
        on_close=on_close,
    )
    m.start()
    _active_monitors[symbol] = m
    return m


def stop_monitor(symbol: str):
    """Stop and remove monitor for a symbol."""
    m = _active_monitors.pop(symbol, None)
    if m:
        m.stop()
        log.info(f"[Monitor] Stopped monitor for {symbol}")


def get_active_monitors() -> list[dict]:
    """Return status of all active monitors."""
    result = []
    for sym, m in list(_active_monitors.items()):
        if m.closed:
            _active_monitors.pop(sym, None)
            continue
        is_long = m.side == "LONG"
        mark    = m._get_mark_price() or m.entry
        pnl     = (mark - m.entry) * m.qty if is_long else (m.entry - mark) * m.qty
        result.append({
            "symbol":        sym,
            "side":          m.side,
            "entry":         m.entry,
            "qty":           m.qty,
            "sl":            m.sl,
            "tp":            m.tp,
            "trail_sl":      round(m.trail_sl, 8),
            "trail_active":  m.trail_active,
            "mark_price":    mark,
            "unrealized_pnl":round(pnl, 6),
            "status":        "ACTIVE",
        })
    return result


def stop_all_monitors():
    """Stop all active monitors (called on engine shutdown)."""
    for sym in list(_active_monitors.keys()):
        stop_monitor(sym)
