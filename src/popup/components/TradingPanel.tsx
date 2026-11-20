/**
 * TradingPanel.tsx — Demo Trading Panel
 * $200 paper account with real Binance prices, $10 margin × 5x leverage per trade.
 * Shows: balance, equity, open positions with live P&L, trade history, stats.
 */

import React, { useState, useEffect, useCallback } from 'react';

const ENGINE = 'http://localhost:8732';

interface Position {
  symbol: string; side: 'LONG'|'SHORT'; qty: number;
  entry: number; mark: number; pnl: number; gross_pnl: number; fees: number;
  leverage: number; marginType: string;
  sl: number; tp: number; trailAct: number; guardActive: boolean;
  margin: number; notional: number; confidence: number;
  timeframe: string; trail_active: boolean;
}
interface Trade {
  id: string; symbol: string; side: string; result: 'WIN'|'LOSS';
  entry: number; exit: number; pnl: number; pnl_pct: number;
  reason: string; margin: number; leverage: number; notional: number;
  confidence: number; timeframe: string; closed_at: number;
}
interface Stats {
  wins: number; losses: number; total: number;
  win_rate: number; total_pnl: number;
  avg_win: number; avg_loss: number;
  best_trade: number; worst_trade: number;
}
interface AccountData {
  demo_mode: boolean; connected: boolean;
  balance: number; starting_balance: number;
  equity: number; unrealized_pnl: number;
  total_pnl: number; total_pnl_pct: number;
  open_positions: Position[]; trade_history: Trade[];
  stats: Stats;
  market_trend: string; active_mode: string;
}

function fmt(n: number): string {
  if (!n || isNaN(n)) return '—';
  if (n >= 1000) return n.toLocaleString('en-US', { maximumFractionDigits: 2 });
  if (n >= 1)    return n.toFixed(4);
  if (n >= 0.01) return n.toFixed(5);
  return n.toFixed(6);
}
function money(n: number): string {
  if (!n || isNaN(n)) return '$0.00';
  const sign = n >= 0 ? '' : '-';
  return `${sign}$${Math.abs(n).toFixed(2)}`;
}

const TradingPanel: React.FC = () => {
  const [data,      setData]      = useState<AccountData | null>(null);
  const [loading,   setLoading]   = useState(true);
  const [collapsed, setCollapsed] = useState(false);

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
    const t = setInterval(load, 10000);   // 10s refresh — live price updates
    return () => clearInterval(t);
  }, [load]);

  const resetDemo = async () => {
    if (!confirm('Reset demo account to $200? All positions and history will be cleared.')) return;
    try { await fetch(`${ENGINE}/reset-demo`, { method:'POST' }); } catch {}
    load();
  };

  const closePos = async (symbol: string) => {
    try {
      await fetch(`${ENGINE}/close-position`, {
        method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({ symbol }),
      });
    } catch {}
    load();
  };

  if (loading) return (
    <div style={S.panel}>
      <span style={{ color:'#8b949e', fontSize:12 }}>⏳ Loading demo account...</span>
    </div>
  );

  if (!data) return (
    <div style={S.panel}>
      <span style={{ color:'#f85149', fontSize:12 }}>⚠️ Engine offline</span>
    </div>
  );

  const balance       = data.balance         ?? 0;
  const starting      = data.starting_balance ?? 200;
  const equity        = data.equity          ?? balance;
  const unrealized    = data.unrealized_pnl  ?? 0;
  const totalPnl      = data.total_pnl       ?? 0;
  const totalPnlPct   = data.total_pnl_pct   ?? 0;
  const open_positions = data.open_positions  ?? [];
  const trade_history  = data.trade_history   ?? [];
  const stats          = data.stats           ?? { wins:0, losses:0, total:0, win_rate:0, total_pnl:0, avg_win:0, avg_loss:0, best_trade:0, worst_trade:0 };

  return (
    <div style={S.panel}>

      {/* ── Header bar ─────────────────────────────────────────────────── */}
      <div style={S.header} onClick={() => setCollapsed(c => !c)}>
        <div style={S.hLeft}>
          <span style={{ ...S.dot, background:'#a371f7', boxShadow:'0 0 5px #a371f7' }} />
          <span style={{ color:'#a371f7', fontSize:11, fontWeight:600 }}>DEMO</span>
          <span style={{ fontSize:10, color:'#8b949e' }}>$10 × 5x</span>
          {open_positions.length > 0 && (
            <span style={S.badge}>{open_positions.length} open</span>
          )}
        </div>
        <div style={S.hRight}>
          <span style={{ color:'#e6edf3', fontSize:13, fontWeight:700 }}>
            ${balance.toFixed(2)}
          </span>
          <span style={{ color: unrealized >= 0 ? '#3fb950' : '#f85149', fontSize:11, marginLeft:6 }}>
            {unrealized >= 0 ? '+' : ''}${unrealized.toFixed(2)}
          </span>
          <span style={{ color:'#484f58', fontSize:10, marginLeft:6 }}>
            {collapsed ? '▼' : '▲'}
          </span>
        </div>
      </div>

      {!collapsed && (
        <div style={{ paddingBottom:6 }}>

          {/* ── Account summary ─────────────────────────────────────────── */}
          <div style={S.acctSummary}>
            <div style={S.acctRow}>
              <span style={S.acctLabel}>Starting Balance</span>
              <span style={S.acctVal}>${starting.toFixed(2)}</span>
            </div>
            <div style={S.acctRow}>
              <span style={S.acctLabel}>Available Balance</span>
              <span style={S.acctVal}>${balance.toFixed(2)}</span>
            </div>
            <div style={S.acctRow}>
              <span style={S.acctLabel}>Equity (incl. P&L)</span>
              <span style={{ ...S.acctVal, color: equity >= starting ? '#3fb950' : '#f85149', fontWeight:700 }}>
                ${equity.toFixed(2)}
              </span>
            </div>
            <div style={S.acctRow}>
              <span style={S.acctLabel}>Total Realized P&L</span>
              <span style={{ ...S.acctVal, color: totalPnl >= 0 ? '#3fb950' : '#f85149', fontWeight:700 }}>
                {totalPnl >= 0 ? '+' : ''}${totalPnl.toFixed(2)} ({totalPnlPct >= 0 ? '+' : ''}{totalPnlPct.toFixed(1)}%)
              </span>
            </div>
            <div style={S.acctRow}>
              <span style={S.acctLabel}>Per Trade</span>
              <span style={S.acctVal}>$10 margin × 5x = $50</span>
            </div>
            {data.total_fees > 0 && (
              <div style={S.acctRow}>
                <span style={S.acctLabel}>Total Fees Paid</span>
                <span style={{ ...S.acctVal, color:'#d29922' }}>
                  -${data.total_fees.toFixed(4)}
                </span>
              </div>
            )}
          </div>

          {/* ── Open positions ──────────────────────────────────────────── */}
          {open_positions.length > 0 && (
            <div style={S.section}>
              <div style={S.secTitle}>📈 OPEN POSITIONS ({open_positions.length})</div>
              {open_positions.map((pos, i) => {
                const pc = pos.pnl >= 0 ? '#3fb950' : '#f85149';
                const sc = pos.side === 'LONG' ? '#3fb950' : '#f85149';
                const pnlPct = pos.margin ? (pos.pnl / pos.margin * 100) : 0;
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
                          {pos.leverage}x · {pos.timeframe} · {pos.confidence}%
                        </span>
                      </div>
                      <div style={{ textAlign:'right' }}>
                        <div style={{ fontSize:14, fontWeight:700, color:pc }}>
                          {pos.pnl >= 0 ? '+' : ''}${pos.pnl.toFixed(4)}
                        </div>
                        <div style={{ fontSize:9, color:pc }}>
                          {pnlPct >= 0 ? '+' : ''}{pnlPct.toFixed(1)}% margin
                        </div>
                        <div style={{ fontSize:9, color:'#484f58' }}>
                          fees ${pos.fees?.toFixed(4) || '0.00'}
                        </div>
                      </div>
                    </div>

                    {/* Entry / Mark / Qty / Margin */}
                    <div style={{ display:'flex', gap:5, marginBottom:8 }}>
                      {[
                        { label:'Entry',  value:`$${fmt(pos.entry)}`, color:'#e6edf3' },
                        { label:'Mark',   value:`$${fmt(pos.mark)}`,  color:'#e6edf3' },
                        { label:'Qty',    value:`${pos.qty.toFixed(4)}`, color:'#8b949e' },
                        { label:'Margin', value:`$${pos.margin}`,     color:'#8b949e' },
                      ].map(({ label, value, color }) => (
                        <div key={label} style={S.priceBox}>
                          <div style={{ fontSize:9, color:'#484f58' }}>{label}</div>
                          <div style={{ fontSize:10, fontWeight:600, color }}>{value}</div>
                        </div>
                      ))}
                    </div>

                    {/* SL / TP / Trail */}
                    <div style={S.levPanel}>
                      <div style={{ fontSize:10, color:'#26a69a', fontWeight:600, marginBottom:5 }}>
                        🛡️ Demo SL/TP/Trail active {pos.trail_active ? '· 🎯 Trailing' : ''}
                      </div>
                      <div style={{ display:'flex', gap:5 }}>
                        {[
                          { label:'🛑 SL',  value:`$${fmt(pos.sl)}`,       color:'#f85149' },
                          { label:'✅ TP',  value:`$${fmt(pos.tp)}`,       color:'#3fb950' },
                          { label:'🎯 Trail', value:`$${fmt(pos.trailAct)}`, color:'#26a69a' },
                        ].map(({ label, value, color }) => (
                          <div key={label} style={{ ...S.levBox, borderColor:color+'44' }}>
                            <div style={{ fontSize:9, color, fontWeight:700 }}>{label}</div>
                            <div style={{ fontSize:10, fontWeight:700, color }}>{value}</div>
                          </div>
                        ))}
                      </div>
                    </div>

                    {/* Close button */}
                    <button onClick={() => closePos(pos.symbol)} style={S.closeBtn}>
                      Close at Market
                    </button>
                  </div>
                );
              })}
            </div>
          )}

          {/* No positions */}
          {open_positions.length === 0 && (
            <div style={{ padding:'8px 12px', color:'#484f58', fontSize:11, textAlign:'center' }}>
              No open positions — engine will auto-trade signals that pass all filters
            </div>
          )}

          {/* ── Stats ──────────────────────────────────────────────────── */}
          {stats.total > 0 && (
            <div style={S.section}>
              <div style={S.secTitle}>📊 DEMO STATS</div>
              <div style={{ display:'flex', gap:5 }}>
                {[
                  { label:'Wins',      value:String(stats.wins),    color:'#3fb950' },
                  { label:'Losses',    value:String(stats.losses),  color:'#f85149' },
                  { label:'Win Rate',  value:`${stats.win_rate}%`,  color: stats.win_rate >= 50 ? '#3fb950' : '#d29922' },
                  { label:'Total P&L', value:`${stats.total_pnl >= 0 ? '+' : ''}$${stats.total_pnl.toFixed(2)}`,
                                                                    color: stats.total_pnl >= 0 ? '#3fb950' : '#f85149' },
                ].map(({ label, value, color }) => (
                  <div key={label} style={S.statBox}>
                    <div style={{ fontSize:16, fontWeight:700, color }}>{value}</div>
                    <div style={{ fontSize:9, color:'#8b949e', marginTop:2 }}>{label}</div>
                  </div>
                ))}
              </div>
              {(stats.avg_win !== 0 || stats.avg_loss !== 0) && (
                <div style={{ display:'flex', gap:5, marginTop:5 }}>
                  {[
                    { label:'Avg Win',   value:`+$${stats.avg_win.toFixed(3)}`,  color:'#3fb950' },
                    { label:'Avg Loss',  value:`-$${Math.abs(stats.avg_loss).toFixed(3)}`, color:'#f85149' },
                    { label:'Best',      value:`+$${stats.best_trade.toFixed(3)}`, color:'#3fb950' },
                    { label:'Worst',     value:`-$${Math.abs(stats.worst_trade).toFixed(3)}`, color:'#f85149' },
                  ].map(({ label, value, color }) => (
                    <div key={label} style={{ ...S.statBox, padding:6 }}>
                      <div style={{ fontSize:11, fontWeight:600, color }}>{value}</div>
                      <div style={{ fontSize:9, color:'#8b949e', marginTop:1 }}>{label}</div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* ── Trade history ───────────────────────────────────────────── */}
          {trade_history.length > 0 && (
            <div style={S.section}>
              <div style={S.secTitle}>📋 CLOSED TRADES</div>
              {trade_history.slice(0, 10).map((t, i) => {
                const tc = (t.pnl || 0) >= 0 ? '#3fb950' : '#f85149';
                return (
                  <div key={i} style={S.tradeRow}>
                    <span style={{ fontSize:13 }}>{t.result === 'WIN' ? '✅' : '🔴'}</span>
                    <span style={{ fontSize:11, fontWeight:600, color:'#e6edf3', width:55 }}>
                      {(t.symbol || '').replace('USDT','')}
                    </span>
                    <span style={{ fontSize:10, color:'#8b949e', width:28 }}>
                      {t.side === 'SHORT' ? 'S' : 'L'}
                    </span>
                    <span style={{ fontSize:11, color:'#8b949e', flex:1 }}>${fmt(t.entry || 0)}</span>
                    <span style={{ fontSize:10, color:'#484f58' }}>→</span>
                    <span style={{ fontSize:11, color:'#e6edf3', flex:1 }}>${fmt(t.exit || 0)}</span>
                    <span style={{ fontSize:12, fontWeight:700, width:70, textAlign:'right', color: tc }}>
                      {(t.pnl || 0) >= 0 ? '+' : ''}${(t.pnl || 0).toFixed(3)}
                    </span>
                  </div>
                );
              })}
            </div>
          )}

          {/* ── Reset button ─────────────────────────────────────────────── */}
          <div style={{ padding:'6px 10px 8px' }}>
            <button onClick={resetDemo} style={S.resetBtn}>
              ↻ Reset Demo Account
            </button>
          </div>

        </div>
      )}
    </div>
  );
};

export default TradingPanel;

// ── Styles ────────────────────────────────────────────────────────────────────
const S: Record<string, React.CSSProperties> = {
  panel:    { background:'#161b22', borderRadius:10, margin:'6px 8px',
              border:'1px solid #30363d',
              display:'flex', flexDirection:'column' },
  header:   { display:'flex', justifyContent:'space-between', alignItems:'center',
              padding:'8px 12px', cursor:'pointer', borderBottom:'1px solid #21262d',
              flexShrink:0 },
  hLeft:    { display:'flex', alignItems:'center', gap:5 },
  hRight:   { display:'flex', alignItems:'center', gap:6 },
  dot:      { display:'inline-block', width:7, height:7, borderRadius:'50%' },
  badge:    { background:'rgba(163,113,247,0.15)', border:'1px solid rgba(163,113,247,0.4)',
              color:'#a371f7', fontSize:10, fontWeight:700,
              padding:'1px 6px', borderRadius:10, marginLeft:6 },

  acctSummary:{ margin:'8px 10px', padding:10, background:'#0d1117',
                borderRadius:8, border:'1px solid #21262d', flexShrink:0 },
  acctRow:  { display:'flex', justifyContent:'space-between', alignItems:'center',
              padding:'3px 0' },
  acctLabel:{ fontSize:11, color:'#8b949e' },
  acctVal:  { fontSize:11, fontWeight:600, color:'#e6edf3' },

  section:  { padding:'4px 10px 2px' },
  secTitle: { fontSize:10, fontWeight:700, color:'#484f58',
              letterSpacing:'0.8px', marginBottom:6, marginTop:4 },

  posCard:  { background:'#0d1117', borderRadius:8, padding:10,
              marginBottom:6, border:'1px solid #21262d' },
  priceBox: { flex:1, background:'#161b22', borderRadius:6, padding:5,
              textAlign:'center' as const, border:'1px solid #30363d' },
  levPanel: { background:'#0d1f1a', borderRadius:6, padding:8,
              border:'1px solid rgba(38,166,154,0.3)' },
  levBox:   { flex:1, padding:5, borderRadius:6, borderWidth:1,
              borderStyle:'solid', textAlign:'center' as const,
              background:'rgba(0,0,0,0.3)' },

  closeBtn: { width:'100%', marginTop:8, padding:'5px 10px', background:'rgba(248,81,73,0.1)',
              border:'1px solid rgba(248,81,73,0.3)', borderRadius:6,
              color:'#f85149', fontSize:11, fontWeight:600, cursor:'pointer' },

  statBox:  { flex:1, background:'#0d1117', borderRadius:8, padding:8,
              textAlign:'center' as const, border:'1px solid #30363d' },
  tradeRow: { display:'flex', alignItems:'center', gap:5,
              padding:'4px 0', borderBottom:'1px solid #21262d' },

  resetBtn: { width:'100%', padding:'6px', background:'none',
              border:'1px solid #30363d', borderRadius:6,
              color:'#8b949e', fontSize:11, cursor:'pointer' },
};
