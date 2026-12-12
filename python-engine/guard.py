"""
guard.py — Position Guard Bot  [TRAIL-ONLY MODE]
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

You open trades manually on Binance.
This guard runs in the background and:

  1. Detects all your open futures positions
  2. Monitors price every 3 seconds
  3. ONLY trailing stop is active — NO fixed SL, NO TP
     🎯 Trail activates once price moves TRAIL_ACTIVATE_PCT in your favour
     🎯 Trail follows price with TRAIL_GAP_PCT gap
     🎯 When price reverses past the trail → MARKET close

NO paper mode — this is REAL trading only.
Only runs when you have open positions.

Run:
    python3 guard.py              # start guard
    python3 guard.py --status     # show current state

Auto-start via systemd: crypto-signal-guard.service
"""

import logging
import sys
import time
import hmac
import hashlib
import json
import os
import math
import signal
import threading
from datetime import datetime, timezone, timedelta
from typing import Optional

import requests

# ── Logging ────────────────────────────────────────────────────────────────────
logging.basicConfig(
    level   = logging.INFO,
    format  = "%(asctime)s [GUARD] %(message)s",
    datefmt = "%H:%M:%S",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(
            os.path.join(os.path.dirname(__file__), "guard.log"),
            mode='a'
        ),
    ]
)
log = logging.getLogger("guard")

# ── Config ─────────────────────────────────────────────────────────────────────
API_KEY    = ""
API_SECRET = ""

def _load_keys():
    """Load API keys from bot_config.json — allows updating without restart."""
    global API_KEY, API_SECRET
    try:
        import json as _json
        cfg_path = os.path.join(os.path.dirname(__file__), "bot_config.json")
        with open(cfg_path) as f:
            cfg = _json.load(f)
        API_KEY    = cfg.get("binance", {}).get("api_key", "")
        API_SECRET = cfg.get("binance", {}).get("api_secret", "")
    except Exception as e:
        log.warning(f"Could not load keys from bot_config.json: {e}")

_load_keys()

BASE        = "https://fapi.binance.com"
ENGINE_URL  = "http://localhost:8732"
POLL_SEC    = 3       # price check interval
SCAN_SEC    = 15      # position scan interval (check for new positions)
HDR         = {"X-MBX-APIKEY": API_KEY}

# ── Trail-only mode defaults (% of entry price) ───────────────────────────────
# Trail activates once price moves this % in your favour
TRAIL_ACTIVATE_PCT  = 0.008   # 0.8% move in profit before trail locks in
# Trail gap: how far behind the peak the trail stop sits
TRAIL_GAP_PCT       = 0.005   # 0.5% gap from peak

# ── Signed request helpers ─────────────────────────────────────────────────────
def _post(path: str, params: dict) -> dict:
    _load_keys()
    ts = int(time.time() * 1000)
    params.update({"timestamp": ts, "recvWindow": 5000})
    qs  = "&".join(f"{k}={v}" for k, v in params.items())
    sig = hmac.new(API_SECRET.encode(), qs.encode(), hashlib.sha256).hexdigest()
    r   = requests.post(f"{BASE}{path}?{qs}&signature={sig}", headers={"X-MBX-APIKEY": API_KEY}, timeout=10)
    return r.json()

def _get(path: str, params: dict = {}) -> dict:
    _load_keys()
    ts = int(time.time() * 1000)
    p  = dict(params)
    p.update({"timestamp": ts, "recvWindow": 5000})
    qs  = "&".join(f"{k}={v}" for k, v in p.items())
    sig = hmac.new(API_SECRET.encode(), qs.encode(), hashlib.sha256).hexdigest()
    r   = requests.get(f"{BASE}{path}?{qs}&signature={sig}", headers={"X-MBX-APIKEY": API_KEY}, timeout=10)
    return r.json()

def get_mark_price(symbol: str) -> Optional[float]:
    try:
        r = requests.get(f"{BASE}/fapi/v1/premiumIndex",
                         params={"symbol": symbol}, timeout=5)
        return float(r.json()["markPrice"])
    except:
        return None

def close_position(symbol: str, qty: float, side: str, reason: str) -> dict:
    """Close position via MARKET order."""
    close_side = "SELL" if side == "LONG" else "BUY"
    r = _post("/fapi/v1/order", {
        "symbol":     symbol,
        "side":       close_side,
        "type":       "MARKET",
        "quantity":   str(qty),
        "reduceOnly": "true",
    })
    log.info(f"[{symbol}] CLOSED — {reason} | orderId={r.get('orderId','?')}")
    return r

# ── Fetch open positions from Binance ──────────────────────────────────────────
def get_open_positions() -> list:
    data = _get("/fapi/v2/positionRisk")
    if not isinstance(data, list):
        return []
    return [
        {
            "symbol":      p["symbol"],
            "side":        "LONG" if float(p["positionAmt"]) > 0 else "SHORT",
            "qty":         abs(float(p["positionAmt"])),
            "entry":       float(p["entryPrice"]),
            "mark":        float(p["markPrice"]),
            "pnl":         float(p["unRealizedProfit"]),
            "leverage":    int(p["leverage"]),
            "margin_type": p["marginType"],
            "opened_at":   float(p.get("updateTime", 0)) / 1000,
        }
        for p in data if float(p.get("positionAmt", 0)) != 0
    ]

# ── Find matching signal from engine ──────────────────────────────────────────
def find_signal_for_position(pos: dict) -> Optional[dict]:
    """
    Look up a signal from the engine that matches this position.
    Matches by: pair + opened within last 2 hours.
    """
    try:
        r = requests.get(f"{ENGINE_URL}/signals?limit=50&all=true", timeout=5)
        sigs = r.json().get("signals", [])
        symbol = pos["symbol"]
        opened_at = pos["opened_at"]

        # Find the most recent signal for this pair opened near position entry
        candidates = [
            s for s in sigs
            if s["pair"] == symbol
            and abs(s["timestamp"] / 1000 - opened_at) < 7200   # within 2 hours
        ]
        if candidates:
            return max(candidates, key=lambda x: x["timestamp"])
    except Exception as e:
        log.warning(f"Signal lookup failed: {e}")
    return None

# ── Build trail levels for a position (trail-only, no SL/TP) ──────────────────
def build_levels(pos: dict, sig: Optional[dict]) -> dict:
    """
    Trail-only mode: compute trail_act and trail_gap purely from entry price %.
    SL and TP are unused — set to 0 as sentinels so PositionGuard skips them.
    """
    entry   = pos["entry"]
    is_long = pos["side"] == "LONG"

    trail_act = (entry * (1 + TRAIL_ACTIVATE_PCT)) if is_long else \
                (entry * (1 - TRAIL_ACTIVATE_PCT))
    trail_gap = entry * TRAIL_GAP_PCT

    return {
        "sl":        0.0,          # disabled
        "tp":        0.0,          # disabled
        "trail_act": trail_act,
        "trail_gap": trail_gap,
        "source":    f"trail-only (activate={TRAIL_ACTIVATE_PCT*100:.1f}% gap={TRAIL_GAP_PCT*100:.1f}%)",
    }

# ── Per-position monitor thread ────────────────────────────────────────────────
class PositionGuard(threading.Thread):
    def __init__(self, pos: dict, levels: dict):
        super().__init__(daemon=True)
        self.pos       = pos
        self.levels    = levels
        self.symbol    = pos["symbol"]
        self.side      = pos["side"]
        self.qty       = pos["qty"]
        self.entry     = pos["entry"]
        self.is_long   = pos["side"] == "LONG"

        self.sl        = levels["sl"]
        self.tp        = levels["tp"]
        self.trail_act = levels["trail_act"]
        self.trail_gap = levels["trail_gap"]

        self.peak          = self.entry
        self.trail_sl      = None   # set once trail activates
        self.trail_active  = False
        self.running       = True
        self.closed        = False

    def stop(self):
        self.running = False

    def run(self):
        log.info(
            f"[{self.symbol}] 🟢 Trail-only guard started | {self.side} {self.qty} @ ${self.entry:.6g} | "
            f"Trail activates @ ${self.trail_act:.6g} ({TRAIL_ACTIVATE_PCT*100:.1f}% from entry) | "
            f"Gap = {TRAIL_GAP_PCT*100:.1f}% | NO SL | NO TP"
        )

        while self.running and not self.closed:
            mark = get_mark_price(self.symbol)
            if mark is None:
                time.sleep(POLL_SEC)
                continue

            pnl = (mark - self.entry) * self.qty if self.is_long else \
                  (self.entry - mark) * self.qty

            # ── Update peak ──────────────────────────────────────────────────
            if self.is_long and mark > self.peak:
                self.peak = mark
            elif not self.is_long and mark < self.peak:
                self.peak = mark

            # ── Activate trailing stop ───────────────────────────────────────
            if not self.trail_active:
                if (self.is_long  and mark >= self.trail_act) or \
                   (not self.is_long and mark <= self.trail_act):
                    self.trail_active = True
                    # Set initial trail SL at peak - gap
                    self.trail_sl = (self.peak - self.trail_gap) if self.is_long else \
                                    (self.peak + self.trail_gap)
                    log.info(
                        f"[{self.symbol}] 🎯 TRAILING STOP ACTIVATED @ ${mark:.6g} | "
                        f"Trail SL = ${self.trail_sl:.6g}"
                    )
                else:
                    # Not yet activated — keep waiting, do NOT close
                    time.sleep(POLL_SEC)
                    continue

            # ── Move trailing SL with peak ───────────────────────────────────
            if self.is_long:
                new_sl = self.peak - self.trail_gap
                if new_sl > self.trail_sl:
                    self.trail_sl = new_sl
            else:
                new_sl = self.peak + self.trail_gap
                if new_sl < self.trail_sl:
                    self.trail_sl = new_sl

            # ── Check trail stop hit ─────────────────────────────────────────
            trail_hit = (self.is_long  and mark <= self.trail_sl) or \
                        (not self.is_long and mark >= self.trail_sl)

            if trail_hit:
                reason = f"TRAIL_STOP @ ${mark:.6g}  (trail_sl=${self.trail_sl:.6g}  peak=${self.peak:.6g})"
                close_position(self.symbol, self.qty, self.side, reason)
                self._log_close(reason, mark, pnl)
                self.closed = True
                return

            time.sleep(POLL_SEC)

        log.info(f"[{self.symbol}] Guard stopped")

    def _log_close(self, reason: str, mark: float, pnl: float):
        result = "WIN ✅" if pnl > 0 else "LOSS 🔴"
        log.info(
            f"[{self.symbol}] {result} | {reason} | "
            f"Entry=${self.entry:.6g}  Exit=${mark:.6g}  PnL=${pnl:+.4f}"
        )
        # Append to trade log
        log_path = os.path.join(os.path.dirname(__file__), "guard_trades.log")
        now_pkt  = (datetime.now(timezone.utc) + timedelta(hours=5)).strftime("%Y-%m-%d %H:%M PKT")
        line = (
            f"{now_pkt} | {result} | {self.symbol} {self.side} {self.qty} | "
            f"Entry=${self.entry:.6g} Exit=${mark:.6g} PnL=${pnl:+.4f} | {reason}\n"
        )
        with open(log_path, "a") as f:
            f.write(line)

# ── Main guard loop ────────────────────────────────────────────────────────────
active_guards: dict[str, PositionGuard] = {}

def show_status():
    now_pkt = (datetime.now(timezone.utc) + timedelta(hours=5)).strftime("%H:%M PKT")
    print(f"\n{'='*55}")
    print(f"  GUARD STATUS (TRAIL-ONLY) — {now_pkt}")
    print(f"{'='*55}")
    print(f"  Active guards: {len(active_guards)}")
    for sym, g in active_guards.items():
        if not g.closed:
            mark = get_mark_price(sym) or g.entry
            pnl  = (mark-g.entry)*g.qty if g.is_long else (g.entry-mark)*g.qty
            if g.trail_active and g.trail_sl is not None:
                trail_str = f"  Trail_SL=${g.trail_sl:.6g}  Peak=${g.peak:.6g}"
            else:
                trail_str = f"  Activates@${g.trail_act:.6g}"
            print(f"\n  {sym} {g.side} {g.qty}")
            print(f"    Entry:   ${g.entry:.6g}")
            print(f"    Mark:    ${mark:.6g}")
            print(f"    PnL:     ${pnl:+.4f}")
            print(f"    Trail:   {'🎯 ACTIVE' if g.trail_active else '⏳ waiting'}{trail_str}")
    print(f"{'='*55}")

def run_guard():
    log.info("="*55)
    log.info("  CRYPTO SIGNAL GUARD — TRAIL-ONLY MODE")
    log.info("  NO fixed SL | NO TP | Trailing stop only")
    log.info("  Trail activates after price moves in your favour")
    log.info("  then follows peak with a gap until reversal closes")
    log.info("="*55)

    # Verify connection — retry on IP failure instead of exiting
    max_retries = 12  # retry every 30s for 6 minutes
    for attempt in range(max_retries):
        try:
            _load_keys()
            bals = _get("/fapi/v2/balance")
            if isinstance(bals, dict):
                msg = bals.get("msg", str(bals))
                ip  = requests.get("https://api.ipify.org", timeout=3).text.strip()
                log.warning(f"[{attempt+1}/{max_retries}] Auth failed: {msg}")
                log.warning(f"  → Add IP {ip} to Binance API Management")
                if attempt < max_retries - 1:
                    time.sleep(30)
                    continue
                else:
                    log.error("Max retries reached. Guard will keep trying every 60s...")
                    break
            usdt  = next((b for b in bals if b["asset"] == "USDT"), None)
            avail = float(usdt["availableBalance"]) if usdt else 0.0
            log.info(f"✅ Connected | Balance: ${avail:.4f} USDT")
            break
        except Exception as e:
            log.error(f"Connection error: {e}")
            if attempt < max_retries - 1:
                time.sleep(30)

    log.info("Scanning for open positions every 15s...")
    log.info("Price monitor active every 3s per position")
    log.info("Press Ctrl+C to stop\n")

    def handle_exit(sig, frame):
        log.info("Guard stopping...")
        for g in active_guards.values():
            g.stop()
        sys.exit(0)

    signal.signal(signal.SIGINT,  handle_exit)
    signal.signal(signal.SIGTERM, handle_exit)

    scan_tick = 0
    while True:
        try:
            # Scan for positions every SCAN_SEC
            if scan_tick % (SCAN_SEC // POLL_SEC) == 0:
                positions = get_open_positions()

                # Remove guards for closed positions
                for sym in list(active_guards.keys()):
                    g = active_guards[sym]
                    if g.closed:
                        del active_guards[sym]
                        continue
                    # Check if position still open on Binance
                    still_open = any(p["symbol"] == sym for p in positions)
                    if not still_open:
                        g.stop()
                        del active_guards[sym]
                        log.info(f"[{sym}] Position closed externally — guard removed")

                # Start guards for new positions
                for pos in positions:
                    sym = pos["symbol"]
                    if sym in active_guards:
                        continue  # already guarded

                    log.info(f"[{sym}] New position detected: {pos['side']} {pos['qty']} @ ${pos['entry']:.6g}")

                    # Find matching signal
                    sig = find_signal_for_position(pos)
                    if sig:
                        log.info(f"[{sym}] Matched signal: {sig['tier']} {sig['timeframe']} {sig['confidence']}% conf")
                    else:
                        log.info(f"[{sym}] No matching signal — using default SL/TP levels")

                    levels = build_levels(pos, sig)
                    guard  = PositionGuard(pos, levels)
                    guard.start()
                    active_guards[sym] = guard

                # Status log every 5 scans
                if scan_tick % (5 * SCAN_SEC // POLL_SEC) == 0 and scan_tick > 0:
                    active = [(sym, g) for sym, g in active_guards.items() if not g.closed]
                    if active:
                        log.info(f"Active guards: {len(active)} | " +
                                 " | ".join(f"{s}:{g.side}" for s, g in active))
                    else:
                        log.info("No open positions — guard idle, waiting...")

            scan_tick += 1
            time.sleep(POLL_SEC)

        except Exception as e:
            log.error(f"Guard loop error: {e}")
            time.sleep(10)


# ── Public API — callable from main.py via import ─────────────────────────────

def register_position_direct(pos: dict, levels: dict):
    """
    Called immediately after a trade is placed by /auto-trade.
    Bypasses the 15-second position scan — starts guarding right away.

    pos    = { symbol, side, qty, entry, mark, pnl, leverage, margin_type, opened_at }
    levels = { sl, tp, trail_act, trail_gap, source }
    """
    sym = pos["symbol"]

    # Don't double-register
    if sym in active_guards and not active_guards[sym].closed:
        log.info(f"[{sym}] Guard already active — skipping duplicate registration")
        return

    # Validate levels
    if not levels.get("sl") or not levels.get("tp"):
        log.warning(f"[{sym}] register_position_direct: missing sl/tp — using defaults")
        levels = build_levels(pos, None)

    log.info(
        f"[{sym}] Direct registration | {pos['side']} {pos['qty']} @ ${pos['entry']:.6g} | "
        f"SL=${levels['sl']:.6g}  TP=${levels['tp']:.6g}  "
        f"Trail@${levels.get('trail_act',0):.6g} | {levels.get('source','auto-trade')}"
    )

    guard = PositionGuard(pos, levels)
    guard.start()
    active_guards[sym] = guard


def stop_guard_for(symbol: str):
    """Stop the guard thread for a specific symbol (called after manual close)."""
    if symbol in active_guards:
        active_guards[symbol].stop()
        del active_guards[symbol]
        log.info(f"[{symbol}] Guard stopped (manual close)")


def get_guard_status() -> dict:
    """
    Returns current state of all active guards.
    Called by /guard-status endpoint in main.py.
    """
    running = []
    for sym, g in list(active_guards.items()):
        if g.closed:
            continue
        mark = get_mark_price(sym) or g.entry
        pnl  = (mark - g.entry) * g.qty if g.is_long else (g.entry - mark) * g.qty
        running.append({
            "symbol":        sym,
            "side":          g.side,
            "qty":           g.qty,
            "entry":         g.entry,
            "mark":          mark,
            "pnl":           round(pnl, 4),
            "trail_act":     g.trail_act,
            "trail_sl":      round(g.trail_sl, 8) if g.trail_sl is not None else None,
            "trail_active":  g.trail_active,
            "peak":          round(g.peak, 8),
        })
    return {
        "running":  len(running) > 0,
        "guards":   running,
        "count":    len(running),
    }


# ── Entry point ────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    if "--status" in sys.argv:
        positions = get_open_positions()
        print(f"\nOpen positions: {len(positions)}")
        for p in positions:
            print(f"  {p['symbol']:<14} {p['side']:<5} qty={p['qty']}  "
                  f"entry=${p['entry']:.6g}  PnL=${p['pnl']:+.4f}")
        show_status()
        sys.exit(0)

    run_guard()
