"""
ai_watchdog.py — Crypto Signal Pro AI Watchdog
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Runs every 15 minutes. Gathers system snapshot, applies hard rules
instantly, then sends a compact JSON snapshot to Gemini for analyst
commentary. Delivers combined report via Telegram.

SAFETY: Gemini is advisory only — it never edits thresholds or
trades. All hard-rule alerts fire immediately without LLM.
"""

import json, sqlite3, time, requests, logging, os
from datetime import datetime, timezone, timedelta
from pathlib import Path

PKT        = timezone(timedelta(hours=5))
ENGINE_URL = 'http://localhost:8732'
DB_PATH    = Path(__file__).parent / 'signals.db'
CFG_PATH   = Path(__file__).parent / 'ai_config.json'
BT         = ('backtest','bt_pattern','backtest_good','backtest_ema','backtest_seed','test')

# Model rotation — tries each in order until one succeeds (quota cycling)
GEMINI_MODELS = [
    'gemini-3.5-flash',
    'gemini-3.5-flash-lite',
    'gemini-3.7-flash',
    'gemini-3.8-flash',
]

logging.basicConfig(level=logging.INFO, format='%(asctime)s [WATCHDOG] %(message)s')
log = logging.getLogger('watchdog')

# ── Load config ───────────────────────────────────────────────────────────────
def load_cfg():
    with open(CFG_PATH) as f: return json.load(f)

# ── Telegram sender (reuse existing config) ───────────────────────────────────
def send_telegram(msg: str):
    try:
        bot_cfg = json.loads((Path(__file__).parent / 'bot_config.json').read_text())
        token   = bot_cfg.get('token') or bot_cfg.get('bot_token','')
        chat_id = bot_cfg.get('chat_id') or bot_cfg.get('admin_chat_id','')
        if not token or not chat_id: return
        requests.post(f'https://api.telegram.org/bot{token}/sendMessage',
            json={'chat_id': chat_id, 'text': msg, 'parse_mode': 'HTML'},
            timeout=8)
    except Exception as e:
        log.warning(f'Telegram send failed: {e}')

# ── Gather snapshot ───────────────────────────────────────────────────────────
def gather_snapshot():
    snap = {'ts': datetime.now(PKT).strftime('%d %b %H:%M PKT')}

    # Engine health
    try:
        h = requests.get(f'{ENGINE_URL}/health', timeout=5).json()
        snap['engine'] = {'status': h.get('status'), 'pairs': h.get('pairs_monitored'),
                          'mode': h.get('active_mode'), 'trend': h.get('market_trend'),
                          'trend_reason': h.get('btc_trend_reason','')[:120]}
    except Exception:
        # Retry once before marking offline (avoids false alert during engine restart)
        import time as _t; _t.sleep(8)
        try:
            h2 = requests.get(f'{ENGINE_URL}/health', timeout=5).json()
            snap['engine'] = {'status': h2.get('status'), 'pairs': h2.get('pairs_monitored'),
                              'mode': h2.get('active_mode'), 'trend': h2.get('market_trend'),
                              'trend_reason': h2.get('btc_trend_reason','')[:120]}
        except Exception:
            snap['engine'] = {'status': 'OFFLINE'}

    # DB stats
    conn = sqlite3.connect(DB_PATH); conn.row_factory = sqlite3.Row
    rows = conn.execute(f"""
        SELECT status, indicators, timestamp FROM signals
        WHERE source NOT IN ({','.join('?'*len(BT))}) AND status IN ('WIN','LOSS')
        ORDER BY timestamp ASC
    """, BT).fetchall()
    rows = [dict(r) for r in rows]
    w = sum(1 for r in rows if r['status']=='WIN'); l = len(rows)-w
    FIX_EPOCH_MS = 1797074400000  # Dec 12 16:20 PKT — when gate fixes went live
    post_fix = [r for r in rows if int(r.get('timestamp',0)) >= FIX_EPOCH_MS]
    snap['stats'] = {
        'total':          len(rows),
        'wins':           w,
        'losses':         l,
        'wr_pct':         round(w/len(rows)*100, 1) if rows else 0,
        # rolling-10 on post-fix signals only — historical losses don't reflect current system
        'rolling_10_wr':  sum(1 for r in post_fix[-10:] if r['status']=='WIN') * 10 if post_fix else 100,
        'post_fix_total': len(post_fix),
        'post_fix_wins':  sum(1 for r in post_fix if r['status']=='WIN'),
    }

    # Per-strategy
    per = {}
    for r in rows:
        try: ind = json.loads(r['indicators']) if isinstance(r['indicators'],str) else {}
        except: ind = {}
        s = ind.get('setup_type') or ind.get('strategy','?')
        per.setdefault(s, {'w':0,'l':0})
        per[s]['w' if r['status']=='WIN' else 'l'] += 1
    snap['by_strategy'] = {s: {'w':d['w'],'l':d['l'],
        'wr': round(d['w']/(d['w']+d['l'])*100,1)} for s,d in per.items()}

    # Consecutive loss streak — only count since gate fixes (Dec 12 16:20 PKT)
    FIX_EPOCH_MS = 1797074400000   # Dec 12 2026 16:20 PKT
    streak = 0
    for r in reversed(rows):
        if int(r.get('timestamp', 0)) < FIX_EPOCH_MS:
            break   # stop at pre-fix boundary
        if r['status'] == 'LOSS':
            streak += 1
        else:
            break
    snap['loss_streak'] = streak

    # Open positions with live prices
    pend = [dict(r) for r in conn.execute(f"""
        SELECT pair, timeframe, type, entry, stop_loss, take_profit, ml_score, indicators, timestamp
        FROM signals WHERE source NOT IN ({','.join('?'*len(BT))}) AND status='PENDING'
    """, BT)]
    conn.close()
    prices = {}
    try:
        for t in requests.get('https://api.binance.com/api/v3/ticker/price', timeout=8).json():
            prices[t['symbol']] = float(t['price'])
    except Exception: pass

    positions = []
    for r in pend:
        try: ind = json.loads(r['indicators']) if isinstance(r['indicators'],str) else {}
        except: ind = {}
        e=float(r['entry']); sl=float(r['stop_loss']); tp=float(r['take_profit'])
        cur=prices.get(r['pair'],0); sd=abs(e-sl)
        rn = ((cur-e)/sd if r['type']=='LONG' else (e-cur)/sd) if sd and cur else 0
        sl_b = (cur<=sl) if r['type']=='LONG' else (cur>=sl)
        tp_b = (cur>=tp) if r['type']=='LONG' else (cur<=tp)
        age_h = (datetime.now(PKT)-datetime.fromtimestamp(r['timestamp']/1000,PKT)).total_seconds()/3600
        positions.append({
            'pair': r['pair'], 'type': r['type'], 'tf': r['timeframe'],
            'strategy': ind.get('setup_type') or ind.get('strategy','?'),
            'r_now': round(rn,2), 'sl_pct': round(abs(sl-cur)/cur*100,1) if cur else 0,
            'tp_pct': round(abs(tp-cur)/cur*100,1) if cur else 0,
            'sl_breached': sl_b, 'tp_breached': tp_b, 'age_h': round(age_h,1),
        })
    snap['open_positions'] = positions

    # BTC context
    try:
        kl = requests.get('https://api.binance.com/api/v3/klines',
            params={'symbol':'BTCUSDT','interval':'4h','limit':3}, timeout=6).json()
        btc_chg = (float(kl[-1][4])-float(kl[-2][4]))/float(kl[-2][4])*100 if len(kl)>=2 else 0
        snap['btc'] = {'price': float(kl[-1][4]), '4h_chg_pct': round(btc_chg,2)}
    except Exception: pass

    return snap

# ── Hard rules (no LLM — instant alerts) ─────────────────────────────────────
def check_hard_rules(snap) -> list:
    alerts = []
    if snap.get('engine',{}).get('status') == 'OFFLINE':
        alerts.append('🔴 ENGINE OFFLINE — service not responding')
    if snap.get('loss_streak', 0) >= 4:
        alerts.append(f"🔴 LOSS STREAK: {snap['loss_streak']} consecutive post-fix losses — regime may have shifted")
    wr10 = snap.get('stats', {}).get('rolling_10_wr', 100)
    post_total = snap.get('stats', {}).get('post_fix_total', 0)
    # Only alert on WR collapse if we have at least 3 post-fix resolved signals
    # (avoids false alarms when no new signals have resolved yet)
    if post_total >= 3 and wr10 <= 30:
        alerts.append(f"🔴 WIN RATE COLLAPSE: post-fix rolling WR = {wr10}% — review strategy gates")
    for p in snap.get('open_positions',[]):
        if p.get('sl_breached'):
            alerts.append(f"🚨 SL BREACHED: {p['pair']} {p['type']} ({p['strategy']}) at {p['r_now']:.2f}R — guard should close")
        if p.get('age_h',0) > 72:
            alerts.append(f"⚠️ STALE POSITION: {p['pair']} open {p['age_h']:.0f}h — consider manual review")
    btc_chg = snap.get('btc',{}).get('4h_chg_pct',0)
    if btc_chg <= -1.5 and snap.get('engine',{}).get('mode') != 'SHORT':
        alerts.append(f"⚠️ BTC 4h dropped {btc_chg:.2f}% but mode is not SHORT — crash gate may be stale")
    for s, d in snap.get('by_strategy',{}).items():
        tot = d['w']+d['l']
        if tot >= 5 and d['wr'] < 40:
            alerts.append(f"⚠️ LOW WR: {s} = {d['wr']}% over {tot} signals — consider disabling")
    return alerts

# ── Gemini analyst call ───────────────────────────────────────────────────────
def ask_gemini(snap: dict, alerts: list, cfg: dict) -> str:
    key   = cfg['gemini_api_key']
    model = cfg.get('model','gemini-3.8-flash')

    prompt = f"""You are a crypto trading system analyst. Review this snapshot and reply ONLY as valid JSON with these exact keys:
{{"summary":"1 sentence max 100 chars","regime":"HEALTHY|CAUTION|DANGER","alerts":["max 60 chars each"],"recommendations":["max 60 chars each"],"notable":"max 80 chars or empty"}}

Max 3 alerts. Max 3 recommendations. No markdown. Pure JSON only.

WR={snap['stats']['wr_pct']}% | POST-FIX SIGNALS={snap['stats']['post_fix_total']} | STREAK={snap['loss_streak']} | OPEN={len(snap.get('open_positions',[]))} | MODE={snap.get('engine',{}).get('mode')} | BTC={snap.get('btc',{}).get('4h_chg_pct',0):+.1f}%
HARD_ALERTS={json.dumps(alerts)}
BY_STRATEGY={json.dumps(snap.get('by_strategy',{}))}"""

    for model in GEMINI_MODELS:
        try:
            r = requests.post(
                f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent',
                headers={'x-goog-api-key': key, 'Content-Type': 'application/json'},
                json={'contents':[{'parts':[{'text': prompt}]}],
                      'generationConfig':{'maxOutputTokens':2000,'temperature':0.1,
                                          'responseMimeType':'application/json'}},
                timeout=40)
            d = r.json()
            if 'candidates' in d:
                log.info(f'ML: Gemini response via {model}')
                return d['candidates'][0]['content']['parts'][0]['text']
            elif d.get('error',{}).get('code') == 429:
                log.warning(f'Gemini {model}: quota exhausted, trying next')
                continue
            else:
                log.warning(f'Gemini {model}: {d.get("error",{}).get("message","")[:80]}')
                continue
        except Exception as e:
            log.warning(f'Gemini {model}: {e}')
            continue

    return json.dumps({'summary':'All Gemini models at quota — skipping AI analysis.',
                       'regime':'CAUTION','alerts':[],'recommendations':[],'notable':''})

# ── Format Telegram message ───────────────────────────────────────────────────
def format_message(snap: dict, alerts: list, gemini_raw: str) -> str:
    s    = snap.get('stats', {})
    eng  = snap.get('engine', {})
    now  = snap.get('ts','')
    wr   = s.get('wr_pct',0)
    r10  = s.get('rolling_10_wr',0)
    mode = eng.get('mode','?')

    try:
        g = json.loads(gemini_raw)
    except Exception:
        g = {'summary': gemini_raw[:200], 'regime':'?', 'alerts':[], 'recommendations':[], 'notable':''}

    regime_icon = {'HEALTHY':'🟢','CAUTION':'🟡','DANGER':'🔴'}.get(g.get('regime','?'),'⚪')
    lines = [
        f"<b>🤖 AI Watchdog — {now}</b>",
        f"{regime_icon} <b>{g.get('regime','?')}</b>  |  WR {wr}%  |  Last-10: {r10}%  |  Mode: {mode}",
        f"",
        f"<b>Summary:</b> {g.get('summary','')}",
    ]
    if alerts:
        lines += ['', '<b>🚨 Hard-rule alerts:</b>'] + [f'  {a}' for a in alerts]
    ai_alerts = g.get('alerts', [])
    if ai_alerts:
        lines += ['', '<b>🔍 AI observations:</b>'] + [f'  • {a}' for a in ai_alerts[:4]]
    recs = g.get('recommendations', [])
    if recs:
        lines += ['', '<b>💡 Recommendations:</b>'] + [f'  {i+1}. {r}' for i,r in enumerate(recs[:3])]
    if g.get('notable'):
        lines += ['', f"<b>📌 Notable:</b> {g['notable']}"]
    # positions one-liner
    poss = snap.get('open_positions',[])
    if poss:
        lines.append('')
        lines.append(f'<b>📊 Open ({len(poss)}):</b>')
        for p in poss:
            icon = '🎯' if p['tp_breached'] else ('🚨' if p['sl_breached'] else ('🟢' if p['r_now']>0.3 else '🔴' if p['r_now']<-0.3 else '🟡'))
            lines.append(f"  {icon} {p['pair']} {p['type']} {p['r_now']:+.2f}R  SL {p['sl_pct']:.1f}%  TP {p['tp_pct']:.1f}%")
    return '\n'.join(lines)

# ── Main loop ─────────────────────────────────────────────────────────────────
def run():
    log.info('AI Watchdog started')
    cfg = load_cfg()
    CHECK_INTERVAL = 2 * 60 * 60   # every 2h — stays within free-tier quota (12 calls/day)

    while True:
        try:
            log.info('Gathering snapshot...')
            snap   = gather_snapshot()
            alerts = check_hard_rules(snap)

            # Always alert on hard rules immediately
            if alerts:
                log.warning(f'Hard-rule alerts: {alerts}')

            # Gemini pass
            log.info('Asking Gemini...')
            gemini_raw = ask_gemini(snap, alerts, cfg)
            try:
                g = json.loads(gemini_raw)
                log.info(f'Gemini regime: {g.get("regime")} — {g.get("summary","")}')
            except Exception:
                log.info(f'Gemini raw: {gemini_raw[:120]}')

            # Send Telegram
            msg = format_message(snap, alerts, gemini_raw)
            send_telegram(msg)
            log.info('Report sent to Telegram')

            # Write status file for /ai-status endpoint (performance board)
            try:
                g_data = json.loads(gemini_raw) if isinstance(gemini_raw, str) else gemini_raw
                # If Gemini wrapped its JSON as a string inside JSON, unwrap it
                if isinstance(g_data.get('summary'), str) and g_data['summary'].startswith('{'):
                    try: g_data = json.loads(g_data['summary'])
                    except Exception: pass
            except Exception:
                g_data = {'summary': str(gemini_raw)[:200], 'regime': 'CAUTION',
                          'alerts': [], 'recommendations': [], 'notable': ''}
            status = {
                'ts':              snap.get('ts'),
                'regime':          g_data.get('regime'),
                'summary':         g_data.get('summary'),
                'alerts':          g_data.get('alerts', []),
                'recommendations': g_data.get('recommendations', []),
                'notable':         g_data.get('notable', ''),
                'hard_alerts':     alerts,
                'open_count':      len(snap.get('open_positions', [])),
                'wr_pct':          snap.get('stats', {}).get('wr_pct'),
                'rolling_10_wr':   snap.get('stats', {}).get('rolling_10_wr'),
                'loss_streak':     snap.get('loss_streak', 0),
            }
            (Path(__file__).parent / 'ai_status.json').write_text(json.dumps(status, indent=2))
            log.info('ai_status.json updated')

        except Exception as e:
            log.error(f'Watchdog cycle failed: {e}', exc_info=True)
            send_telegram(f'🔴 <b>AI Watchdog error</b>\n{e}')

        time.sleep(CHECK_INTERVAL)

if __name__ == '__main__':
    run()
