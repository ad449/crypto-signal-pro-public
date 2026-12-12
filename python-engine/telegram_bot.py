"""
telegram_bot.py — Live Signal Notifications via Telegram
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Registers a callback with main.py's _notify_bot hook so every
signal that fires goes to Telegram immediately.

Uses tg_sender.py for proxy-rotating delivery (Telegram is
blocked at ISP level in Pakistan — tg_sender handles that).

Message format:
  🟢/🔴 SIGNAL TYPE — PAIR
  Entry / SL / TP / RR
  Confidence + tier
  Reasons (top 2)
  Strategy name

Called from main.py:
    from telegram_bot import init_telegram_bot
    init_telegram_bot(loop)
"""

import logging
import threading
import json
import os
import time
from datetime import datetime, timezone, timedelta

log = logging.getLogger('telegram_bot')

PKT = timezone(timedelta(hours=5))

# ── Dedup: don't send the same signal twice (engine can call _notify_bot
#    multiple times on restart recovery) ────────────────────────────────────────
_sent_ids: set = set()
_sent_lock = threading.Lock()

# ── Cooldown between sends (don't flood on burst signals) ─────────────────────
_last_send_time = 0.0
MIN_SEND_INTERVAL = 2.0  # seconds between messages


def _format_signal(sig: dict) -> str:
    """Format a signal dict into a Telegram HTML message."""
    pair     = sig.get('pair', '?')
    stype    = sig.get('type', 'LONG')
    tf       = sig.get('timeframe', '?')
    tier     = sig.get('tier', 'SILVER')
    conf     = sig.get('confidence', 0)
    entry    = sig.get('entry', 0)
    sl       = sig.get('stopLoss') or sig.get('stop_loss', 0)
    tp       = sig.get('takeProfit') or sig.get('take_profit', 0)
    rr       = sig.get('riskReward') or sig.get('risk_reward', 0)
    reasons  = sig.get('reasons', [])
    sig_id   = sig.get('id', '')[:8]

    # Strategy name
    try:
        ind   = sig.get('indicators') or {}
        if isinstance(ind, str):
            ind = json.loads(ind)
        strat = ind.get('setup_type') or ind.get('strategy') or 'SIGNAL'
    except Exception:
        strat = 'SIGNAL'

    # Direction emoji
    dir_emoji  = '🟢' if stype == 'LONG' else '🔴'
    tier_emoji = '🥇' if tier == 'GOLDEN' else '🥈'
    type_label = '📈 LONG' if stype == 'LONG' else '📉 SHORT'

    # Confidence bar (5 blocks)
    filled = round(conf / 20)
    conf_bar = '█' * filled + '░' * (5 - filled)

    # Format prices nicely
    def px(v):
        v = float(v or 0)
        if v > 1000:   return f'${v:,.2f}'
        if v > 1:      return f'${v:.4f}'
        return f'${v:.6f}'

    # Strategy display name
    strat_names = {
        'VOLUME_SPIKE_PUMP':    '⚡ Volume Spike',
        'BREAKOUT_LONG':        '🚀 Breakout Long',
        'PEAK_REVERSAL_SHORT':  '🎯 Peak Reversal',
        'FVG_FILL':             '📐 FVG Fill',
        'EMA_PULLBACK':         '📉 EMA Pullback Bull',
        'EMA50_PULLBACK':       '📉 EMA50 Pullback',
        'RSI_DIP_BULL':         '📉 RSI Dip Bull',
        'EMA_BEAR':             '🔻 EMA Bear',
        'RSI_PEAK_TURN':        '🔻 RSI Peak Turn',
        'RSI_REVERSAL':         '🔄 RSI Reversal',
        'MTF_SHORT':            '📉 MTF Short',
        'PUMP_REVERSAL':        '🔄 Pump Reversal',
    }
    strat_label = strat_names.get(strat, f'📊 {strat}')

    # Top 2 reasons (strip emoji clutter, keep it concise)
    top_reasons = reasons[:2] if reasons else []

    # Timestamp PKT
    ts = datetime.now(PKT).strftime('%H:%M PKT')

    # SL/TP distance %
    if entry and sl:
        sl_pct = abs(float(entry) - float(sl)) / float(entry) * 100
        tp_pct = abs(float(tp) - float(entry)) / float(entry) * 100 if tp else 0
        sl_tp_line = f"SL: <code>{px(sl)}</code> (-{sl_pct:.1f}%)  TP: <code>{px(tp)}</code> (+{tp_pct:.1f}%)"
    else:
        sl_tp_line = f"SL: <code>{px(sl)}</code>  TP: <code>{px(tp)}</code>"

    lines = [
        f"{dir_emoji} <b>{strat_label} — {pair}</b>  {tier_emoji}{tier}",
        f"",
        f"⏱ {tf} · {ts}  |  {type_label}",
        f"",
        f"💰 Entry: <code>{px(entry)}</code>",
        f"🎯 {sl_tp_line}",
        f"📊 RR: <b>1:{rr}</b>  |  Conf: {conf_bar} {conf}%",
    ]

    if top_reasons:
        lines.append("")
        for r in top_reasons:
            # Trim reason to max 80 chars to keep message tight
            r_clean = r[:80] + ('…' if len(r) > 80 else '')
            lines.append(f"• {r_clean}")

    lines += [
        "",
        f"🔗 <a href='https://crypto-trading-signals-eta.vercel.app'>Live Dashboard</a>  |  #{sig_id}",
    ]

    return '\n'.join(lines)


def _send_signal(sig: dict):
    """Called in a background thread for each signal."""
    global _last_send_time

    sig_id = sig.get('id', '')
    if not sig_id:
        return

    # Dedup
    with _sent_lock:
        if sig_id in _sent_ids:
            return
        _sent_ids.add(sig_id)
        # Keep set bounded
        if len(_sent_ids) > 500:
            _sent_ids.discard(next(iter(_sent_ids)))

    # Rate limit
    wait = MIN_SEND_INTERVAL - (time.time() - _last_send_time)
    if wait > 0:
        time.sleep(wait)
    _last_send_time = time.time()

    try:
        from tg_sender import send_telegram
        msg = _format_signal(sig)
        ok  = send_telegram(msg)
        if ok:
            log.info(f"[TG] Signal sent: {sig.get('pair')} {sig.get('type')} "
                     f"{sig.get('timeframe')} {sig.get('tier')} {sig.get('confidence')}%")
        else:
            log.warning(f"[TG] Signal send failed: {sig.get('pair')} {sig.get('id','')[:8]}")

        # ── Binance Square Write-to-Earn auto-queue ───────────────────────────
        # Formats signal as a Binance Square post with cashtags + referral link
        # and sends it to Telegram as copy-ready text.
        # You copy → paste into binance.com/en/square → earn 20-50% of reader fees.
        try:
            from square_poster import on_new_signal as _sq_post
            _sq_post(sig)
        except Exception as _sqe:
            log.debug(f'[Square] queue failed: {_sqe}')

    except Exception as e:
        log.warning(f"[TG] Signal notification error: {e}")


def _callback(sig: dict):
    """Non-blocking callback — fires signal send in a daemon thread."""
    t = threading.Thread(target=_send_signal, args=(sig,), daemon=True)
    t.start()


def init_telegram_bot(loop=None):
    """
    Register the Telegram signal callback with main.py.
    Called once at engine startup from main.py.
    """
    try:
        from main import register_bot_callback
        register_bot_callback(_callback)
        log.info("[TG] Telegram signal bot registered — signals will be sent via proxy")

        # Pre-warm the proxy pool in background so first signal sends fast
        def _prewarm():
            try:
                import json as _j
                cfg = _j.load(open(os.path.join(os.path.dirname(__file__), 'bot_config.json')))
                tok = cfg['telegram']['token']
                if cfg['telegram'].get('enabled', True):
                    from tg_sender import _ensure_pool
                    _ensure_pool(tok)
                    from tg_sender import pool_status
                    ps = pool_status()
                    log.info(f"[TG] Proxy pool ready: {ps['pool_size']} proxies")
            except Exception as e:
                log.warning(f"[TG] Proxy pool pre-warm failed: {e}")

        threading.Thread(target=_prewarm, daemon=True).start()

    except Exception as e:
        log.error(f"[TG] Failed to register callback: {e}")
        raise
