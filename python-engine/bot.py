"""
bot.py — Crypto Signal Pro Auto-Trading Bot
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Flow:
  1. Load config (bot_config.json)
  2. Poll engine /signals every 10s for new PENDING signals
  3. For each new signal — apply plan filters:
       ✅ Tier SILVER or GOLDEN
       ✅ Confidence ≥ 75%
       ✅ SL distance 0.3%–3.0%
       ✅ Not lost max_daily_loss today
       ✅ Not exceeded max_trades_day today
       ✅ Pair not in cooldown
  4. Place trade on Binance via trader.py:
       ⚡ MARKET entry
       🛑 STOP_MARKET (SL)
       ✅ TAKE_PROFIT_MARKET (TP)
       🎯 TRAILING_STOP_MARKET
  5. Log result + update daily state
  6. Monitor open positions every 60s

Run:
  python3 bot.py              # paper mode (no real orders)
  python3 bot.py --live       # live trading (requires API keys)
  python3 bot.py --status     # show current state and exit
"""

import json
import logging
import math
import os
import sys
import time
from datetime import datetime, timezone, timedelta
from typing import Optional
import urllib.request

# ── Optional import for real trading ─────────────────────────────────────────
try:
    from trader import execute_trade, test_connection, get_balance, get_open_positions
    TRADER_AVAILABLE = True
except ImportError:
    TRADER_AVAILABLE = False

# ── Logging ───────────────────────────────────────────────────────────────────
log = logging.getLogger("bot")
logging.basicConfig(
    level   = logging.INFO,
    format  = "%(asctime)s [BOT] %(message)s",
    datefmt = "%H:%M:%S",
    handlers=[
        logging.StreamHandler(sys.stdout),
    ]
)

ENGINE_URL = "http://localhost:8732"
CONFIG_FILE = os.path.join(os.path.dirname(__file__), "bot_config.json")

# ── State ─────────────────────────────────────────────────────────────────────
seen_signal_ids: set   = set()
cooldowns:       dict  = {}    # pair_tf → unix timestamp until cooldown expires
daily_trades:    dict  = {}    # date_str → count
daily_pnl:       dict  = {}    # date_str → $ pnl
capital:         float = 70.0  # updated after each trade
open_bot_trades: list  = []    # [{signal, order_ids, entry, qty, ...}]


# ── Config ────────────────────────────────────────────────────────────────────
def load_config() -> dict:
    with open(CONFIG_FILE) as f:
        cfg = json.load(f)
    # Remove comment keys
    return {k: v for k, v in cfg.items() if not k.startswith("_")}


# ── Engine API ────────────────────────────────────────────────────────────────
def fetch_signals() -> list:
    try:
        url = f"{ENGINE_URL}/signals?limit=20"
        r   = urllib.request.urlopen(url, timeout=5)
        return json.loads(r.read()).get("signals", [])
    except Exception as e:
        log.warning(f"Engine unreachable: {e}")
        return []


def fetch_performance() -> dict:
    try:
        r = urllib.request.urlopen(f"{ENGINE_URL}/performance", timeout=5)
        return json.loads(r.read())
    except:
        return {}


# ── Filters ───────────────────────────────────────────────────────────────────
def passes_filters(sig: dict, plan: dict) -> tuple[bool, str]:
    tier = sig.get("tier", "NORMAL")
    conf = sig.get("confidence", 0)
    entry = float(sig.get("entry", 0))
    sl    = float(sig.get("stopLoss", 0))
    if entry <= 0 or sl <= 0:
        return False, "Invalid entry/SL"

    sl_pct = abs(entry - sl) / entry

    if tier not in plan["min_tiers"]:
        return False, f"Tier {tier} not in {plan['min_tiers']}"
    if conf < plan["min_confidence"]:
        return False, f"Confidence {conf}% < {plan['min_confidence']}%"
    if sl_pct < 0.003:
        return False, f"SL too tight ({sl_pct*100:.2f}% < 0.3%)"
    if sl_pct > 0.030:
        return False, f"SL too wide ({sl_pct*100:.2f}% > 3.0%)"

    today     = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    trades_td = daily_trades.get(today, 0)
    pnl_td    = daily_pnl.get(today, 0.0)

    if trades_td >= plan["max_trades_day"]:
        return False, f"Max trades reached today ({trades_td})"
    if pnl_td <= -plan["max_daily_loss"]:
        return False, f"Daily loss limit hit (${pnl_td:.2f})"

    ck = f"{sig['pair']}_{sig['timeframe']}"
    if cooldowns.get(ck, 0) > time.time():
        remaining = round((cooldowns[ck] - time.time()) / 60)
        return False, f"{sig['pair']} in cooldown ({remaining}min left)"

    return True, "OK"


# ── Position sizing ───────────────────────────────────────────────────────────
def calc_size(sig: dict, plan: dict) -> tuple[float, float, float]:
    """Returns (qty, notional, margin_used)"""
    entry  = float(sig["entry"])
    sl     = float(sig["stopLoss"])
    sl_pct = abs(entry - sl) / entry
    risk   = capital * plan["risk_pct"]
    notional  = risk / sl_pct
    qty       = notional / entry
    margin    = notional / plan["leverage"]
    return round(qty, 4), round(notional, 2), round(margin, 2)


# ── Paper trade ───────────────────────────────────────────────────────────────
def paper_trade(sig: dict, plan: dict) -> dict:
    qty, notional, margin = calc_size(sig, plan)
    log.info(f"  [PAPER] Would place: {sig['type']} {sig['pair']} {sig['timeframe']}")
    log.info(f"  [PAPER]   Entry:   ${sig['entry']}")
    log.info(f"  [PAPER]   SL:      ${sig['stopLoss']}")
    log.info(f"  [PAPER]   TP:      ${sig['takeProfit']}")
    log.info(f"  [PAPER]   Trail:   activates @ ${sig.get('trailActivate','?')}")
    log.info(f"  [PAPER]   Qty:     {qty}  Notional: ${notional}  Margin: ${margin}")
    return {
        "success":     True,
        "paper":       True,
        "orderId":     f"PAPER_{int(time.time())}",
        "filledPrice": float(sig["entry"]),
        "qty":         qty,
        "notional":    notional,
        "marginUsed":  margin,
    }


# ── Live trade ────────────────────────────────────────────────────────────────
def live_trade(sig: dict, plan: dict, binance_cfg: dict) -> dict:
    if not TRADER_AVAILABLE:
        return {"success": False, "error": "trader.py not available"}

    # Build config dict for trader.py
    cfg = {
        "apiKey":         binance_cfg["api_key"],
        "apiSecret":      binance_cfg["api_secret"],
        "testnet":        binance_cfg.get("testnet", False),
        "leverage":       plan["leverage"],
        "marginType":     plan["margin_type"],
        "sizeMode":       "risk",
        "riskPerTrade":   round(capital * plan["risk_pct"], 4),
        "capitalPerTrade":round(capital * plan["risk_pct"] / plan["leverage"] * plan["leverage"], 4),
    }
    return execute_trade(sig, cfg)


# ── Handle new signal ─────────────────────────────────────────────────────────
def handle_signal(sig: dict, plan: dict, binance_cfg: dict, paper_mode: bool):
    global capital

    sig_id = sig.get("id", "")
    pair   = sig.get("pair", "")
    tf     = sig.get("timeframe", "")
    tier   = sig.get("tier", "")
    conf   = sig.get("confidence", 0)

    log.info(f"New signal: {tier} {pair} {tf} | conf={conf}% | type={sig.get('type')}")

    ok, reason = passes_filters(sig, plan)
    if not ok:
        log.info(f"  ↳ Skipped: {reason}")
        return

    log.info(f"  ↳ Passed all filters — {'PAPER' if paper_mode else 'LIVE'} trade")

    # Place trade
    if paper_mode:
        result = paper_trade(sig, plan)
    else:
        result = live_trade(sig, plan, binance_cfg)

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    if result.get("success"):
        daily_trades[today] = daily_trades.get(today, 0) + 1
        open_bot_trades.append({
            "signal":      sig,
            "result":      result,
            "opened_at":   time.time(),
            "paper":       paper_mode,
        })
        log.info(f"  ↳ {'📄 PAPER' if paper_mode else '🚀 LIVE'} trade opened!")
        log.info(f"     Filled @ ${result.get('filledPrice', sig['entry'])}")
        log.info(f"     SL:    ${sig['stopLoss']}")
        log.info(f"     TP:    ${sig['takeProfit']}")
        log.info(f"     Trail: activates @ ${sig.get('trailActivate','?')}")
        log.info(f"     Orders: entry={result.get('orderId')} SL={result.get('slOrderId')} TP={result.get('tpOrderId')} trail={result.get('trailOrderId')}")
        write_trade_log(sig, result, paper_mode)
    else:
        log.error(f"  ↳ Trade FAILED: {result.get('error')}")

        # Set cooldown on failure
        ck = f"{pair}_{tf}"
        cooldowns[ck] = time.time() + plan["cooldown_hours"] * 3600


# ── Trade log ─────────────────────────────────────────────────────────────────
def write_trade_log(sig: dict, result: dict, paper: bool):
    log_path = os.path.join(os.path.dirname(__file__), "bot_trades.log")
    now_pkt  = (datetime.now(timezone.utc) + timedelta(hours=5)).strftime("%Y-%m-%d %H:%M PKT")
    line = (
        f"{now_pkt} | {'PAPER' if paper else 'LIVE'} | "
        f"{sig.get('type')} {sig.get('pair')} {sig.get('timeframe')} | "
        f"{sig.get('tier')} {sig.get('confidence')}% | "
        f"Entry ${result.get('filledPrice', sig.get('entry'))} | "
        f"SL ${sig.get('stopLoss')} TP ${sig.get('takeProfit')} | "
        f"Trail @ ${sig.get('trailActivate','?')} | "
        f"Qty {result.get('qty','?')} Notional ${result.get('notional','?')} | "
        f"orderId={result.get('orderId','?')}\n"
    )
    with open(log_path, "a") as f:
        f.write(line)


# ── Status display ────────────────────────────────────────────────────────────
def show_status(plan: dict, paper_mode: bool, binance_cfg: dict):
    now_pkt = (datetime.now(timezone.utc) + timedelta(hours=5)).strftime("%H:%M PKT")
    today   = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    print()
    print("=" * 58)
    print(f"  🤖 BOT STATUS — {now_pkt}")
    print("=" * 58)
    print(f"  Mode:          {'📄 PAPER (no real orders)' if paper_mode else '🔴 LIVE TRADING'}")
    print(f"  Capital:       ${capital:.2f} USDT")
    print(f"  Risk/trade:    {plan['risk_pct']*100:.0f}% = ${capital*plan['risk_pct']:.2f}")
    print(f"  Leverage:      {plan['leverage']}x")
    print(f"  Filters:       {plan['min_tiers']} | conf≥{plan['min_confidence']}%")
    print()
    print(f"  Today ({today}):")
    print(f"    Trades:      {daily_trades.get(today,0)}/{plan['max_trades_day']}")
    print(f"    P&L:         ${daily_pnl.get(today,0.0):+.3f}")
    print(f"    Open trades: {len(open_bot_trades)}")
    print()

    # Engine status
    try:
        r = urllib.request.urlopen(f"{ENGINE_URL}/health", timeout=3)
        d = json.loads(r.read())
        print(f"  Engine:        ✅ {d['status']} | {d['pairs_monitored']} pairs")
    except:
        print(f"  Engine:        ❌ offline")

    # Balance (live only)
    if not paper_mode and binance_cfg.get("api_key"):
        try:
            from trader import get_balance
            bal = get_balance(binance_cfg["api_key"], binance_cfg["api_secret"],
                              binance_cfg.get("testnet", False))
            print(f"  Binance bal:   ${bal.get('balance',0):.2f} USDT")
        except:
            pass

    # Cooldowns
    active_cooldowns = {k: v for k, v in cooldowns.items() if v > time.time()}
    if active_cooldowns:
        print(f"\n  Cooldowns ({len(active_cooldowns)}):")
        for k, v in active_cooldowns.items():
            print(f"    {k}: {round((v-time.time())/60)}min remaining")

    # Open trades
    if open_bot_trades:
        print(f"\n  Open trades ({len(open_bot_trades)}):")
        for t in open_bot_trades:
            s = t["signal"]
            age = round((time.time() - t["opened_at"]) / 60)
            print(f"    {s['pair']} {s['timeframe']} | entry ${s['entry']} | {age}min ago")

    print("=" * 58)


# ── Main loop ─────────────────────────────────────────────────────────────────
def run_bot(paper_mode: bool = True):
    cfg        = load_config()
    plan       = cfg["plan"]
    binance    = cfg["binance"]
    global capital
    capital    = plan["capital"]

    mode_str = "📄 PAPER MODE" if paper_mode else "🔴 LIVE TRADING"
    log.info(f"{'='*55}")
    log.info(f"  Crypto Signal Pro Bot starting — {mode_str}")
    log.info(f"  Capital: ${capital} | Risk: {plan['risk_pct']*100:.0f}% | Lev: {plan['leverage']}x")
    log.info(f"  Filters: {plan['min_tiers']} | conf≥{plan['min_confidence']}%")
    log.info(f"  Limits:  max {plan['max_trades_day']} trades/day | stop at -${plan['max_daily_loss']}")
    log.info(f"{'='*55}")

    # Test connection for live mode
    if not paper_mode:
        if not binance.get("api_key") or not binance.get("api_secret"):
            log.error("❌ API key/secret not configured in bot_config.json!")
            log.error("   Add your Binance API keys and set paper_mode=false")
            sys.exit(1)
        if TRADER_AVAILABLE:
            log.info("Testing Binance connection...")
            result = test_connection(binance["api_key"], binance["api_secret"],
                                     binance.get("testnet", False))
            if result.get("ok"):
                log.info(f"✅ Connected | Balance: ${result.get('balance',0):.2f} USDT")
            else:
                log.error(f"❌ Connection failed: {result.get('error')}")
                sys.exit(1)

    log.info("Polling engine for signals every 10s...")
    log.info("Press Ctrl+C to stop\n")

    # Try to register a direct callback with the engine (instant, no polling delay)
    try:
        import sys, os
        sys.path.insert(0, os.path.dirname(__file__))
        import main as engine_main
        def on_signal(sig):
            if sig.get("id", "") not in seen_signal_ids:
                handle_signal(sig, plan, binance, paper_mode)
        engine_main.register_bot_callback(on_signal)
        log.info("✅ Registered direct signal callback (instant execution)")
        USE_CALLBACK = True
    except Exception as e:
        log.info(f"Direct callback unavailable ({e}) — using polling fallback")
        USE_CALLBACK = False

    poll_count = 0
    while True:
        try:
            poll_count += 1

            # Poll only if direct callback not available
            if not USE_CALLBACK:
                signals = fetch_signals()
                for sig in signals:
                    sig_id = sig.get("id", "")
                    if sig_id in seen_signal_ids:
                        continue
                    seen_signal_ids.add(sig_id)
                    if len(seen_signal_ids) > 500:
                        oldest = next(iter(seen_signal_ids))
                        seen_signal_ids.discard(oldest)
                    handle_signal(sig, plan, binance, paper_mode)

            # Status every 5 min (30 × 10s)
            if poll_count % 30 == 0:
                today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                now_pkt = (datetime.now(timezone.utc)+timedelta(hours=5)).strftime("%H:%M")
                log.info(
                    f"[{now_pkt} PKT] Alive | "
                    f"Seen: {len(seen_signal_ids)} signals | "
                    f"Today: {daily_trades.get(today,0)} trades "
                    f"${daily_pnl.get(today,0.0):+.2f} P&L | "
                    f"Capital: ${capital:.2f}"
                )

            time.sleep(10 if not USE_CALLBACK else 60)

        except KeyboardInterrupt:
            log.info("\nBot stopped by user")
            show_status(plan, paper_mode, binance)
            break
        except Exception as e:
            log.error(f"Bot error: {e}")
            time.sleep(30)


# ── Entry point ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    live_mode   = "--live"   in sys.argv
    status_mode = "--status" in sys.argv
    paper_mode  = not live_mode

    if status_mode:
        cfg  = load_config()
        show_status(cfg["plan"], not live_mode, cfg["binance"])
        sys.exit(0)

    if live_mode:
        print()
        print("⚠️  LIVE TRADING MODE — real money will be used!")
        print("   Press Enter to confirm, Ctrl+C to cancel...")
        try:
            input()
        except KeyboardInterrupt:
            print("Cancelled.")
            sys.exit(0)

    run_bot(paper_mode=paper_mode)
