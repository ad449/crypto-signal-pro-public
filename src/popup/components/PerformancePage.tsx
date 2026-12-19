import React, { useState, useEffect, useCallback } from "react";
import browser from 'webextension-polyfill';

// ─── API ──────────────────────────────────────────────────────────────────────
const API = "http://localhost:8732";

async function apiFetch(path: string) {
  const r = await fetch(`${API}${path}`, { signal: AbortSignal.timeout(5000) });
  if (!r.ok) throw new Error(`${r.status}`);
  return r.json();
}

// ─── Helpers ──────────────────────────────────────────────────────────────────
function fmt(p: number) {
  if (!p || isNaN(p)) return "—";
  if (p >= 1000) return "$" + p.toLocaleString("en-US", { maximumFractionDigits: 0 });
  if (p >= 1)    return "$" + p.toFixed(4);
  return "$" + p.toFixed(6);
}

function pct(n: number, total: number) {
  return total > 0 ? Math.round((n / total) * 100) : 0;
}

function timeAgo(ts: number) {
  const s = Math.floor((Date.now() - ts) / 1000);
  if (s < 60)    return `${s}s ago`;
  if (s < 3600)  return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

// ─── Styles ───────────────────────────────────────────────────────────────────
const CSS = `
  * { box-sizing: border-box; margin: 0; padding: 0; }
  @keyframes fadeUp { from { opacity:0; transform:translateY(10px); } to { opacity:1; transform:none; } }
  @keyframes spin   { to { transform:rotate(360deg); } }
  @keyframes pulse  { 0%,100% { opacity:1; } 50% { opacity:.4; } }

  body, .root {
    background: #0a0e17;
    color: #e2e8f0;
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
    font-size: 13px;
    min-height: 100%;
  }

  /* ── Layout ── */
  .root { padding: 0 0 24px; }
  .container { max-width: 100%; }

  /* ── Header ── */
  .header {
    background: linear-gradient(135deg, #0f1729 0%, #131d35 100%);
    border-bottom: 1px solid rgba(99,179,237,.12);
    padding: 14px 16px 12px;
    display: flex; align-items: center; justify-content: space-between;
  }
  .header-left { display: flex; align-items: center; gap: 10px; }
  .logo {
    width: 28px; height: 28px; border-radius: 8px;
    background: linear-gradient(135deg, #667eea, #764ba2);
    display: flex; align-items: center; justify-content: center;
    font-size: 14px; flex-shrink: 0;
  }
  .header-title   { font-size: 15px; font-weight: 800; color: #fff; }
  .header-sub     { font-size: 10px; color: #64748b; margin-top: 1px; }
  .live-dot {
    display: inline-flex; align-items: center; gap: 4px;
    font-size: 10px; font-weight: 700; color: #3fb950;
    background: rgba(63,185,80,.1); border: 1px solid rgba(63,185,80,.2);
    border-radius: 20px; padding: 3px 8px;
  }
  .live-dot::before {
    content:''; width:6px; height:6px; border-radius:50%;
    background:#3fb950; animation: pulse 2s infinite;
  }

  /* ── Tabs ── */
  .tabs {
    display: flex; gap: 2px; padding: 10px 12px 0;
    border-bottom: 1px solid rgba(255,255,255,.06);
  }
  .tab {
    padding: 7px 14px; border: none; border-radius: 8px 8px 0 0;
    font-size: 11px; font-weight: 700; cursor: pointer;
    transition: all .15s; letter-spacing: .3px;
    background: transparent; color: #64748b; border-bottom: 2px solid transparent;
  }
  .tab.active {
    color: #63b3ed; border-bottom: 2px solid #63b3ed;
    background: rgba(99,179,237,.06);
  }
  .tab:hover:not(.active) { color: #94a3b8; }

  /* ── Content ── */
  .content { padding: 14px 12px; animation: fadeUp .2s ease both; }

  /* ── Stat cards ── */
  .stats-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; margin-bottom: 14px; }
  .stat-card {
    background: #111827; border: 1px solid rgba(255,255,255,.07);
    border-radius: 10px; padding: 12px 10px; text-align: center;
  }
  .stat-card-val  { font-size: 22px; font-weight: 900; line-height: 1; }
  .stat-card-lbl  { font-size: 10px; color: #64748b; margin-top: 4px; text-transform: uppercase; letter-spacing: .5px; }

  /* ── Summary card ── */
  .summary-card {
    background: #111827; border: 1px solid rgba(255,255,255,.07);
    border-radius: 12px; padding: 14px; margin-bottom: 10px;
  }
  .summary-card-title {
    font-size: 10px; font-weight: 800; color: #475569;
    text-transform: uppercase; letter-spacing: .7px; margin-bottom: 12px;
    display: flex; align-items: center; justify-content: space-between;
  }

  /* ── Progress bar ── */
  .bar-wrap { background: rgba(255,255,255,.06); border-radius: 4px; height: 6px; overflow: hidden; margin: 6px 0 2px; }
  .bar-fill  { height: 100%; border-radius: 4px; transition: width .5s cubic-bezier(.4,0,.2,1); }

  /* ── Signal row ── */
  .sig-row {
    padding: 11px 0; border-bottom: 1px solid rgba(255,255,255,.05);
  }
  .sig-row:last-child { border-bottom: none; }
  .sig-top   { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; }
  .sig-left  { flex: 1; min-width: 0; }
  .sig-pair  { font-size: 13px; font-weight: 800; }
  .sig-meta  { font-size: 10px; color: #64748b; margin-top: 2px; }
  .sig-right { text-align: right; flex-shrink: 0; }

  /* ── Trade progress bar ── */
  .trade-bar-wrap {
    margin-top: 9px; padding: 8px 10px; border-radius: 8px;
    background: rgba(255,255,255,.03); border: 1px solid rgba(255,255,255,.05);
  }
  .trade-bar-labels {
    display: flex; justify-content: space-between;
    font-size: 9px; color: #475569; margin-bottom: 5px; letter-spacing: .2px;
  }
  .trade-bar-track {
    position: relative; height: 8px; border-radius: 4px;
    background: rgba(255,255,255,.07); overflow: visible;
  }
  .trade-bar-sl   { position: absolute; left: 0; top: 0; height: 100%; border-radius: 4px 0 0 4px; background: rgba(248,113,113,.35); }
  .trade-bar-gain { position: absolute; top: 0; height: 100%; border-radius: 0; }
  .trade-bar-trail{ position: absolute; top: -3px; width: 2px; height: 14px; border-radius: 1px; background: #fbbf24; }
  .trade-bar-tp   { position: absolute; top: -3px; right: 0; width: 2px; height: 14px; border-radius: 1px; background: #34d399; }
  .trade-bar-cur  {
    position: absolute; top: -4px; width: 10px; height: 16px;
    border-radius: 2px; background: #fff; transform: translateX(-50%);
    box-shadow: 0 0 6px rgba(255,255,255,.4);
  }
  .trade-stats {
    display: flex; gap: 10px; margin-top: 7px; flex-wrap: wrap;
  }
  .trade-stat {
    display: flex; flex-direction: column; align-items: center;
    padding: 4px 8px; border-radius: 6px; background: rgba(255,255,255,.04); flex: 1; min-width: 50px;
  }
  .trade-stat-val { font-size: 12px; font-weight: 800; line-height: 1; }
  .trade-stat-lbl { font-size: 9px; color: #475569; margin-top: 2px; text-transform: uppercase; letter-spacing: .4px; }

  /* ── Badges ── */
  .badge {
    display: inline-flex; align-items: center;
    font-size: 10px; font-weight: 700; border-radius: 6px; padding: 2px 7px;
  }
  .badge-long    { background: rgba(52,211,153,.12); color: #34d399; }
  .badge-short   { background: rgba(248,113,113,.12); color: #f87171; }
  .badge-golden  { background: rgba(251,191,36,.12);  color: #fbbf24; }
  .badge-silver  { background: rgba(148,163,184,.12); color: #94a3b8; }
  .badge-win     { background: rgba(52,211,153,.12);  color: #34d399; }
  .badge-loss    { background: rgba(248,113,113,.12); color: #f87171; }
  .badge-open    { background: rgba(99,179,237,.12);  color: #63b3ed; }

  /* ── Demo panel ── */
  .demo-header {
    display: flex; gap: 0; border-radius: 10px; overflow: hidden;
    margin-bottom: 12px; border: 1px solid rgba(255,255,255,.07);
  }
  .demo-metric {
    flex: 1; padding: 12px 10px; text-align: center;
    background: #111827; border-right: 1px solid rgba(255,255,255,.07);
  }
  .demo-metric:last-child { border-right: none; }
  .demo-metric-val { font-size: 18px; font-weight: 900; }
  .demo-metric-lbl { font-size: 10px; color: #64748b; margin-top: 3px; text-transform: uppercase; }

  /* ── Empty ── */
  .empty { text-align: center; padding: 28px 20px; color: #374151; }
  .empty-icon { font-size: 28px; margin-bottom: 8px; }
  .empty-txt  { font-size: 12px; }

  /* ── Spinner ── */
  .spinner { width:16px; height:16px; border:2px solid rgba(255,255,255,.1); border-top-color:#63b3ed; border-radius:50%; animation:spin .7s linear infinite; display:inline-block; }

  /* ── Refresh btn ── */
  .refresh-btn {
    background: rgba(99,179,237,.1); border: 1px solid rgba(99,179,237,.2);
    border-radius: 8px; padding: 5px 12px; color: #63b3ed;
    font-size: 11px; font-weight: 700; cursor: pointer; display: flex;
    align-items: center; gap: 5px; transition: all .15s;
  }
  .refresh-btn:hover { background: rgba(99,179,237,.18); }
  .refresh-btn:disabled { opacity:.5; cursor:wait; }

  /* ── Section title ── */
  .section-title {
    font-size: 10px; font-weight: 800; color: #475569;
    text-transform: uppercase; letter-spacing: .7px;
    margin: 14px 0 8px; display: flex; align-items: center; gap: 6px;
  }
  .section-title::after {
    content:''; flex:1; height:1px; background:rgba(255,255,255,.06);
  }

  /* ── Error ── */
  .error-bar {
    background: rgba(248,113,113,.08); border: 1px solid rgba(248,113,113,.2);
    border-radius: 8px; padding: 9px 12px; margin-bottom: 10px;
    font-size: 11px; color: #f87171;
  }
`;

// ─── Sub-components ───────────────────────────────────────────────────────────

function WRBar({ value, color }: { value: number; color: string }) {
  return (
    <div className="bar-wrap">
      <div className="bar-fill" style={{ width: `${Math.min(value, 100)}%`, background: color }} />
    </div>
  );
}

function StatCard({ val, label, color }: { val: string; label: string; color: string }) {
  return (
    <div className="stat-card">
      <div className="stat-card-val" style={{ color }}>{val}</div>
      <div className="stat-card-lbl">{label}</div>
    </div>
  );
}

function SigRow({ sig, livePrice }: { sig: any; livePrice?: number }) {
  const isLong    = sig.type === "LONG";
  const st        = sig.status || "PENDING";
  const resolved  = ["WIN", "LOSS", "TP_HIT", "SL_HIT"].includes(st);
  const isWin     = st === "WIN" || st === "TP_HIT";
  const reasons   = typeof sig.reasons === "string" ? JSON.parse(sig.reasons) : (sig.reasons || []);
  const ind       = sig.indicators
    ? (typeof sig.indicators === "string" ? JSON.parse(sig.indicators) : sig.indicators)
    : {};
  const strat     = ind.strategy || sig.setup_type || "";
  const stratName = strat.replace(/_/g," ")
    .replace("RSI REVERSAL","RSI Reversal").replace("EMA PULLBACK","EMA Pullback")
    .replace("VOLUME SPIKE PUMP","Vol Spike").replace("PATTERN BULL FLAG","Bull Flag")
    .replace("BREAKOUT LONG","Breakout").replace("PUMP EXHAUSTION","Pump Ex.")
    .replace("MTF SHORT","MTF Short").split(" ").slice(0,2).join(" ");

  const entry       = sig.entry        || 0;
  const sl          = sig.stop_loss    ?? sig.stopLoss    ?? 0;
  const tp          = sig.take_profit  ?? sig.takeProfit  ?? 0;
  const trailAct    = sig.trail_activate ?? 0;
  const closePrice  = sig.close_price  ?? 0;
  const rrAchieved  = sig.rr_achieved  ?? null;
  const rr          = sig.risk_reward  ?? sig.riskReward ?? 1.5;

  const span  = isLong ? tp - sl : sl - tp;
  const toBar = (p: number): number =>
    span > 0
      ? Math.min(Math.max((isLong ? (p - sl) : (sl - p)) / span * 100, 0), 100)
      : 50;

  const entryPct = toBar(entry);
  const trailPct = trailAct > 0 ? toBar(trailAct) : -1;

  const exitPrice  = closePrice > 0 ? closePrice : 0;
  const curLive    = !resolved && livePrice && livePrice > 0 ? livePrice : 0;
  const showCursor = resolved && exitPrice > 0;
  const showLive   = !resolved && curLive > 0;
  const curPct     = showCursor ? toBar(exitPrice) : (showLive ? toBar(curLive) : entryPct);

  const livePricePct  = showLive ? toBar(curLive) : entryPct;
  const liveInProfit  = isLong ? curLive > entry : curLive < entry;
  const liveMoveDir   = curLive > entry ? "▲" : curLive < entry ? "▼" : "─";
  const liveMoveColor = !showLive || curLive === entry
    ? "#94a3b8"
    : (liveInProfit ? "#34d399" : "#f87171");
  const livePctMove   = entry > 0 && curLive > 0
    ? (isLong ? (curLive - entry) / entry * 100 : (entry - curLive) / entry * 100)
    : 0;

  const slZoneW = entryPct;

  const slDistPct = entry > 0 && sl > 0 ? Math.abs(entry - sl) / entry * 100 : 0;
  const tpDistPct = entry > 0 && tp > 0 ? Math.abs(tp - entry) / entry * 100 : 0;
  const movePct   = exitPrice > 0 && entry > 0
    ? (isLong ? (exitPrice - entry) / entry * 100 : (entry - exitPrice) / entry * 100)
    : 0;

  return (
    <div className="sig-row">
      <div className="sig-top">
        <div className="sig-left">
          <div style={{ display: "flex", alignItems: "center", gap: 5, marginBottom: 3, flexWrap: "wrap" }}>
            <span className="sig-pair">{sig.pair.replace("USDT", "")}</span>
            <span className={`badge badge-${isLong ? "long" : "short"}`}>{sig.type}</span>
            <span className={`badge badge-${sig.tier === "GOLDEN" ? "golden" : "silver"}`}>{sig.tier}</span>
            <span style={{ fontSize: 10, color: "#475569" }}>{sig.timeframe}</span>
            {stratName && (
              <span style={{ fontSize: 10, color: "#334155", background: "rgba(255,255,255,.04)", borderRadius: 4, padding: "1px 5px" }}>
                {stratName}
              </span>
            )}
          </div>
          <div className="sig-meta">
            Entry {fmt(entry)} · SL {fmt(sl)} · TP {fmt(tp)}
            &nbsp;·&nbsp;{sig.confidence}% conf
            &nbsp;·&nbsp;{timeAgo(sig.timestamp)}
          </div>
        </div>

        <div className="sig-right" style={{ marginLeft: 10 }}>
          {resolved ? (
            <>
              <span className={`badge badge-${isWin ? "win" : "loss"}`}>
                {isWin ? "✅ Win" : "❌ Loss"}
              </span>
              {rrAchieved != null && (
                <div style={{ fontSize: 12, fontWeight: 800, marginTop: 3, color: rrAchieved >= 0 ? "#34d399" : "#f87171" }}>
                  {rrAchieved >= 0 ? "+" : ""}{Math.min(Math.abs(rrAchieved), 9.9).toFixed(2)}R
                </div>
              )}
            </>
          ) : (
            <>
              <span className="badge badge-open">Open</span>
              <div style={{ fontSize: 10, color: "#475569", marginTop: 3 }}>RR 1:{rr}</div>
              <button
                onClick={(e) => {
                  e.stopPropagation();
                  const tfMap: Record<string,string> = { '15m':'15','30m':'30','1h':'60','2h':'120','4h':'240','6h':'360','1d':'D' };
                  const tvTf   = tfMap[sig.timeframe] || '60';
                  const symbol = `BINANCE:${sig.pair}`;
                  const entryP = sig.entry || 0;
                  const slP    = sig.stop_loss ?? sig.stopLoss ?? 0;
                  const tpP    = sig.take_profit ?? sig.takeProfit ?? 0;
                  const cspParams = new URLSearchParams({
                    'csp_pair':  sig.pair,
                    'csp_type':  sig.type,
                    'csp_tf':    sig.timeframe,
                    'csp_entry': String(entryP),
                    'csp_sl':    String(slP),
                    'csp_tp':    String(tpP),
                    'csp_rr':    String(sig.riskReward ?? 0),
                  });
                  const trailP = (sig as any).trailActivate ?? (sig as any).trail_activate;
                  if (trailP && trailP > 0) cspParams.set('csp_trail', String(trailP));
                  const tvUrl = `https://www.tradingview.com/chart/?symbol=${encodeURIComponent(symbol)}&interval=${tvTf}&${cspParams.toString()}`;
                  browser.tabs.create({ url: tvUrl });
                }}
                style={{
                  marginTop: 5,
                  padding: '3px 8px',
                  fontSize: 10,
                  fontWeight: 700,
                  borderRadius: 6,
                  border: '1px solid rgba(139,92,246,0.4)',
                  background: 'rgba(139,92,246,0.12)',
                  color: '#a78bfa',
                  cursor: 'pointer',
                  display: 'flex',
                  alignItems: 'center',
                  gap: 3,
                  whiteSpace: 'nowrap',
                }}
                title={`Open ${sig.pair} ${sig.timeframe} on TradingView`}
              >
                📈 TradingView
              </button>
              <div style={{ marginTop: 3, fontSize: 9, color: "#475569", lineHeight: 1.5 }}>
                <span style={{ color: "#63b3ed" }}>E</span> {fmt(sig.entry)} &nbsp;
                <span style={{ color: "#f87171" }}>SL</span> {fmt(sig.stop_loss ?? sig.stopLoss)} &nbsp;
                <span style={{ color: "#34d399" }}>TP</span> {fmt(sig.take_profit ?? sig.takeProfit)}
              </div>
            </>
          )}
        </div>
      </div>

      {/* Trade Progress Bar */}
      <div className="trade-bar-wrap">
        <div className="trade-bar-labels">
          <span style={{ color: "#f87171" }}>SL {fmt(sl)}</span>
          <span style={{ color: "#94a3b8" }}>Entry {fmt(entry)}</span>
          {trailAct > 0 && trailPct > entryPct + 2 && (
            <span style={{ color: "#fbbf24" }}>Trail {fmt(trailAct)}</span>
          )}
          <span style={{ color: "#34d399" }}>TP {fmt(tp)}</span>
        </div>

        <div className="trade-bar-track" style={{ overflow: "hidden", position: "relative" }}>
          <div className="trade-bar-sl" style={{ left: 0, width: `${slZoneW}%` }} />

          {resolved && isWin && (
            <div style={{
              position: "absolute", top: 0, height: "100%",
              left: `${entryPct}%`, width: `${100 - entryPct}%`,
              background: "rgba(52,211,153,.40)", borderRadius: "0 4px 4px 0"
            }} />
          )}

          {trailPct > 0 && trailPct < 98 && (
            <div className="trade-bar-trail" style={{ left: `${trailPct}%` }} />
          )}

          <div style={{
            position: "absolute", left: `${entryPct}%`, top: 0,
            width: 2, height: "100%",
            background: "rgba(255,255,255,.6)", transform: "translateX(-1px)",
            zIndex: 5,
          }} />

          <div className="trade-bar-tp" />

          {showCursor && !isWin && (
            <div style={{
              position: "absolute",
              left: `${Math.min(Math.max(curPct, 1), 99)}%`,
              top: "50%", transform: "translate(-50%, -50%)",
              width: 12, height: 12,
              borderRadius: "50%",
              background: "#f87171",
              border: "2px solid #0a0e17",
              boxShadow: "0 0 6px #f8717188",
              zIndex: 10,
            }} />
          )}

          {!resolved && (
            <div style={{
              position: "absolute",
              left: `${Math.min(Math.max(showLive ? livePricePct : entryPct, 2), 98)}%`,
              top: "50%",
              transform: "translate(-50%, -50%) rotate(45deg)",
              width: 11, height: 11,
              background: showLive ? liveMoveColor : "#63b3ed",
              border: "2px solid #0a0e17",
              boxShadow: `0 0 8px ${showLive ? liveMoveColor : "#63b3ed"}99`,
              animation: "pulse 1.8s ease-in-out infinite",
              zIndex: 10,
              transition: "left 0.4s ease",
            }} />
          )}
          {!resolved && showLive && (
            <div style={{
              position: "absolute",
              left: `${Math.min(Math.max(livePricePct, 5), 92)}%`,
              top: -18,
              transform: "translateX(-50%)",
              fontSize: 9,
              fontWeight: 800,
              color: liveMoveColor,
              background: "#0a0e17",
              padding: "1px 4px",
              borderRadius: 3,
              border: `1px solid ${liveMoveColor}44`,
              whiteSpace: "nowrap",
              zIndex: 11,
            }}>
              {liveMoveDir} {fmt(curLive)}
            </div>
          )}
        </div>

        <div className="trade-stats">
          <div className="trade-stat">
            <span className="trade-stat-val" style={{ color: "#f87171" }}>-{slDistPct.toFixed(1)}%</span>
            <span className="trade-stat-lbl">SL</span>
          </div>
          <div className="trade-stat">
            <span className="trade-stat-val" style={{ color: "#94a3b8" }}>{fmt(entry)}</span>
            <span className="trade-stat-lbl">Entry</span>
          </div>
          {resolved && (
            <div className="trade-stat">
              <span className="trade-stat-val" style={{ color: movePct >= 0 ? "#34d399" : "#f87171" }}>
                {movePct >= 0 ? "+" : ""}{movePct.toFixed(2)}%
              </span>
              <span className="trade-stat-lbl">Move</span>
            </div>
          )}
          {!resolved && showLive && (
            <div className="trade-stat">
              <span className="trade-stat-val" style={{ color: liveMoveColor }}>
                {livePctMove >= 0 ? "+" : ""}{livePctMove.toFixed(2)}%
              </span>
              <span className="trade-stat-lbl">Live</span>
            </div>
          )}
          <div className="trade-stat">
            <span className="trade-stat-val" style={{ color: "#34d399" }}>+{tpDistPct.toFixed(1)}%</span>
            <span className="trade-stat-lbl">TP</span>
          </div>
          <div className="trade-stat" style={{ flex: 2, background: resolved
            ? (isWin ? "rgba(52,211,153,.08)" : "rgba(248,113,113,.08)")
            : "rgba(99,179,237,.06)" }}>
            <span className="trade-stat-val" style={{
              color: rrAchieved != null
                ? (rrAchieved >= 0 ? "#34d399" : "#f87171")
                : "#63b3ed",
              fontSize: 14
            }}>
              {rrAchieved != null
                ? `${rrAchieved >= 0 ? "+" : ""}${Math.abs(rrAchieved).toFixed(2)}R`
                : `1:${rr}`}
            </span>
            <span className="trade-stat-lbl">
              {resolved ? (isWin ? "✅ WIN" : "❌ LOSS") : "⏳ OPEN"}
            </span>
          </div>
        </div>
      </div>
    </div>
  );
}

// ─── Main Page ────────────────────────────────────────────────────────────────
type BreakdownTab = 'strategy' | 'timeframe';

export default function PerformancePage() {
  const [perf, setPerf]         = useState<any>(null);
  const [demoData, setDemoData] = useState<any>(null);
  const [loading, setLoading]   = useState(true);
  const [error,   setError]     = useState("");
  const [updated, setUpdated]   = useState(0);
  const [livePrices, setLivePrices] = useState<Record<string, number>>({});
  const [breakdownTab, setBreakdownTab] = useState<BreakdownTab>('strategy');

  const loadDemo = useCallback(async () => {
    try {
      const d = await apiFetch("/live-account");
      setDemoData(d);
    } catch { /* ignore */ }
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [perfData] = await Promise.allSettled([
        apiFetch("/performance"),
      ]);
      if (perfData.status === "fulfilled") setPerf(perfData.value);
      setUpdated(Date.now());
    } catch (e: any) {
      setError("Engine offline — start crypto-signal-engine on port 8732");
    }
    setLoading(false);
    loadDemo();
  }, [loadDemo]);

  useEffect(() => { load(); }, [load]);
  useEffect(() => { const t = setInterval(load, 30_000); return () => clearInterval(t); }, [load]);

  // Live price feed for pending signals (every 5s)
  const fetchLivePrices = useCallback(async () => {
    const signals = perf?.recent || [];
    const pendingPairs = [...new Set(
      signals
        .filter((s: any) => !["WIN","LOSS","TP_HIT","SL_HIT"].includes(s.status || ""))
        .map((s: any) => s.pair as string)
    )];
    if (pendingPairs.length === 0) return;
    try {
      const r = await fetch(
        `${API}/prices?pairs=${pendingPairs.join(",")}`,
        { signal: AbortSignal.timeout(4000) }
      );
      if (r.ok) {
        const data = await r.json();
        setLivePrices(prev => ({ ...prev, ...data }));
      }
    } catch { /* best-effort */ }
  }, [perf]);

  useEffect(() => {
    fetchLivePrices();
    const t = setInterval(fetchLivePrices, 5_000);
    return () => clearInterval(t);
  }, [fetchLivePrices]);

  // ── Section 1: Stats — use API values which apply _passes_current_rules
  // (gates + ML filter). perf.win_rate = 77.8% = 35W/10L from 45 signals.
  // Do NOT recompute from recent[] — ml_passed is 1 on all recent signals
  // so filtering by it gives 57% (all resolved), not the gated 77.8%.
  const wrPct       = perf?.win_rate      ?? 0;
  const wrColor     = wrPct >= 70 ? "#34d399" : wrPct >= 55 ? "#fbbf24" : "#f87171";
  const totalR      = perf?.total_r       ?? 0;
  const avgRRWin    = perf?.avg_rr_win    ?? 0;
  const profitFactor= perf?.profit_factor ?? 0;

  // Win/loss/pending counts also from API
  const winsCount    = perf?.wins    ?? 0;
  const lossesCount  = perf?.losses  ?? 0;
  const pendingCount = perf?.pending ?? 0;

  // Signal list: all recent signals, split into pending / closed for display
  const allSigs = (perf?.recent || []);
  const closedStatuses = ["WIN","LOSS","TP_HIT","SL_HIT","EXPIRED"];
  const pendingSigs = allSigs
    .filter((s: any) => s.status === "PENDING")
    .sort((a: any, b: any) => b.timestamp - a.timestamp);
  const closedSigs  = allSigs
    .filter((s: any) => ["WIN","LOSS","TP_HIT","SL_HIT"].includes(s.status || ""))
    .sort((a: any, b: any) => b.timestamp - a.timestamp);

  return (
    <>
      <style>{CSS}</style>
      <div className="root">
        <div className="container">
          {/* Header */}
          <div className="header">
            <div className="header-left">
              <div className="logo">📊</div>
              <div>
                <div className="header-title">Performance</div>
                <div className="header-sub">{updated > 0 ? `Updated ${timeAgo(updated)}` : "Loading…"}</div>
              </div>
            </div>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <span className="live-dot">LIVE</span>
              <button className="refresh-btn" onClick={load} disabled={loading}>
                {loading ? <span className="spinner" /> : "↻"}
              </button>
            </div>
          </div>

          <div className="content">
            {error && <div className="error-bar">⚠️ {error}</div>}

            {/* ══════════════ Section 1: Stats bar (ML-passed only) ══════════════ */}
            <div className="stats-grid" style={{ gridTemplateColumns: "repeat(4,1fr)" }}>
              <StatCard
                val={(winsCount + lossesCount) > 0 ? `${wrPct.toFixed(0)}%` : "—"}
                label="Win Rate"
                color={wrColor}
              />
              <StatCard
                val={`${totalR >= 0 ? "+" : ""}${totalR.toFixed(1)}R`}
                label="Total R"
                color={totalR >= 0 ? "#34d399" : "#f87171"}
              />
              <StatCard
                val={avgRRWin > 0 ? `+${avgRRWin.toFixed(2)}R` : "—"}
                label="Avg RR Win"
                color="#34d399"
              />
              <StatCard
                val={profitFactor > 0 ? profitFactor.toFixed(2) : "—"}
                label="Profit Factor"
                color={profitFactor >= 1.5 ? "#34d399" : profitFactor >= 1 ? "#fbbf24" : "#f87171"}
              />
            </div>
            <div className="stats-grid" style={{ gridTemplateColumns: "repeat(3,1fr)" }}>
              <StatCard val={String(winsCount)}    label="Wins"    color="#34d399" />
              <StatCard val={String(lossesCount)}  label="Losses"  color="#f87171" />
              <StatCard val={String(pendingCount)} label="Pending" color="#63b3ed" />
            </div>

            {/* ══════════════ Section 2: Signal list (ML-passed only) ══════════════ */}
            <div className="summary-card">
              {pendingSigs.length === 0 && closedSigs.length === 0 ? (
                <div className="empty">
                  <div className="empty-icon">📭</div>
                  <div className="empty-txt">No ML-approved signals yet</div>
                </div>
              ) : (
                <>
                  {pendingSigs.length > 0 && (
                    <>
                      <div className="section-title">⏳ Pending ({pendingSigs.length})</div>
                      {pendingSigs.map((s: any) => (
                        <SigRow key={s.id} sig={s} livePrice={livePrices[s.pair]} />
                      ))}
                    </>
                  )}
                  {closedSigs.length > 0 && (
                    <>
                      <div className="section-title">✅ Closed ({closedSigs.length})</div>
                      {closedSigs.map((s: any) => (
                        <SigRow key={s.id} sig={s} livePrice={livePrices[s.pair]} />
                      ))}
                    </>
                  )}
                </>
              )}
            </div>

            {/* ══════════════ Section 3: Demo account ══════════════ */}
            {demoData ? (
              <div className="summary-card">
                <div className="summary-card-title">
                  <span>🎮 Demo Account</span>
                  <button
                    onClick={async () => {
                      try {
                        await fetch(`${API}/reset-demo`, { method: "POST" });
                        await loadDemo();
                      } catch { /* ignore */ }
                    }}
                    style={{
                      background: "rgba(248,113,113,.1)", border: "1px solid rgba(248,113,113,.3)",
                      borderRadius: 6, padding: "3px 10px", color: "#f87171",
                      fontSize: 10, fontWeight: 700, cursor: "pointer",
                    }}
                  >
                    ↻ Reset Demo
                  </button>
                </div>
                <div className="demo-header">
                  {[
                    { label: "Balance",   val: `$${(demoData.balance ?? 0).toFixed(2)}`,       color: "#63b3ed" },
                    { label: "Total P&L", val: `${(demoData.total_pnl ?? 0) >= 0 ? "+" : ""}$${(demoData.total_pnl ?? 0).toFixed(2)}`, color: (demoData.total_pnl ?? 0) >= 0 ? "#34d399" : "#f87171" },
                    { label: "Win Rate",  val: `${(demoData.win_rate ?? 0).toFixed(0)}%`,       color: (demoData.win_rate ?? 0) >= 50 ? "#34d399" : "#fbbf24" },
                    { label: "Record",    val: `${demoData.wins ?? 0}W / ${demoData.losses ?? 0}L`, color: "#e2e8f0" },
                    { label: "Open",      val: String(demoData.open_count ?? 0),                color: "#63b3ed" },
                  ].map(({ label, val, color }) => (
                    <div key={label} className="demo-metric">
                      <div className="demo-metric-val" style={{ color }}>{val}</div>
                      <div className="demo-metric-lbl">{label}</div>
                    </div>
                  ))}
                </div>
              </div>
            ) : (
              <div />
            )}

            {/* ══════════════ Session Gate — blocked/best hours ══════════════ */}
            {perf?.session_gate && (() => {
              const sg = perf.session_gate;
              const nowPKT = (new Date().getUTCHours() + 5) % 24;
              const isBlocked = sg.blocked_hours?.includes(nowPKT);
              const isBest    = sg.best_hours?.includes(nowPKT);
              const isWorst   = sg.worst_hours?.includes(nowPKT);
              const statusColor = isWorst ? '#f87171' : isBlocked ? '#f59e0b' : isBest ? '#34d399' : '#63b3ed';
              const statusText  = isWorst ? '🔴 WORST HOUR' : isBlocked ? '🟡 BLOCKED' : isBest ? '🟢 BEST HOUR' : '🟢 ACTIVE';
              return (
                <div className="summary-card" style={{ borderColor: `${statusColor}44`, marginBottom: 10 }}>
                  <div className="summary-card-title">
                    <span>⏰ Session Gate (PKT)</span>
                    <span style={{ color: statusColor, fontWeight: 800, fontSize: 11 }}>{statusText} — {String(nowPKT).padStart(2,'0')}:xx PKT</span>
                  </div>
                  {/* Current status banner */}
                  <div style={{ padding: '8px 10px', borderRadius: 8, marginBottom: 10,
                    background: isBlocked ? 'rgba(248,113,113,.08)' : 'rgba(52,211,153,.06)',
                    border: `1px solid ${isBlocked ? 'rgba(248,113,113,.25)' : 'rgba(52,211,153,.25)'}` }}>
                    <div style={{ fontSize: 11, color: isBlocked ? '#f87171' : '#34d399', fontWeight: 700 }}>
                      {isBlocked
                        ? `❌ Signals blocked now — engine will fire again at ${sg.open_pkt}:00 AM PKT`
                        : `✅ Active window — signals can fire until ${sg.close_pkt}:00 PKT (8:00 PM)`}
                    </div>
                    <div style={{ fontSize: 10, color: '#64748b', marginTop: 3 }}>
                      Best: 10:00 AM – 3:00 PM PKT · Worst: 10:00 PM – 3:00 AM PKT (overnight / US close)
                    </div>
                  </div>
                  {/* Hour grid — PKT hours */}
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 3 }}>
                    {Array.from({length:24},(_,h) => {
                      const isB = sg.blocked_hours?.includes(h);
                      const isGood = sg.best_hours?.includes(h);
                      const isBad  = sg.worst_hours?.includes(h);
                      const isCur  = h === nowPKT;
                      const wr     = sg.wr_by_hour?.[String(h).padStart(2,'0')];
                      const ampm = h < 12 ? 'AM' : 'PM';
                      const h12 = h % 12 === 0 ? 12 : h % 12;
                      return (
                        <div key={h} title={wr ? `${h12}:00 ${ampm} PKT — WR ${wr}` : `${h12}:00 ${ampm} PKT — ${isB ? 'BLOCKED' : 'active'}`}
                          style={{
                            width: 30, height: 30, borderRadius: 6, display:'flex', flexDirection:'column',
                            alignItems:'center', justifyContent:'center',
                            background: isBad ? 'rgba(248,113,113,.25)' : isGood ? 'rgba(52,211,153,.2)' : isB ? 'rgba(255,255,255,.04)' : 'rgba(99,179,237,.1)',
                            border: isCur ? '2px solid #fff' : `1px solid ${isBad?'rgba(248,113,113,.4)':isGood?'rgba(52,211,153,.4)':isB?'rgba(255,255,255,.08)':'rgba(99,179,237,.2)'}`,
                            opacity: isB && !isCur ? 0.5 : 1,
                          }}>
                          <span style={{ fontSize: 8, fontWeight: 700, color: isBad?'#f87171':isGood?'#34d399':isB?'#475569':'#63b3ed' }}>
                            {String(h12).padStart(2,'0')}{ampm[0]}
                          </span>
                          {wr && <span style={{ fontSize: 7, color: parseInt(wr)>=70?'#34d399':parseInt(wr)>=50?'#fbbf24':'#f87171' }}>{wr}</span>}
                        </div>
                      );
                    })}
                  </div>
                  <div style={{ display:'flex', gap:12, marginTop: 8, fontSize: 10, color: '#475569' }}>
                    <span><span style={{color:'#34d399'}}>■</span> Best hours</span>
                    <span><span style={{color:'#f87171'}}>■</span> Worst hours</span>
                    <span><span style={{color:'#475569'}}>■</span> Blocked</span>
                    <span><span style={{color:'#63b3ed'}}>■</span> Active</span>
                    <span style={{marginLeft:'auto'}}>Border = current hour (PKT)</span>
                  </div>
                </div>
              );
            })()}

            {/* ══════════════ Section 4: Breakdown tabs ══════════════ */}
            <div className="summary-card">
              <div className="tabs" style={{ padding: "0 0 10px", borderBottom: "1px solid rgba(255,255,255,.06)", marginBottom: 12 }}>
                <button
                  className={`tab ${breakdownTab === "strategy" ? "active" : ""}`}
                  onClick={() => setBreakdownTab("strategy")}
                >
                  📊 By Strategy
                </button>
                <button
                  className={`tab ${breakdownTab === "timeframe" ? "active" : ""}`}
                  onClick={() => setBreakdownTab("timeframe")}
                >
                  ⏱ By Timeframe
                </button>
              </div>

              {breakdownTab === "strategy" && (
                <>
                  {(perf?.by_strategy || []).length === 0 ? (
                    <div className="empty"><div className="empty-txt">No strategy data</div></div>
                  ) : (perf.by_strategy as any[]).map((s: any) => {
                    const wr = s.win_rate ?? 0;
                    const c  = wr >= 85 ? "#34d399" : wr >= 70 ? "#fbbf24" : "#f87171";
                    return (
                      <div key={s.label} style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 8 }}>
                        <div style={{ width: 130, fontSize: 11, color: "#94a3b8", fontWeight: 600, flexShrink: 0 }}>
                          {s.label}
                        </div>
                        <WRBar value={wr} color={c} />
                        <div style={{ fontSize: 12, fontWeight: 800, color: c, width: 48, textAlign: "right" }}>{wr.toFixed(0)}%</div>
                        <div style={{ fontSize: 10, color: "#64748b", width: 50, textAlign: "right" }}>{s.wins}W/{s.losses}L</div>
                      </div>
                    );
                  })}
                </>
              )}

              {breakdownTab === "timeframe" && (
                <>
                  {(perf?.by_timeframe || []).length === 0 ? (
                    <div className="empty"><div className="empty-txt">No timeframe data</div></div>
                  ) : (perf.by_timeframe as any[]).map((s: any) => {
                    const wr = s.win_rate ?? 0;
                    const c  = wr >= 85 ? "#34d399" : wr >= 70 ? "#fbbf24" : "#f87171";
                    return (
                      <div key={s.label} style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 8 }}>
                        <div style={{ width: 130, fontSize: 11, color: "#94a3b8", fontWeight: 600, flexShrink: 0 }}>
                          {s.label}
                        </div>
                        <WRBar value={wr} color={c} />
                        <div style={{ fontSize: 12, fontWeight: 800, color: c, width: 48, textAlign: "right" }}>{wr.toFixed(0)}%</div>
                        <div style={{ fontSize: 10, color: "#64748b", width: 50, textAlign: "right" }}>{s.wins}W/{s.losses}L</div>
                      </div>
                    );
                  })}
                </>
              )}
            </div>

          </div>
        </div>
      </div>
    </>
  );
}
