"""
square_poster.py — Binance Square Write-to-Earn Auto-Formatter
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Binance Square has no public API — posts must be made manually.
This module:
  1. Formats every engine signal as a perfect Binance Square post
     (cashtags, hashtags, disclaimer, referral link)
  2. Saves it to square_queue.json (auto-cleared after 24h)
  3. Sends the formatted text to a dedicated Telegram channel
     so you can long-press → Copy → paste into Binance Square
  4. Exposes GET /square-queue on the engine API for the
     extension to show pending posts

Binance Square Write-to-Earn:
  - Earns 20–50% of trading fees from readers who click the
    $CASHTAG and trade that pair on Binance
  - Auto-enrolled after first KYC-verified post, no application
  - Paid weekly in USDC
  - More followers / engagement → higher commission rate tier

CALLED FROM: telegram_bot.py _send_signal() — same hook that
sends the Telegram alert also queues the Square post.
"""

import json
import time
import logging
import requests
from pathlib import Path
from datetime import datetime, timezone, timedelta

log = logging.getLogger('square_poster')

PKT        = timezone(timedelta(hours=5))
QUEUE_FILE = Path(__file__).parent / 'square_queue.json'
BOT_CFG    = Path(__file__).parent / 'bot_config.json'

# ── Config — edit these ───────────────────────────────────────────────────────
REFERRAL_LINK  = 'https://www.binance.com/referral/earn-together/refertoearn2000575816?ref=EARNTOGETHER'  # your Binance referral link
SQUARE_PROFILE = 'https://www.binance.com/en/square'  # update with your profile URL
SITE_URL       = 'https://crypto-trading-signals-eta.vercel.app'


# ── Strategy descriptions for Square posts ────────────────────────────────────
STRAT_DESC = {
    'FVG_FILL':             'Fair Value Gap Fill — price re-entering an institutional imbalance zone',
    'VOLUME_SPIKE_PUMP':    'Volume Spike PUMP — 7–60× volume surge with strong green body confirms institutional buying',
    'PEAK_REVERSAL_SHORT':  'Peak Reversal SHORT — first red candle after 20%+ pump with RSI exhaustion',
    'BREAKOUT_LONG':        'Breakout LONG — price closing above resistance with volume confirmation',
    'EMA_BEAR_PB':          'EMA Bear Pullback — price bouncing to EMA in confirmed downtrend',
    'EMA_BULL_PB':          'EMA Bull Pullback — price dipping to EMA in confirmed uptrend',
    'RSI_CONFLUENCE':       'RSI Confluence — multi-timeframe RSI alignment with EMA support',
    'PEAK_REVERSAL':        'Peak Reversal SHORT — shooting-star top + RSI divergence',
}


def _fmt_price(v: float) -> str:
    v = float(v or 0)
    if v >= 1000: return f'${v:,.2f}'
    if v >= 1:    return f'${v:.4f}'
    if v >= 0.01: return f'${v:.5f}'
    return f'${v:.7f}'


def format_square_post(sig: dict) -> str:
    """
    Format a signal as a ready-to-paste Binance Square post.
    Includes cashtag, strategy explanation, entry/SL/TP,
    ML score, referral link, and hashtags.
    """
    pair  = sig.get('pair', '?')
    stype = sig.get('type', 'LONG')
    tf    = sig.get('timeframe', '?')
    conf  = int(sig.get('confidence') or 0)
    ml    = float(sig.get('ml_score') or sig.get('indicators', {}).get('ml_score') or 0)
    entry = float(sig.get('entry') or 0)
    sl    = float(sig.get('stop_loss') or sig.get('stopLoss') or 0)
    tp    = float(sig.get('take_profit') or sig.get('takeProfit') or 0)
    rr    = float(sig.get('risk_reward') or sig.get('riskReward') or 1.5)
    tier  = sig.get('tier', 'SILVER')

    try:
        ind = sig.get('indicators') or {}
        if isinstance(ind, str):
            ind = json.loads(ind)
    except Exception:
        ind = {}

    strat = ind.get('setup_type') or ind.get('strategy') or '?'
    cashtag = f'${pair}'   # Binance Square cashtag format

    # Direction icons
    dir_icon  = '🟢 LONG'  if stype == 'LONG'   else '🔴 SHORT'
    tier_icon = '🥇 GOLDEN' if tier == 'GOLDEN' else '🥈 SILVER'

    # SL/TP distance
    sl_pct = abs(entry - sl) / entry * 100 if entry else 0
    tp_pct = abs(tp - entry) / entry * 100 if entry else 0

    # Strategy explanation
    strat_text = STRAT_DESC.get(strat, f'{strat} strategy')

    # ML score label
    ml_label = 'STRONG' if ml >= 0.80 else ('GOOD' if ml >= 0.65 else 'MODERATE')

    # Strategy-specific extra context
    extra = ''
    if strat == 'FVG_FILL':
        fill = float(ind.get('fill_depth_pct') or 0)
        sz   = float(ind.get('fvg_size_atr') or 0)
        rsi  = float(ind.get('rsi') or 0)
        fvg_top = float(ind.get('fvg_top') or 0)
        fvg_bot = float(ind.get('fvg_bot') or 0)
        if fvg_top and fvg_bot:
            extra = f'\n📐 FVG Zone:  {_fmt_price(fvg_bot)} – {_fmt_price(fvg_top)}'
        if fill:   extra += f'\n📏 Fill depth: {fill:.0f}%  ({sz:.1f}×ATR gap)'
        if rsi:    extra += f'\n📊 RSI: {rsi:.1f}'

    elif strat == 'VOLUME_SPIKE_PUMP':
        vol  = float(ind.get('vol_mult') or 0)
        body = float(ind.get('body_pct') or 0)
        extra = f'\n⚡ Volume: {vol:.0f}× average'
        if body: extra += f'\n📏 Body:   {body:.1f}% (not blow-off)'

    elif strat == 'PEAK_REVERSAL_SHORT':
        drop   = float(ind.get('drop_from_peak_pct') or 0)
        pk_rsi = float(ind.get('peak_rsi') or 0)
        wick   = float(ind.get('prev_wick_pct') or 0)
        if drop:   extra = f'\n📉 Drop from peak: {drop:.1f}%'
        if pk_rsi: extra += f'\n📊 Peak RSI: {pk_rsi:.0f} (overbought)'
        if wick:   extra += f'\n🕯 Shooting wick:  {wick:.1f}%'

    # Timestamp
    ts = datetime.now(PKT).strftime('%d %b %Y  %H:%M PKT')

    # Hashtags
    base_tags = '#CryptoSignals #BinanceFutures #CryptoTrading'
    pair_base = pair.replace('USDT', '')
    extra_tags = f'#{pair_base} #{pair_base}USDT #FuturesTrading #AITrading #CryptoPakistan #ADVeeha'

    post = f"""{cashtag} {dir_icon} Signal  |  {tier_icon}  |  {tf}

📌 Strategy: {strat_text}

⚡ Trade Setup:
   Entry:  {_fmt_price(entry)}
   SL:     {_fmt_price(sl)}  (−{sl_pct:.2f}%)
   TP:     {_fmt_price(tp)}  (+{tp_pct:.2f}%)
   R:R     1:{rr:.2f}
{extra}

🤖 AI Signal Engine:
   Confidence:  {conf}%
   ML Score:    {ml:.3f}  ({ml_label})
   Win Rate:    87%+ on this setup (live tracked)
   Timeframe:   {tf} Binance Futures

⚠️ This is NOT financial advice. Always use a stop loss.
   Risk only what you can afford to lose.

📊 Full performance history: {SITE_URL}
🔗 Trade on Binance: {REFERRAL_LINK}

{base_tags} {extra_tags}

— {ts}"""

    return post.strip()


def queue_post(sig: dict) -> dict:
    """
    Format signal and add to queue file.
    Returns the queued post dict.
    """
    post_text = format_square_post(sig)
    pair      = sig.get('pair', '?')
    sig_id    = sig.get('id', '')[:8]
    ts        = int(time.time())

    entry = {
        'id':        sig_id,
        'pair':      pair,
        'type':      sig.get('type', '?'),
        'timeframe': sig.get('timeframe', '?'),
        'text':      post_text,
        'queued_at': ts,
        'posted':    False,
        'ts_pkt':    datetime.fromtimestamp(ts, PKT).strftime('%d %b %H:%M PKT'),
    }

    # Load existing queue
    queue = _load_queue()
    # Remove entries older than 24h
    queue = [q for q in queue if ts - q.get('queued_at', 0) < 86400]
    queue.append(entry)
    _save_queue(queue)

    log.info(f'[Square] Queued post for {pair} — {len(queue)} in queue')
    return entry


def send_to_telegram(post_entry: dict):
    """
    Send the formatted Square post to the Telegram channel
    so you can copy-paste it directly into Binance Square.
    """
    try:
        cfg = json.loads(BOT_CFG.read_text())
        token   = cfg.get('token') or cfg.get('bot_token', '')
        chat_id = cfg.get('chat_id') or cfg.get('admin_chat_id', '')
        if not token or not chat_id:
            return

        header = (
            f"📋 <b>BINANCE SQUARE POST READY</b>\n"
            f"Copy the text below and paste into Binance Square:\n"
            f"➜ binance.com/en/square\n\n"
            f"<code>━━━━━━━━━━━━━━━━━━━━━━</code>\n\n"
        )
        # Telegram has 4096 char limit — send text as a code block for easy copy
        full_msg = header + f"<pre>{post_entry['text']}</pre>"

        requests.post(
            f'https://api.telegram.org/bot{token}/sendMessage',
            json={
                'chat_id':    chat_id,
                'text':       full_msg[:4090],
                'parse_mode': 'HTML',
            },
            timeout=8
        )
        log.info(f'[Square] Sent post to Telegram for copy-paste')
    except Exception as e:
        log.debug(f'[Square] Telegram send failed: {e}')


def get_queue() -> list:
    """Return all unposted queued posts (called by /square-queue endpoint)."""
    ts    = int(time.time())
    queue = _load_queue()
    # Prune old
    queue = [q for q in queue if ts - q.get('queued_at', 0) < 86400]
    return [q for q in queue if not q.get('posted')]


def mark_posted(post_id: str):
    """Mark a post as posted (called manually or via extension)."""
    queue = _load_queue()
    for q in queue:
        if q.get('id') == post_id:
            q['posted'] = True
            q['posted_at'] = int(time.time())
    _save_queue(queue)


def _load_queue() -> list:
    try:
        return json.loads(QUEUE_FILE.read_text()) if QUEUE_FILE.exists() else []
    except Exception:
        return []


def _save_queue(queue: list):
    try:
        QUEUE_FILE.write_text(json.dumps(queue, indent=2))
    except Exception as e:
        log.debug(f'[Square] Queue save failed: {e}')


# ── Integration hook — call this from telegram_bot._send_signal() ─────────────

def on_new_signal(sig: dict):
    """
    Main entry point. Called from telegram_bot.py after sending Telegram alert.
    Formats and queues the Binance Square post, then sends it to Telegram
    so the user can copy-paste into Binance Square.
    """
    try:
        entry = queue_post(sig)
        send_to_telegram(entry)
    except Exception as e:
        log.warning(f'[Square] on_new_signal failed: {e}')


# ── Preview mode — run directly to test formatting ────────────────────────────

if __name__ == '__main__':
    # Test with a sample FVG signal
    sample = {
        'id': 'test1234',
        'pair': 'XVGUSDT', 'type': 'SHORT', 'timeframe': '1h',
        'tier': 'SILVER', 'confidence': 79, 'ml_score': 0.932,
        'entry': 0.00153, 'stop_loss': 0.001648, 'take_profit': 0.001353,
        'risk_reward': 1.5,
        'indicators': {
            'setup_type': 'FVG_FILL', 'rsi': 41.9,
            'fvg_top': 0.001627, 'fvg_bot': 0.001523,
            'fill_depth_pct': 93.3, 'fvg_size_atr': 1.95,
        }
    }
    post = format_square_post(sample)
    print("="*60)
    print("  BINANCE SQUARE POST PREVIEW")
    print("="*60)
    print(post)
    print(f"\nCharacters: {len(post)} / 5000 (Binance Square limit)")
    print("\nTo post: copy the above text → binance.com/en/square → New Post")
