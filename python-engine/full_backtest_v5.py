"""
full_backtest_v5.py — CryptoSignal Pro full ML-v5 backtest
All active strategies x all qualified pairs x 15m/1h/4h/6h timeframes.
Candle-close SL, wick TP, 60-bar cap, trail-aware WIN labels.
Checkpoints to full_backtest_progress.csv every pair.
"""
import sys, json, os, time, csv, warnings, numpy as np, urllib.request
warnings.filterwarnings('ignore')
sys.path.insert(0, os.path.dirname(__file__))
import logging; logging.disable(logging.CRITICAL)

# ── strategy imports ────────────────────────────────────────────────────
import ml_scorer
ml_scorer.load_saved_model()
pipe = ml_scorer._model

import strategy_ema_pullback_bear as seb
import strategy_ema_pullback       as sep
import strategy_peak_reversal      as spr
import strategy_fvg                as sfvg
import strategy_gold               as sg
sg._in_gold_session = lambda: True

ACTIVE_TFS   = ['15m','1h','4h','6h']
CACHE_FILE   = os.path.join(os.path.dirname(__file__), 'candles_cache.json')
PROGRESS_CSV = os.path.join(os.path.dirname(__file__), 'full_backtest_progress.csv')
REPORT_PATH  = '/media/adveeha/ad2/extention/.agents/tasks/full-v5-backtest/report.md'
TF_SECS      = {'15m':900,'1h':3600,'4h':14400,'6h':21600}
STEP_TRAIL   = [(0.8,0),(1.5,.5),(2,1),(2.5,1.5),(3,2),(3.5,2.5),(4,3),(5,4),(6,5),(7,6),(8,7),(10,8.5),(12,10.5),(15,13),(20,18)]

print("Loading candles_cache.json …", flush=True)
try:
    cache = json.load(open(CACHE_FILE))
except Exception:
    cache = {}

def fetch_candles(sym, iv, limit=500, end_time=None):
    url = f'https://fapi.binance.com/fapi/v1/klines?symbol={sym}&interval={iv}&limit={limit}'
    if end_time:
        url += f'&endTime={end_time}'
    try:
        raw = json.loads(urllib.request.urlopen(url, timeout=10).read())
        return [[int(c[0])//1000, float(c[1]), float(c[2]), float(c[3]), float(c[4]), float(c[5])] for c in raw]
    except Exception:
        return []

def to_dicts(arr):
    return [{'time':int(c[0]),'open':c[1],'high':c[2],'low':c[3],'close':c[4],'volume':c[5]} for c in arr]

def get_window(pair, tf, limit=500):
    key = f'{pair}_{tf}'
    if key in cache and len(cache[key]) >= 100:
        return to_dicts(cache[key])
    rows = fetch_candles(pair, tf, limit)
    if rows:
        cache[key] = rows
    return to_dicts(rows)

def save_cache():
    tmp = CACHE_FILE + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(cache, f)
    os.replace(tmp, CACHE_FILE)

def v5_score(sig, candles):
    try:
        s = dict(sig); s['candles'] = candles[-60:]
        s['entry']     = float(sig.get('entry') or 1.0)
        s['stopLoss']  = float(sig.get('stopLoss') or sig.get('stop_loss') or 0.98)
        s['stop_loss'] = s['stopLoss']
        s['riskReward']= float(sig.get('riskReward') or sig.get('risk_reward') or 1.5)
        s['tier']      = sig.get('tier') or (sig.get('indicators') or {}).get('tier') or 'SILVER'
        s['reasons']   = sig.get('reasons') or []
        s['timeframe'] = sig.get('timeframe','4h')
        s['type']      = sig.get('type','SHORT')
        s['timestamp'] = sig.get('timestamp', int(time.time()*1000))
        s['indicators']= sig.get('indicators') or {}
        f = ml_scorer.extract_features(s)
        if f is None: return None
        c = ml_scorer._extract_candle_features(s['candles'])
        x = np.nan_to_num(np.concatenate([f,c]), nan=0.0)
        return float(pipe.predict_proba(x.reshape(1,-1))[0][1])
    except Exception:
        return None

def simulate(sig, cds, si):
    e=float(sig.get('entry',0)); sl=float(sig.get('stopLoss',sig.get('stop_loss',0)))
    tp=float(sig.get('takeProfit',sig.get('take_profit',0)))
    isL=sig.get('type')=='LONG'; sd=abs(e-sl)
    if not e or not sl or not tp or sd<=0: return None,0,0,0
    mfe=mae=0.0; locked_sl=sl; trail_on=False
    for c in cds[si+1:si+61]:
        cl=c['close']; h=c['high']; l=c['low']
        cur_r=((cl-e)/sd if isL else (e-cl)/sd)
        mfe=max(mfe, (h-e)/sd if isL else (e-l)/sd)
        mae=min(mae, (l-e)/sd if isL else (e-h)/sd)
        # trail lock
        for activate, lock in STEP_TRAIL:
            if cur_r >= activate:
                new_sl = (e + lock*sd) if isL else (e - lock*sd)
                if isL: locked_sl = max(locked_sl, new_sl)
                else:   locked_sl = min(locked_sl, new_sl) if locked_sl==sl else min(locked_sl, new_sl)
                trail_on = True
        sl_hit=(cl<=locked_sl) if isL else (cl>=locked_sl)
        tp_hit=(h>=tp) if isL else (l<=tp)
        if tp_hit:
            r=round(abs(tp-e)/sd,2)
            return 'WIN',r,mfe,mae
        if sl_hit:
            r=round((cl-e)/sd if isL else (e-cl)/sd,2)
            return 'LOSS',r,mfe,mae
    last=cds[min(si+60,len(cds)-1)]['close']
    r=round(((last-e)/sd if isL else (e-last)/sd),2)
    return 'OPEN',r,mfe,mae

def guard_ok(sig, candles):
    e=float(sig.get('entry',0)); sl=float(sig.get('stopLoss',sig.get('stop_loss',0)))
    if not e or not sl: return False
    isL=sig.get('type')=='LONG'; sd=abs(e-sl)
    if sd<=0: return False
    if candles:
        cl=float(candles[-1].get('close',e))
        if (cl<=sl if isL else cl>=sl): return False
        cur_r=((cl-e)/sd if isL else (e-cl)/sd)
        if cur_r < -0.5: return False
    return True

def session_ok(candle_time_s):
    import datetime
    h = datetime.datetime.fromtimestamp(candle_time_s, datetime.UTC).hour
    return 4 <= h < 15

def fvg_ml_ok(score):
    return score is not None and 0.55 <= score <= 0.80

# ── pair universe ───────────────────────────────────────────────────────
print("Fetching pair universe …", flush=True)
try:
    tickers = json.loads(urllib.request.urlopen('https://fapi.binance.com/fapi/v1/ticker/24hr', timeout=15).read())
    PAIRS = sorted(set(
        [t['symbol'] for t in tickers
         if t['symbol'].endswith('USDT') and float(t['quoteVolume']) >= 10_000_000]
        + ['XAUUSDT']
    ))
except Exception:
    PAIRS = ['BTCUSDT','ETHUSDT','SOLUSDT','XRPUSDT','BNBUSDT','XAUUSDT']
print(f"Pairs: {len(PAIRS)}", flush=True)

# ── strategy definitions ─────────────────────────────────────────────────
def clear_wc():
    if hasattr(sfvg,'_last_fire'): sfvg._last_fire={}
    if hasattr(sep,'_last_fire'):  sep._last_fire={}
    sg._last_bar.clear()

def strats_for(pair, tf):
    s=[]
    if tf in ('4h','6h'):
        s.append(('EMA_BEAR_EMA50',
            lambda c,p: [x for x in (seb.compute_ema_pullback_bear_signals(c,p,tf,True) or [])
                         if isinstance(x,dict) and 'EMA50' in (x.get('indicators',{}) or {}).get('setup_type','')]))
        s.append(('EMA_BEAR_EMA21',
            lambda c,p: [x for x in (seb.compute_ema_pullback_bear_signals(c,p,tf,True) or [])
                         if isinstance(x,dict) and 'EMA21' in (x.get('indicators',{}) or {}).get('setup_type','')]))
        s.append(('EMA_BULL_PB',
            lambda c,p: sep.compute_ema_pullback_signals(c,p,tf,True) or []))
        s.append(('PEAK_REVERSAL',
            lambda c,p: spr.compute_peak_reversal_signals(c,p,'4h') or []))
    if tf == '1h':
        s.append(('FVG_FILL_SHORT',
            lambda c,p: [x for x in (sfvg.compute_fvg_signals(c,p,'1h') or [])
                         if isinstance(x,dict) and x.get('type')=='SHORT']))
    if tf == '15m':
        s.append(('VOLUME_SPIKE_REPLICA', None))  # inline below
    if pair == 'XAUUSDT' and tf == '4h':
        s.append(('GOLD_EMA',
            lambda c,p: sg.compute_gold_signals(c) or []))
    return s

import talib
def vol_spike_signals(cds, pair):
    if len(cds) < 30: return []
    sigs=[]
    closes=np.array([c['close'] for c in cds], dtype=np.float64)
    opens =np.array([c['open']  for c in cds], dtype=np.float64)
    highs =np.array([c['high']  for c in cds], dtype=np.float64)
    lows  =np.array([c['low']   for c in cds], dtype=np.float64)
    vols  =np.array([c['volume']for c in cds], dtype=np.float64)
    rsi   =talib.RSI(closes,14)
    for i in [len(cds)-1]:
        if np.isnan(rsi[i]): continue
        c=closes[i]; o=opens[i]; vol=vols[i]
        body=100*abs(c-o)/max(o,1e-10)
        vol_avg=float(np.mean(vols[max(0,i-20):i])) if i>=20 else vol
        if vol_avg<=0: continue
        vm=vol/vol_avg
        if not (2.5<=body<=10 and vm>=7 and c>o and 45<=rsi[i]<=75): continue
        sl=c*(1-0.015); tp=c*(1+0.02); rr=round(0.02/0.015,2)
        conf=70+(5 if vm>=15 else 0)
        atr_arr=talib.ATR(highs,lows,closes,14)
        cur_atr=float(atr_arr[i]) if not np.isnan(atr_arr[i]) else 0
        sigs.append({'entry':c,'stopLoss':sl,'stop_loss':sl,'takeProfit':tp,'take_profit':tp,
                     'riskReward':rr,'risk_reward':rr,'type':'LONG','confidence':conf,'tier':'SILVER',
                     'candleTime':cds[i]['time'],'candle_time':cds[i]['time'],
                     'timeframe':'15m','pair':pair,'reasons':[],
                     'indicators':{'rsi':float(rsi[i]),'vol_ratio':round(vm,1),
                                   'body_pct':round(body,1),'strategy':'VOLUME_SPIKE_REPLICA',
                                   'setup_type':'VOLUME_SPIKE_REPLICA','btc_aligned':True}})
    return sigs

# ── result accumulator ───────────────────────────────────────────────────
from collections import defaultdict
RES = defaultdict(lambda: {'raw_w':0,'raw_l':0,'raw_o':0,'raw_r':0.0,
                             'dep_w':0,'dep_l':0,'dep_o':0,'dep_r':0.0,
                             'v5b_w':0,'v5b_l':0,'v5b_r':0.0,
                             'mfe_sum':0.0,'mae_sum':0.0,'n_mfe':0})

done_pairs = set()
if os.path.exists(PROGRESS_CSV):
    with open(PROGRESS_CSV) as f:
        for row in csv.DictReader(f):
            done_pairs.add(row.get('pair',''))
            key=row.get('key','')
            if key and key in RES:
                for col in ['raw_w','raw_l','raw_o','dep_w','dep_l','dep_o','v5b_w','v5b_l']:
                    RES[key][col]+=int(row.get(col,0))
                for col in ['raw_r','dep_r','v5b_r','mfe_sum','mae_sum']:
                    RES[key][col]+=float(row.get(col,0))
                RES[key]['n_mfe']+=int(row.get('n_mfe',0))

print(f"Already done: {len(done_pairs)} pairs. Starting …", flush=True)

COOLDOWN_BARS = {'15m':8,'1h':6,'4h':6,'6h':6}

for pidx, pair in enumerate(PAIRS):
    if pair in done_pairs:
        continue
    pair_rows = []
    for tf in ACTIVE_TFS:
        cds = get_window(pair, tf, limit=500)
        if len(cds) < 120:
            continue
        clear_wc()
        strats = strats_for(pair, tf)
        cool = {}
        stride = 3 if tf=='15m' else 2 if tf=='1h' else 1
        for i in range(100, len(cds)-61, stride):
            win = cds[:i+1]
            ct  = win[-1]['time']
            for sname, sfn in strats:
                ck = f'{pair}_{tf}_{sname}'
                cb = COOLDOWN_BARS.get(tf, 6)
                if ct - cool.get(ck,0) < cb * TF_SECS[tf]:
                    continue
                clear_wc()
                try:
                    if sname == 'VOLUME_SPIKE_REPLICA':
                        sigs = vol_spike_signals(win, pair)
                    else:
                        sigs = sfn(win, pair)
                    if not sigs: continue
                except Exception:
                    continue
                for sig in sigs:
                    if not isinstance(sig, dict) or not sig.get('entry'):
                        continue
                    out, r, mfe, mae = simulate(sig, cds, i)
                    if out is None: continue
                    score = v5_score(sig, win)
                    key = f'{sname}|{tf}'
                    d = RES[key]
                    is_resolved = out in ('WIN','LOSS')
                    if out=='WIN':  d['raw_w']+=1; d['raw_r']+=r
                    elif out=='LOSS': d['raw_l']+=1; d['raw_r']-=1
                    else: d['raw_o']+=1
                    if is_resolved: d['mfe_sum']+=mfe; d['mae_sum']+=mae; d['n_mfe']+=1
                    # deployed-mode
                    dep = True
                    if not session_ok(ct): dep=False
                    if dep and not guard_ok(sig, win): dep=False
                    if dep and sname=='FVG_FILL_SHORT' and not fvg_ml_ok(score): dep=False
                    if dep:
                        if out=='WIN':  d['dep_w']+=1; d['dep_r']+=r
                        elif out=='LOSS': d['dep_l']+=1; d['dep_r']-=1
                        else: d['dep_o']+=1
                    # v5 band
                    if score is not None and 0.65<=score<=0.70:
                        if out=='WIN':  d['v5b_w']+=1; d['v5b_r']+=r
                        elif out=='LOSS': d['v5b_l']+=1; d['v5b_r']-=1
                    if out!='OPEN': cool[ck]=ct
                    pair_rows.append({'pair':pair,'tf':tf,'key':key,
                        'raw_w':1 if out=='WIN' else 0,
                        'raw_l':1 if out=='LOSS' else 0,
                        'raw_o':1 if out=='OPEN' else 0,
                        'raw_r':r if out=='WIN' else (-1 if out=='LOSS' else 0),
                        'dep_w':1 if dep and out=='WIN' else 0,
                        'dep_l':1 if dep and out=='LOSS' else 0,
                        'dep_o':1 if dep and out=='OPEN' else 0,
                        'dep_r':r if dep and out=='WIN' else (-1 if dep and out=='LOSS' else 0),
                        'v5b_w':1 if score and 0.65<=score<=0.70 and out=='WIN' else 0,
                        'v5b_l':1 if score and 0.65<=score<=0.70 and out=='LOSS' else 0,
                        'v5b_r':r if score and 0.65<=score<=0.70 and out=='WIN' else (-1 if score and 0.65<=score<=0.70 and out=='LOSS' else 0),
                        'mfe_sum':mfe if is_resolved else 0,
                        'mae_sum':mae if is_resolved else 0,
                        'n_mfe':1 if is_resolved else 0})

    # checkpoint
    write_header = not os.path.exists(PROGRESS_CSV)
    with open(PROGRESS_CSV, 'a', newline='') as f:
        w = csv.DictWriter(f, fieldnames=['pair','tf','key','raw_w','raw_l','raw_o','raw_r',
                                           'dep_w','dep_l','dep_o','dep_r',
                                           'v5b_w','v5b_l','v5b_r','mfe_sum','mae_sum','n_mfe'])
        if write_header: w.writeheader()
        w.writerows(pair_rows)
    done_pairs.add(pair)
    if (pidx+1) % 10 == 0 or pair == PAIRS[-1]:
        save_cache()
        print(f"  {pidx+1}/{len(PAIRS)} pairs done  cache_keys={len(cache)}", flush=True)
    time.sleep(0.25)

save_cache()
print("Candle fetch complete. Building report …", flush=True)

# ── report ────────────────────────────────────────────────────────────────
def wr(w,l): return f'{w/(w+l)*100:.0f}%' if w+l else '—'
def er(r,n): return f'+{r/n:.3f}R' if n>0 and r>=0 else (f'{r/n:.3f}R' if n>0 else '—')

lines=[]
lines.append('# CryptoSignal Pro — Full ML-v5 Backtest Report')
lines.append(f'Generated from full_backtest_v5.py | Pairs: {len(done_pairs)} | TFs: {ACTIVE_TFS}')
lines.append('')
lines.append('## Strategy × Timeframe Results')
lines.append('')
lines.append('| Strategy×TF | Cands | RawW | RawL | RawWR | RawR | DepW | DepL | DepWR | DepR | E(R)/sig | v5BandW | v5BandL | v5WR | AvgMFE | AvgMAE |')
lines.append('|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|')
total={'rw':0,'rl':0,'dw':0,'dl':0,'rR':0.0,'dR':0.0,'vw':0,'vl':0}
for key in sorted(RES.keys()):
    d=RES[key]
    n=d['raw_w']+d['raw_l']
    dn=d['dep_w']+d['dep_l']
    vn=d['v5b_w']+d['v5b_l']
    mfe=f"{d['mfe_sum']/d['n_mfe']:+.2f}R" if d['n_mfe'] else '—'
    mae=f"{d['mae_sum']/d['n_mfe']:+.2f}R" if d['n_mfe'] else '—'
    dep_er=f"{d['dep_r']/dn:+.3f}R" if dn else '—'
    lines.append(f"| {key} | {n+d['raw_o']} | {d['raw_w']} | {d['raw_l']} | {wr(d['raw_w'],d['raw_l'])} | {d['raw_r']:+.1f}R | {d['dep_w']} | {d['dep_l']} | {wr(d['dep_w'],d['dep_l'])} | {d['dep_r']:+.1f}R | {dep_er} | {d['v5b_w']} | {d['v5b_l']} | {wr(d['v5b_w'],d['v5b_l'])} | {mfe} | {mae} |")
    total['rw']+=d['raw_w']; total['rl']+=d['raw_l']
    total['dw']+=d['dep_w']; total['dl']+=d['dep_l']
    total['rR']+=d['raw_r']; total['dR']+=d['dep_r']
    total['vw']+=d['v5b_w']; total['vl']+=d['v5b_l']

lines.append('')
lines.append('## Grand Totals')
rn=total['rw']+total['rl']; dn=total['dw']+total['dl']
lines.append(f"- Raw: {total['rw']}W/{total['rl']}L = **{wr(total['rw'],total['rl'])} WR** | Total R = {total['rR']:+.1f}R")
lines.append(f"- Deployed: {total['dw']}W/{total['dl']}L = **{wr(total['dw'],total['dl'])} WR** | Total R = {total['dR']:+.1f}R | E(R)/signal = {er(total['dR'],dn)}")
lines.append(f"- v5 band [0.65-0.70]: {total['vw']}W/{total['vl']}L = **{wr(total['vw'],total['vl'])} WR**")

lines.append('')
lines.append('## Promotion / Demotion Candidates')
lines.append('**PROMOTION** (deployed WR>=55%, N>=15, E(R)>=+0.2R, TotalR>0):')
for key,d in sorted(RES.items()):
    n=d['dep_w']+d['dep_l']
    if n<15: continue
    _wr=d['dep_w']/n*100; _er=d['dep_r']/n
    if _wr>=55 and _er>=0.2 and d['dep_r']>0:
        lines.append(f"  - {key}: {d['dep_w']}W/{d['dep_l']}L WR={_wr:.0f}% E(R)={_er:+.3f}R TotalR={d['dep_r']:+.1f}R")
lines.append('')
lines.append('**DEMOTION** (deployed WR<55% OR E(R)<+0.2R with N>=15):')
for key,d in sorted(RES.items()):
    n=d['dep_w']+d['dep_l']
    if n<15: continue
    _wr=d['dep_w']/n*100; _er=d['dep_r']/n
    if _wr<55 or _er<0.2:
        lines.append(f"  - {key}: {d['dep_w']}W/{d['dep_l']}L WR={_wr:.0f}% E(R)={_er:+.3f}R")

os.makedirs(os.path.dirname(REPORT_PATH), exist_ok=True)
with open(REPORT_PATH,'w') as f:
    f.write('\n'.join(lines))
print(f"Report written to {REPORT_PATH}", flush=True)
print("DONE", flush=True)
