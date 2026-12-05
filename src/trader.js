// ── Constants ──────────────────────────────────────────────────────────────────
const ENGINE = 'http://localhost:8732';
let selectedSignal = null;
let accountData    = null;
let guardData      = null;
let allSignals     = [];

// ── Helpers ───────────────────────────────────────────────────────────────────
function fmt(n) {
  if (!n || isNaN(n)) return '—';
  if (n >= 1000) return n.toLocaleString('en-US', { maximumFractionDigits: 2 });
  if (n >= 1)    return n.toFixed(4);
  if (n >= 0.01) return n.toFixed(5);
  return n.toFixed(6);
}
function fmtAge(ts) {
  const d = Date.now() - ts;
  if (d < 3600000)  return Math.floor(d/60000)  + 'm ago';
  if (d < 86400000) return Math.floor(d/3600000) + 'h ago';
  return Math.floor(d/86400000) + 'd ago';
}
function toast(msg, type='info', dur=3500) {
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.className = type;
  t.style.display = 'block';
  setTimeout(() => t.style.display='none', dur);
}
async function fetchJSON(url, opts={}) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 8000);
  try {
    const r = await fetch(url, { ...opts, signal: ctrl.signal });
    clearTimeout(timer);
    return await r.json();
  } catch(e) {
    clearTimeout(timer);
    throw e;
  }
}

// ── Config helpers ────────────────────────────────────────────────────────────
function getConfig() {
  return {
    apiKey:          document.getElementById('apiKey').value.trim(),
    apiSecret:       document.getElementById('apiSecret').value.trim(),
    testnet:         false,
    leverage:        parseInt(document.getElementById('leverage').value),
    marginType:      document.getElementById('marginType').value,
    sizeMode:        document.getElementById('sizeMode').value,
    capitalPerTrade: document.getElementById('sizeMode').value === 'capital'
                       ? parseFloat(document.getElementById('sizeAmount').value) : 10,
    riskPerTrade:    document.getElementById('sizeMode').value === 'risk'
                       ? parseFloat(document.getElementById('sizeAmount').value) : 1,
  };
}
function isPaper() { return document.getElementById('paperMode').checked; }

function onPaperToggle() {
  const paper = isPaper();
  document.getElementById('paperBanner').style.display = paper ? 'flex' : 'none';
  toast(paper ? '📝 Paper mode ON — no real orders' : '⚠️ Paper mode OFF — REAL trading', paper ? 'info' : 'error', 4000);
}

function onSizeModeChange() {
  const mode = document.getElementById('sizeMode').value;
  document.getElementById('sizeAmountLabel').textContent =
    mode === 'capital' ? 'Capital / Trade ($)' : 'Max Risk / Trade ($)';
}

function toggleSecret() {
  const inp = document.getElementById('apiSecret');
  const eye = document.getElementById('secretEye');
  if (inp.type === 'password') { inp.type='text';     eye.textContent='🙈'; }
  else                         { inp.type='password'; eye.textContent='👁️'; }
}

// ── Test connection ───────────────────────────────────────────────────────────
async function testConnection() {
  const cfg = getConfig();
  const el  = document.getElementById('connResult');
  el.innerHTML = '⟳ Testing…';
  try {
    const d = await fetchJSON(`${ENGINE}/test-connection`, {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ apiKey: cfg.apiKey, apiSecret: cfg.apiSecret, testnet: false }),
    });
    if (d.ok) {
      el.innerHTML = `<span style="color:#3fb950">✅ Connected — $${(d.balance||0).toFixed(2)} USDT</span>`;
      toast('✅ Binance connected!', 'success');
    } else {
      el.innerHTML = `<span style="color:#f85149">❌ ${d.error||'Auth failed'}</span>`;
    }
  } catch(e) {
    el.innerHTML = `<span style="color:#f85149">❌ Engine offline</span>`;
  }
}

// ── Load everything ───────────────────────────────────────────────────────────
async function loadAll() {
  await Promise.allSettled([loadAccount(), loadSignals(), loadGuardStatus()]);
  document.getElementById('lastUpdate').textContent = 'Updated ' + new Date().toLocaleTimeString();
}

async function loadAccount() {
  try {
    const d = await fetchJSON(`${ENGINE}/live-account`);
    accountData = d;

    const ep = document.getElementById('enginePill');
    const ed = document.getElementById('engineDot');
    const et = document.getElementById('engineText');
    ep.className = 'status-pill online';
    ed.className = 'dot green';
    et.textContent = 'Engine Online';

    const cp = document.getElementById('connPill');
    const cd = document.getElementById('connDot');
    const ct = document.getElementById('connText');
    if (d.connected) {
      cp.className = 'status-pill online'; cd.className='dot green';
      ct.textContent = 'Binance Connected';
    } else {
      cp.className = 'status-pill offline'; cd.className='dot red';
      ct.textContent = 'Binance Offline';
    }

    const gp = document.getElementById('guardPill');
    const gd = document.getElementById('guardDot');
    const gt = document.getElementById('guardText');
    if (d.guard_running) {
      gp.className='status-pill online'; gd.className='dot green';
      gt.textContent='Guard Active';
    } else {
      gp.className='status-pill warning'; gd.className='dot yellow';
      gt.textContent='Guard Off';
    }

    const bal = d.balance || 0;
    document.getElementById('balanceVal').textContent = d.connected ? `$${bal.toFixed(2)}` : '$—';
    document.getElementById('balanceSub').textContent = d.connected
      ? `Available USDT Futures${d.bootstrapping ? ' · Engine warming up…' : ''}`
      : (d.conn_error || 'API not configured');
    document.getElementById('ipVal').textContent = d.current_ip || '—';

    const s = d.stats || {};
    document.getElementById('statWins').textContent   = s.wins   ?? '—';
    document.getElementById('statLosses').textContent = s.losses ?? '—';
    const wr = (s.wins + s.losses > 0)
      ? Math.round(s.wins/(s.wins+s.losses)*100)+'%' : '—';
    const wrEl = document.getElementById('statWR');
    wrEl.textContent = wr;
    wrEl.style.color = s.win_rate >= 60 ? '#3fb950' : s.win_rate >= 50 ? '#d29922' : '#f85149';
    const pnlEl = document.getElementById('statPnl');
    pnlEl.textContent = s.total_pnl !== undefined
      ? (s.total_pnl >= 0 ? '+' : '') + '$' + Math.abs(s.total_pnl).toFixed(2) : '—';
    pnlEl.style.color = (s.total_pnl || 0) >= 0 ? '#3fb950' : '#f85149';

    renderPositions(d.open_positions || []);
    renderHistory(d.trade_history || []);

  } catch(e) {
    document.getElementById('enginePill').className = 'status-pill offline';
    document.getElementById('engineDot').className  = 'dot red';
    document.getElementById('engineText').textContent = 'Engine Offline';
  }
}

async function loadSignals() {
  try {
    const d = await fetchJSON(`${ENGINE}/signals?limit=30`);
    allSignals = (d.signals || []).filter(s => s.status === 'PENDING');
    renderSignals(allSignals);
  } catch(e) {
    document.getElementById('signalList').innerHTML =
      '<div class="empty"><div class="empty-icon">⚠️</div><div class="empty-text">Engine offline</div></div>';
  }
}

async function loadGuardStatus() {
  try {
    const d = await fetchJSON(`${ENGINE}/guard-status`);
    guardData = d;
    if (accountData) renderPositions(accountData.open_positions || []);
  } catch(e) { /* guard not available */ }
}

// ── Render signals ────────────────────────────────────────────────────────────
function renderSignals(sigs) {
  const el = document.getElementById('signalList');
  document.getElementById('sigCount').textContent = sigs.length;
  if (!sigs.length) {
    el.innerHTML = '<div class="empty"><div class="empty-icon">📡</div><div class="empty-text">No pending signals</div></div>';
    return;
  }
  el.innerHTML = sigs.map(s => {
    const isL  = s.type === 'LONG';
    const age  = fmtAge(s.timestamp);
    const tier = s.tier || 'NORMAL';
    const conf = s.confidence || 0;
    const confColor = conf >= 85 ? '#3fb950' : conf >= 75 ? '#d29922' : '#8b949e';
    const rsi  = s.indicators && s.indicators.rsi;
    const sel  = selectedSignal && selectedSignal.id === s.id;
    return `<div class="signal-item ${sel?'selected':''}" onclick="selectSignal('${s.id}')">
      <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:5px">
        <div style="display:flex;align-items:center;gap:6px">
          <span class="sig-pair">${s.pair.replace('USDT','')}<span style="font-size:10px;color:#484f58">/USDT</span></span>
          <span class="sig-badge ${isL?'long':'short'}">${isL?'▲ LONG':'▼ SHORT'}</span>
          <span class="tier-badge tier-${tier}">${tier==='GOLDEN'?'🏆':tier==='SILVER'?'🥈':'⚡'} ${tier}</span>
        </div>
        <span style="font-size:10px;font-weight:700;color:${confColor}">${conf}%</span>
      </div>
      <div class="conf-bar"><div class="conf-fill" style="width:${conf}%;background:${confColor}"></div></div>
      <div class="sig-meta" style="margin-top:5px">
        <span>${s.timeframe.toUpperCase()}</span><span>·</span>
        <span>${rsi ? 'RSI '+rsi : ''}</span><span>·</span><span>${age}</span>
      </div>
      <div class="sig-prices">
        <div class="sig-price-box"><div class="sig-price-label">Entry</div><div class="sig-price-val" style="color:#e6edf3">$${fmt(s.entry)}</div></div>
        <div class="sig-price-box"><div class="sig-price-label">SL</div><div class="sig-price-val" style="color:#f85149">$${fmt(s.stopLoss)}</div></div>
        <div class="sig-price-box"><div class="sig-price-label">TP</div><div class="sig-price-val" style="color:#3fb950">$${fmt(s.takeProfit)}</div></div>
      </div>
    </div>`;
  }).join('');
}

// ── Select signal ─────────────────────────────────────────────────────────────
function selectSignal(id) {
  selectedSignal = allSignals.find(s => s.id === id);
  renderSignals(allSignals);
  renderTradePanel();
  document.getElementById('tradeCard').style.display = 'block';
  document.getElementById('tradeCard').scrollIntoView({ behavior:'smooth', block:'nearest' });
}

function clearSelection() {
  selectedSignal = null;
  document.getElementById('tradeCard').style.display = 'none';
  renderSignals(allSignals);
}

// ── Render trade panel ────────────────────────────────────────────────────────
function renderTradePanel() {
  const s     = selectedSignal;
  const isL   = s.type === 'LONG';
  const cfg   = getConfig();
  const lev   = cfg.leverage;
  const cap   = cfg.capitalPerTrade;
  const paper = isPaper();
  const sl_dist = Math.abs(s.entry - s.stopLoss);
  const rr    = s.riskReward || (sl_dist > 0 ? (Math.abs(s.takeProfit - s.entry) / sl_dist).toFixed(2) : '?');
  const trailR= s.trailActivateR || 1.2;
  const trailD= s.trailDistanceR || 0.4;

  document.getElementById('tradePanelBody').innerHTML =
    (paper
      ? '<div class="paper-banner">📝 Paper Mode — no real order will be placed</div>'
      : '<div style="background:rgba(248,81,73,.07);border:1px solid rgba(248,81,73,.25);border-radius:8px;padding:8px 12px;font-size:11px;color:#d29922;margin-bottom:12px">⚠️ LIVE TRADING — real money. Double-check before trading.</div>'
    ) +
    `<div style="display:flex;align-items:center;gap:10px;margin-bottom:14px">
      <div style="font-size:20px;font-weight:900;color:#e6edf3">${s.pair.replace('USDT','')}<span style="font-size:12px;color:#484f58">/USDT</span></div>
      <span class="sig-badge ${isL?'long':'short'}" style="font-size:12px">${isL?'▲ LONG':'▼ SHORT'}</span>
      <span class="tier-badge tier-${s.tier}">${s.tier}</span>
      <span style="font-size:11px;color:#8b949e">${s.timeframe.toUpperCase()} · ${s.confidence}% conf</span>
    </div>
    <div style="display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-bottom:14px">
      ${[['Entry','$'+fmt(s.entry),'#e6edf3'],['Stop','$'+fmt(s.stopLoss),'#f85149'],['Target','$'+fmt(s.takeProfit),'#3fb950'],['R:R','1:'+rr,'#d2a8ff']]
        .map(([l,v,c])=>`<div style="background:#0d1117;border-radius:7px;padding:9px;border:1px solid #21262d;text-align:center"><div style="font-size:9px;color:#484f58">${l}</div><div style="font-size:13px;font-weight:800;color:${c};margin-top:3px">${v}</div></div>`).join('')}
    </div>
    <div style="background:rgba(38,166,154,.06);border:1px solid rgba(38,166,154,.2);border-radius:8px;padding:10px 12px;margin-bottom:14px;font-size:11px">
      <div style="color:#26a69a;font-weight:700;margin-bottom:5px">🎯 Trailing Stop (Software Guard)</div>
      <div style="color:#8b949e">Activates +${trailR}R · trails ${trailD}R below peak<br>
        <span style="color:#26a69a">@ $${fmt(s.trailActivate||0)}</span> · Gap ${fmt(s.trailDistance||0)}</div>
    </div>
    <div style="background:#0d1117;border-radius:8px;padding:10px 12px;margin-bottom:14px;border:1px solid #21262d">
      <div style="font-size:11px;color:#8b949e;margin-bottom:6px;font-weight:700">💰 Position Sizing</div>
      <div style="display:grid;grid-template-columns:repeat(3,1fr);gap:6px">
        <div style="text-align:center"><div style="font-size:9px;color:#484f58">My Capital</div><div style="font-size:14px;font-weight:800;color:#e6edf3">$${cap}</div></div>
        <div style="text-align:center"><div style="font-size:9px;color:#484f58">Leverage</div><div style="font-size:14px;font-weight:800;color:#58a6ff">${lev}×</div></div>
        <div style="text-align:center"><div style="font-size:9px;color:#484f58">Notional</div><div style="font-size:14px;font-weight:800;color:#d2a8ff">$${cap*lev}</div></div>
      </div>
    </div>
    <div style="margin-bottom:12px;font-size:11px;color:#8b949e">
      <strong style="color:#e6edf3">Reasons:</strong>
      ${(s.reasons||[]).slice(0,3).map(r=>`<div style="margin-top:3px">• ${r}</div>`).join('')}
    </div>
    <button class="btn ${isL?'btn-green':'btn-red'}" style="width:100%;justify-content:center;font-size:14px;padding:12px" onclick="executeTrade()" id="tradeBtn">
      ${paper?'📝 Simulate':'⚡ Execute'} ${isL?'LONG':'SHORT'} — ${s.pair.replace('USDT','')}
    </button>`;
}

// ── Execute trade ─────────────────────────────────────────────────────────────
async function executeTrade() {
  if (!selectedSignal) return;
  const cfg   = getConfig();
  const paper = isPaper();
  const btn   = document.getElementById('tradeBtn');
  if (!paper && (!cfg.apiKey || !cfg.apiSecret)) { toast('❌ Enter API keys first', 'error'); return; }

  btn.disabled = true;
  btn.textContent = '⟳ Placing order…';
  toast('⏳ Sending trade…', 'info', 30000);

  try {
    const d = await fetchJSON(`${ENGINE}/auto-trade`, {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ signal: selectedSignal, config: cfg, paper_mode: paper }),
    });
    if (d.success) {
      toast(`✅ ${paper?'Simulated':'Executed'} ${selectedSignal.type} ${selectedSignal.pair.replace('USDT','')} @ $${fmt(d.filledPrice||selectedSignal.entry)} | Guard: ${d.guard||'pending'}`, 'success', 6000);
      clearSelection();
      setTimeout(loadAll, 2000);
    } else {
      toast(`❌ ${d.error||'Unknown error'}`, 'error', 6000);
      btn.disabled = false; btn.textContent = '⚡ Retry';
    }
  } catch(e) {
    toast(`❌ ${e.message}`, 'error', 5000);
    btn.disabled = false; btn.textContent = '⚡ Retry';
  }
}

// ── Render positions ──────────────────────────────────────────────────────────
function renderPositions(positions) {
  const el    = document.getElementById('positionsBody');
  const cntEl = document.getElementById('posCount');
  if (!positions.length) {
    cntEl.textContent = '';
    el.innerHTML = '<div class="empty"><div class="empty-icon">📊</div><div class="empty-text">No open positions</div></div>';
    return;
  }
  cntEl.textContent = positions.length + ' position' + (positions.length>1?'s':'');
  const guardMap = {};
  if (guardData && guardData.guards) {
    guardData.guards.forEach(function(g) { guardMap[g.symbol] = g; });
  }
  el.innerHTML = positions.map(function(pos) {
    const g    = guardMap[pos.symbol];
    const isL  = pos.side === 'LONG';
    const pnl  = pos.pnl || 0;
    const pnlCol = pnl >= 0 ? '#3fb950' : '#f85149';
    const sl   = pos.sl  || (g && g.sl)  || 0;
    const tp   = pos.tp  || (g && g.tp)  || 0;
    const trail= pos.trailAct || (g && g.trail_act) || 0;
    const trailActive = g && g.trail_active;
    const guardActive = !!g;
    const entry  = pos.entry || 0;
    const mark   = pos.mark  || 0;
    const tpDist = Math.abs(tp - entry);
    // Progress toward TP, direction-aware:
    // LONG  profits when price rises, SHORT profits when price falls.
    // |mark-entry| alone grows toward TP for shorts even when the price is
    // moving AGAINST the trade (toward SL), which inverted the bar.
    const towardTp = isL ? (mark - entry) : (entry - mark);
    const progress = tpDist > 0 ? Math.min(100, Math.max(0, towardTp/tpDist*100)) : 0;
    const progCol  = towardTp >= 0 ? '#3fb950' : '#f85149';
    return `<div class="pos-card">
      <div class="pos-header">
        <div style="display:flex;align-items:center;gap:8px">
          <span class="pos-symbol">${pos.symbol.replace('USDT','')}<span style="font-size:11px;color:#484f58">/USDT</span></span>
          <span class="sig-badge ${isL?'long':'short'}">${isL?'▲ LONG':'▼ SHORT'}</span>
          <span style="font-size:10px;color:#8b949e">${pos.leverage||1}× ${(pos.marginType||pos.margin_type||'').toUpperCase()}</span>
        </div>
        <div style="display:flex;align-items:center;gap:8px">
          <span class="pos-pnl ${pnl>=0?'pos':'neg'}">${pnl>=0?'+':''}\$${Math.abs(pnl).toFixed(4)}</span>
          <button class="btn btn-red btn-sm" onclick="closePosition('${pos.symbol}')">✕ Close</button>
        </div>
      </div>
      <div class="pos-metrics">
        <div class="pos-metric"><div class="pos-metric-label">Entry</div><div class="pos-metric-val">$${fmt(entry)}</div></div>
        <div class="pos-metric"><div class="pos-metric-label">Mark</div><div class="pos-metric-val" style="color:${pnlCol}">$${fmt(mark)}</div></div>
        <div class="pos-metric"><div class="pos-metric-label">Qty</div><div class="pos-metric-val">${pos.qty||pos.positionAmt||'—'}</div></div>
      </div>
      <div class="pos-levels">
        <div class="pos-level sl"><div class="pos-level-label">🛑 Stop Loss</div><div class="pos-level-val">$${sl?fmt(sl):'—'}</div></div>
        <div class="pos-level tp"><div class="pos-level-label">✅ Take Profit</div><div class="pos-level-val">$${tp?fmt(tp):'—'}</div></div>
        <div class="pos-level trail"><div class="pos-level-label">🎯 Trail ${trailActive?'⚡ ON':''}</div><div class="pos-level-val">$${trail?fmt(trail):'—'}</div></div>
      </div>
      <div style="margin-bottom:8px">
        <div style="display:flex;justify-content:space-between;font-size:9px;color:#484f58;margin-bottom:3px"><span>Entry</span><span>Progress to TP</span><span>TP</span></div>
        <div class="prog-bar"><div class="prog-fill" style="width:${progress}%;background:${progCol}"></div></div>
      </div>
      <div class="guard-row">
        ${guardActive
          ? `<span class="guard-active">🛡️ Guard monitoring${trailActive?' · 🎯 Trail ON':''}</span>`
          : '<span class="guard-inactive">⚠️ Guard not watching this position</span>'}
        ${(g && g.trail_sl) ? `<span style="font-size:10px;color:#26a69a">Trail SL: $${fmt(g.trail_sl)}</span>` : ''}
      </div>
    </div>`;
  }).join('');
}

// ── Close position ────────────────────────────────────────────────────────────
async function closePosition(symbol) {
  if (!confirm('Close ' + symbol + '? This places a MARKET order at current price.')) return;
  const cfg = getConfig();
  if (!cfg.apiKey || !cfg.apiSecret) { toast('❌ Enter API keys to close positions', 'error'); return; }
  toast('⏳ Closing ' + symbol + '…', 'info', 10000);
  try {
    const d = await fetchJSON(`${ENGINE}/close-position`, {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ symbol, apiKey: cfg.apiKey, apiSecret: cfg.apiSecret }),
    });
    if (d.success) { toast('✅ ' + d.message, 'success', 5000); setTimeout(loadAll, 1500); }
    else           { toast('❌ ' + d.error, 'error', 5000); }
  } catch(e) { toast('❌ ' + e.message, 'error', 5000); }
}

// ── Render trade history ──────────────────────────────────────────────────────
function renderHistory(trades) {
  const el = document.getElementById('historyBody');
  if (!trades.length) {
    el.innerHTML = '<div class="empty"><div class="empty-icon">📋</div><div class="empty-text">No trades recorded yet</div></div>';
    return;
  }
  el.innerHTML = trades.slice(0,12).map(function(t) {
    const pnl = t.pnl || 0;
    return `<div class="trade-row">
      <span style="font-size:14px">${t.result==='WIN'?'✅':'🔴'}</span>
      <span class="trade-symbol">${(t.symbol||'').replace('USDT','')}</span>
      <span class="trade-dir sig-badge ${(t.side||'LONG')==='LONG'?'long':'short'}" style="font-size:9px">${t.side||'?'}</span>
      <span class="trade-prices">\$${fmt(t.entry||0)} → \$${fmt(t.exit||0)}</span>
      <span class="trade-pnl" style="color:${pnl>=0?'#3fb950':'#f85149'}">${pnl>=0?'+':''}\$${Math.abs(pnl).toFixed(4)}</span>
      <span style="font-size:9px;color:#484f58;width:70px;text-align:right">${t.time||''}</span>
    </div>`;
  }).join('');
}

// ── Auto-refresh ──────────────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', function() {
  loadAll();
  setInterval(loadAll, 8000);
});
