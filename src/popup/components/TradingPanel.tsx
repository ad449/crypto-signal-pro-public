/**
 * TradingPanel.tsx — Live Trading Account Panel
 * Shows: connection status, guard status, balance, open positions with SL/TP/trail, trade history
 */

import React, { useState, useEffect, useCallback } from 'react';

const ENGINE = 'http://localhost:8732';

interface Position {
  symbol: string; side: 'LONG'|'SHORT'; qty: number;
  entry: number; mark: number; pnl: number;
  leverage: number; marginType: string;
  sl: number; tp: number; trailAct: number; guardActive: boolean;
}
interface Trade {
  time: string; result: 'WIN'|'LOSS'; symbol: string;
  entry: number; exit: number; pnl: number;
}
interface AccountData {
  connected: boolean; current_ip: string; conn_error: string;
  balance: number; guard_running: boolean;
  open_positions: Position[]; trade_history: Trade[];
  stats: { wins: number; losses: number; total_pnl: number; win_rate: number; };
}

function fmt(n: number): string {
  if (!n || isNaN(n)) return '—';
  if (n >= 1000) return n.toLocaleString('en-US', { maximumFractionDigits: 2 });
  if (n >= 1)    return n.toFixed(4);
  if (n >= 0.01) return n.toFixed(5);
  return n.toFixed(6);
}

const TradingPanel: React.FC = () => {
  const [data,      setData]      = useState<AccountData | null>(null);
  const [loading,   setLoading]   = useState(true);
  const [collapsed, setCollapsed] = useState(false);
  const [retrying,  setRetrying]  = useState(false);

  const load = useCallback(async () => {
    try {
      const ctrl = new AbortController();
      const t    = setTimeout(() => ctrl.abort(), 8000);
      const r    = await fetch(`${ENGINE}/live-account`, { signal: ctrl.signal });
      clearTimeout(t);
      if (r.ok) setData(await r.json() as AccountData);
    } catch { /* engine offline */ }
    finally { setLoading(false); }
  }, []);

  useEffect(() => {
    load();
    const t = setInterval(load, 10000);
    return () => clearInterval(t);
  }, [load]);

  const retry = async () => { setRetrying(true); await load(); setRetrying(false); };

  if (loading) return (
    <div style={S.panel}>
      <span style={{ color:'#8b949e', fontSize:12 }}>⏳ Checking account...</span>
    </div>
  );

  if (!data) return (
    <div style={S.panel}>
      <span style={{ color:'#f85149', fontSize:12 }}>⚠️ Engine offline</span>
    </div>
  );

  const connected       = data.connected       ?? false;
  const current_ip      = data.current_ip      ?? '';
  const conn_error      = data.conn_error      ?? '';
  const balance         = data.balance         ?? 0;
  const guard_running   = data.guard_running   ?? false;
  const open_positions  = data.open_positions  ?? [];
  const trade_history   = data.trade_history   ?? [];
  const stats           = data.stats           ?? { wins:0, losses:0, total_pnl:0, win_rate:0 };

  return (
    <div style={S.panel}>

      {/* ── Header bar ─────────────────────────────────────────────────── */}
      <div style={S.header} onClick={() => setCollapsed(c => !c)}>
        <div style={S.hLeft}>
          <span style={{ ...S.dot, background: connected ? '#3fb950' : '#f85149',
            boxShadow: connected ? '0 0 5px #3fb950' : 'none' }} />
          <span style={{ color: connected ? '#3fb950' : '#f85149', fontSize:11, fontWeight:600 }}>
            {connected ? '✓ Binance' : '✗ Binance'}
          </span>
          <span style={{ ...S.dot, marginLeft:8,
            background: guard_running ? '#3fb950' : '#d29922' }} />
          <span style={{ color: guard_running ? '#3fb950' : '#d29922', fontSize:11 }}>
            {guard_running ? '✓ Guard' : '✗ Guard'}
          </span>
          {open_positions.length > 0 && (
            <span style={S.badge}>{open_positions.length} open</span>
          )}
        </div>
        <div style={S.hRight}>
          {connected && (
            <span style={{ color:'#3fb950', fontSize:13, fontWeight:700 }}>
              ${balance.toFixed(2)} USDT
            </span>
          )}
          <span style={{ color:'#484f58', fontSize:10, marginLeft:6 }}>
            {collapsed ? '▼' : '▲'}
          </span>
        </div>
      </div>

      {!collapsed && (
        <div style={{ paddingBottom:6 }}>

          {/* ── Not connected: show IP fix ──────────────────────────────── */}
          {!connected && (
            <div style={S.ipBox}>
              <div style={{ color:'#f85149', fontSize:12, fontWeight:600, marginBottom:4 }}>
                ❌ Connection Failed
              </div>
              <div style={{ color:'#8b949e', fontSize:11, marginBottom:8 }}>
                {conn_error || 'API key rejected — IP not whitelisted'}
              </div>
              <div style={{ fontSize:11, color:'#8b949e', marginBottom:2 }}>Your current IP:</div>
              <div style={S.ipVal}>{current_ip}</div>
              <div style={{ fontSize:11, color:'#484f58', marginBottom:10 }}>
                Add this IP to your Binance API key whitelist → save → retry
              </div>
              <div style={{ display:'flex', gap:8 }}>
                <a href="https://www.binance.com/en/my/settings/api-management"
                   target="_blank" rel="noreferrer" style={S.ipBtn}>
                  Open Binance API Management →
                </a>
                <button onClick={retry} style={S.retryBtn}>
                  {retrying ? '⏳' : '↻ Retry'}
                </button>
              </div>
            </div>
          )}

          {/* ── Guard warning ───────────────────────────────────────────── */}
          {connected && !guard_running && (
            <div style={S.guardWarn}>
              <span style={{ color:'#d29922', fontSize:11, fontWeight:600 }}>
                ⚠️ Guard is OFF — SL/TP won't trigger automatically
              </span><br />
              <code style={{ color:'#8b949e', fontSize:10 }}>
                sudo systemctl start crypto-signal-guard
              </code>
            </div>
          )}

          {/* ── Open positions ──────────────────────────────────────────── */}
          {open_positions.length > 0 && (
            <div style={S.section}>
              <div style={S.secTitle}>📈 OPEN POSITIONS</div>
              {open_positions.map((pos, i) => {
                const pc = pos.pnl >= 0 ? '#3fb950' : '#f85149';
                const sc = pos.side === 'LONG' ? '#3fb950' : '#f85149';
                return (
                  <div key={i} style={S.posCard}>
                    <div style={{ display:'flex', justifyContent:'space-between', marginBottom:6 }}>
                      <div style={{ display:'flex', alignItems:'center', gap:6 }}>
                        <span style={{ fontSize:14, fontWeight:700, color:'#e6edf3' }}>
                          {pos.symbol.replace('USDT', '/USDT')}
                        </span>
                        <span style={{ fontSize:10, fontWeight:700, color:sc,
                          border:`1px solid ${sc}44`, background:sc+'22',
                          padding:'1px 6px', borderRadius:4 }}>{pos.side}</span>
                        <span style={{ fontSize:10, color:'#8b949e' }}>
                          {pos.leverage}x {pos.marginType}
                        </span>
                      </div>
                      <span style={{ fontSize:14, fontWeight:700, color:pc }}>
                        {pos.pnl >= 0 ? '+' : ''}${pos.pnl.toFixed(4)}
                      </span>
                    </div>

                    {/* Entry / Mark / Qty */}
                    <div style={{ display:'flex', gap:6, marginBottom:8 }}>
                      {[
                        { label:'Entry', value:`$${fmt(pos.entry)}`, color:'#e6edf3' },
                        { label:'Mark',  value:`$${fmt(pos.mark)}`,  color:'#e6edf3' },
                        { label:'Qty',   value:`${pos.qty}`,          color:'#8b949e' },
                      ].map(({ label, value, color }) => (
                        <div key={label} style={S.priceBox}>
                          <div style={{ fontSize:9, color:'#484f58' }}>{label}</div>
                          <div style={{ fontSize:11, fontWeight:600, color }}>{value}</div>
                        </div>
                      ))}
                    </div>

                    {/* SL / TP / Trail */}
                    <div style={S.levPanel}>
                      <div style={{ fontSize:10, color:'#26a69a', fontWeight:600, marginBottom:5 }}>
                        {pos.guardActive ? '🛡️ Guard monitoring — auto SL/TP/Trail active' : '⚠️ Guard not watching this position'}
                      </div>
                      <div style={{ display:'flex', gap:6 }}>
                        {[
                          { label:'🛑 Stop Loss',    value:`$${fmt(pos.sl)}`,       color:'#f85149' },
                          { label:'✅ Take Profit',  value:`$${fmt(pos.tp)}`,       color:'#3fb950' },
                          { label:'🎯 Trail Starts', value:`$${fmt(pos.trailAct)}`, color:'#26a69a' },
                        ].map(({ label, value, color }) => (
                          <div key={label} style={{ ...S.levBox, borderColor:color+'44' }}>
                            <div style={{ fontSize:9, color, fontWeight:700 }}>{label}</div>
                            <div style={{ fontSize:11, fontWeight:700, color }}>{value}</div>
                          </div>
                        ))}
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          {/* No positions */}
          {connected && open_positions.length === 0 && (
            <div style={{ padding:'8px 12px', color:'#484f58', fontSize:11, textAlign:'center' }}>
              No open positions — open a trade on Binance, guard auto-protects it
            </div>
          )}

          {/* ── Stats ──────────────────────────────────────────────────── */}
          {(stats.wins + stats.losses) > 0 && (
            <div style={S.section}>
              <div style={S.secTitle}>📊 REAL ACCOUNT STATS</div>
              <div style={{ display:'flex', gap:6 }}>
                {[
                  { label:'Wins',      value:String(stats.wins),    color:'#3fb950' },
                  { label:'Losses',    value:String(stats.losses),  color:'#f85149' },
                  { label:'Win Rate',  value:`${stats.win_rate}%`,  color: stats.win_rate >= 60 ? '#3fb950' : '#d29922' },
                  { label:'Total P&L', value:`${stats.total_pnl >= 0 ? '+' : ''}$${stats.total_pnl.toFixed(3)}`,
                                                                    color: stats.total_pnl >= 0 ? '#3fb950' : '#f85149' },
                ].map(({ label, value, color }) => (
                  <div key={label} style={S.statBox}>
                    <div style={{ fontSize:16, fontWeight:700, color }}>{value}</div>
                    <div style={{ fontSize:9, color:'#8b949e', marginTop:2 }}>{label}</div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* ── Trade history ───────────────────────────────────────────── */}
          {trade_history.length > 0 && (
            <div style={S.section}>
              <div style={S.secTitle}>📋 RECENT TRADES (Guard)</div>
              {trade_history.slice(0, 8).map((t, i) => (
                <div key={i} style={S.tradeRow}>
                  <span style={{ fontSize:13 }}>{t.result === 'WIN' ? '✅' : '🔴'}</span>
                  <span style={{ fontSize:11, fontWeight:600, color:'#e6edf3', width:50 }}>
                    {(t.symbol || '').replace('USDT','')}
                  </span>
                  <span style={{ fontSize:11, color:'#8b949e', flex:1 }}>${fmt(t.entry || 0)}</span>
                  <span style={{ fontSize:10, color:'#484f58' }}>→</span>
                  <span style={{ fontSize:11, color:'#e6edf3', flex:1 }}>${fmt(t.exit || 0)}</span>
                  <span style={{ fontSize:12, fontWeight:700, width:65, textAlign:'right',
                    color: (t.pnl || 0) >= 0 ? '#3fb950' : '#f85149' }}>
                    {(t.pnl || 0) >= 0 ? '+' : ''}${(t.pnl || 0).toFixed(4)}
                  </span>
                </div>
              ))}
            </div>
          )}

        </div>
      )}
    </div>
  );
};

export default TradingPanel;

// ── Styles ────────────────────────────────────────────────────────────────────
const S: Record<string, React.CSSProperties> = {
  panel:    { background:'#161b22', borderRadius:10, margin:'6px 8px',
              border:'1px solid #30363d', overflow:'hidden' },
  header:   { display:'flex', justifyContent:'space-between', alignItems:'center',
              padding:'8px 12px', cursor:'pointer', borderBottom:'1px solid #21262d' },
  hLeft:    { display:'flex', alignItems:'center', gap:5 },
  hRight:   { display:'flex', alignItems:'center', gap:6 },
  dot:      { display:'inline-block', width:7, height:7, borderRadius:'50%' },
  badge:    { background:'rgba(88,166,255,0.15)', border:'1px solid rgba(88,166,255,0.4)',
              color:'#58a6ff', fontSize:10, fontWeight:700,
              padding:'1px 6px', borderRadius:10, marginLeft:6 },

  ipBox:    { margin:'8px 10px', padding:12, background:'#1c0d0d',
              borderRadius:8, border:'1px solid #f85149' },
  ipVal:    { fontSize:15, fontWeight:700, color:'#e6edf3', fontFamily:'monospace',
              padding:'4px 8px', background:'#0d1117', borderRadius:6,
              border:'1px solid #30363d', marginBottom:6 },
  ipBtn:    { flex:2, padding:'6px 10px', background:'rgba(88,166,255,0.15)',
              border:'1px solid #58a6ff', borderRadius:6, color:'#58a6ff',
              fontSize:11, fontWeight:600, cursor:'pointer',
              textDecoration:'none', textAlign:'center' as const },
  retryBtn: { flex:1, padding:'6px 10px', background:'none',
              border:'1px solid #30363d', borderRadius:6,
              color:'#8b949e', fontSize:11, cursor:'pointer' },

  guardWarn:{ margin:'4px 10px 8px', padding:8, background:'#1c1a0d',
              borderRadius:8, border:'1px solid #d29922' },

  section:  { padding:'4px 10px 2px' },
  secTitle: { fontSize:10, fontWeight:700, color:'#484f58',
              letterSpacing:'0.8px', marginBottom:6, marginTop:4 },

  posCard:  { background:'#0d1117', borderRadius:8, padding:10,
              marginBottom:6, border:'1px solid #21262d' },
  priceBox: { flex:1, background:'#161b22', borderRadius:6, padding:6,
              textAlign:'center' as const, border:'1px solid #30363d' },
  levPanel: { background:'#0d1f1a', borderRadius:6, padding:8,
              border:'1px solid rgba(38,166,154,0.3)' },
  levBox:   { flex:1, padding:6, borderRadius:6, borderWidth:1,
              borderStyle:'solid', textAlign:'center' as const,
              background:'rgba(0,0,0,0.3)' },

  statBox:  { flex:1, background:'#0d1117', borderRadius:8, padding:8,
              textAlign:'center' as const, border:'1px solid #30363d' },
  tradeRow: { display:'flex', alignItems:'center', gap:6,
              padding:'4px 0', borderBottom:'1px solid #21262d' },
};
