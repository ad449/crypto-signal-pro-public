import React, { useState, useEffect, useCallback } from "react";
import browser from 'webextension-polyfill';
import { useConfig } from '../../shared/useConfig';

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
  if (s < 60)   return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400)return `${Math.floor(s / 3600)}h ago`;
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
  .badge-blocked { background: rgba(248,113,113,.1);  color: #f87171; }
  .badge-passed  { background: rgba(52,211,153,.1);   color: #34d399; }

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

  /* ── Position row ── */
  .pos-row {
    display: flex; align-items: center; justify-content: space-between;
    padding: 9px 0; border-bottom: 1px solid rgba(255,255,255,.05);
  }
  .pos-row:last-child { border-bottom: none; }
  .pos-sym  { font-size: 13px; font-weight: 800; }
  .pos-info { font-size: 10px; color: #64748b; margin-top: 2px; }
  .pos-pnl  { font-size: 14px; font-weight: 900; }

  /* ── ML comparison ── */
  .compare-row { display: flex; gap: 10px; margin-bottom: 10px; }
  .compare-col { flex: 1; }
  .ml-block-row {
    display: flex; align-items: center; gap: 8px;
    padding: 8px 10px; border-radius: 8px;
    background: rgba(255,255,255,.03); margin-bottom: 4px;
  }
  .ml-score-bar { flex: 1; height: 4px; background: rgba(255,255,255,.08); border-radius: 2px; overflow: hidden; }
  .ml-score-fill { height: 100%; border-radius: 2px; }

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

  /* ── WR ring ── */
  .wr-ring { position:relative; display:inline-flex; align-items:center; justify-content:center; }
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

function SigRow({ sig, showML, livePrice }: { sig: any; showML?: boolean; livePrice?: number }) {
  const isLong    = sig.type === "LONG";
  const st        = sig.status || "PENDING";
  const resolved  = ["WIN", "LOSS", "TP_HIT", "SL_HIT"].includes(st);
  const isWin     = st === "WIN" || st === "TP_HIT";
  const isPending = !resolved;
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

  // ── Trade progress bar math (clean rewrite) ──────────────────────────────
  const entry       = sig.entry        || 0;
  const sl          = sig.stop_loss    ?? sig.stopLoss    ?? 0;
  const tp          = sig.take_profit  ?? sig.takeProfit  ?? 0;
  const trailAct    = sig.trail_activate ?? 0;
  const closePrice  = sig.close_price  ?? 0;
  const rrAchieved  = sig.rr_achieved  ?? null;
  const rr          = sig.risk_reward  ?? sig.riskReward ?? 1.5;

  // Both directions normalise the bar so LEFT = SL side, RIGHT = TP side.
  // LONG:  prices rise  left→right (SL < entry < TP)  — SL pinned at 0%
  // SHORT: prices fall  left→right (SL > entry > TP) — SL pinned at 0%
  // So for a SHORT, price going UP (toward SL) always moves the bar LEFT.
  const span  = isLong ? tp - sl : sl - tp;
  const toBar = (p: number): number =>
    span > 0
      ? Math.min(Math.max((isLong ? (p - sl) : (sl - p)) / span * 100, 0), 100)
      : 50;

  const entryPct = toBar(entry);    // where entry sits on bar (always same side)
  const trailPct = trailAct > 0 ? toBar(trailAct) : -1;

  // Current/exit price
  const exitPrice  = closePrice > 0 ? closePrice : 0;
  // For resolved: use actual close price. For pending: use live price from /prices endpoint
  const curLive    = !resolved && livePrice && livePrice > 0 ? livePrice : 0;
  const showCursor = resolved && exitPrice > 0;
  const showLive   = !resolved && curLive > 0;
  const curPct     = showCursor ? toBar(exitPrice) : (showLive ? toBar(curLive) : entryPct);

  // Current live price label for pending
  const livePricePct  = showLive ? toBar(curLive) : entryPct;
  // Arrow shows raw price direction; colour shows P&L direction (shorts profit when price falls)
  const liveInProfit  = isLong ? curLive > entry : curLive < entry;
  const liveMoveDir   = curLive > entry ? "▲" : curLive < entry ? "▼" : "─";
  const liveMoveColor = !showLive || curLive === entry
    ? "#94a3b8"
    : (liveInProfit ? "#34d399" : "#f87171");
  const livePctMove   = entry > 0 && curLive > 0
    ? (isLong ? (curLive - entry) / entry * 100 : (entry - curLive) / entry * 100)
    : 0;

  // SL danger zone — from left edge (0%) to entry
  const slZoneW = entryPct;   // always = entry position (SL is at 0% by definition)

  // Fill: WIN = full green from entry to TP, LOSS = no fill (red SL zone handles it)
  // Pending = no fill

  // % distances for the stat chips
  const slDistPct = entry > 0 && sl > 0 ? Math.abs(entry - sl) / entry * 100 : 0;
  const tpDistPct = entry > 0 && tp > 0 ? Math.abs(tp - entry) / entry * 100 : 0;
  const movePct   = exitPrice > 0 && entry > 0
    ? (isLong ? (exitPrice - entry) / entry * 100 : (entry - exitPrice) / entry * 100)
    : 0;

  return (
    <div className="sig-row">
      {/* Top row: pair info + outcome badge */}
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
          {showML && (
            <div style={{ display: "flex", alignItems: "center", gap: 6, marginTop: 4 }}>
              {sig._noml ? (
                <span className="badge" style={{ background: "rgba(167,139,250,.12)", color: "#a78bfa" }}>⚡ NO ML</span>
              ) : sig.ml_blocked ? (
                <span className="badge badge-blocked">🚫 ML BLOCKED</span>
              ) : (
                <span className="badge badge-passed">✅ ML PASSED</span>
              )}
              {!sig._noml && sig.ml_score != null && (
                <div style={{ display: "flex", alignItems: "center", gap: 4, flex: 1 }}>
                  <div className="ml-score-bar">
                    <div className="ml-score-fill" style={{
                      width: `${sig.ml_score * 100}%`,
                      background: mlColor(sig.ml_score)
                    }} />
                  </div>
                  <span style={{ fontSize: 10, color: "#475569", flexShrink: 0 }}>{sig.ml_score?.toFixed(3)}</span>
                </div>
              )}
            </div>
          )}
        </div>

        {/* Outcome badge + R */}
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
                  // TradingView URL — symbol format: BINANCE:APEUSDT
                  // Timeframe map: 15m→15, 1h→60, 4h→240, 6h→360
                  const tfMap: Record<string,string> = { '15m':'15','30m':'30','1h':'60','2h':'120','4h':'240','6h':'360','1d':'D' };
                  const tvTf   = tfMap[sig.timeframe] || '60';
                  const symbol = `BINANCE:${sig.pair}`;
                  const entryP = sig.entry || 0;
                  const slP    = sig.stop_loss ?? sig.stopLoss ?? 0;
                  const tpP    = sig.take_profit ?? sig.takeProfit ?? 0;
                  // Pass the signal's levels via csp_* URL params. The content
                  // script (src/content/index.ts) reads them on page load and
                  // draws Entry/SL/TP on the chart via Pine Script injection.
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
                title={`Open ${sig.pair} ${sig.timeframe} on TradingView — Entry: ${fmt(sig.entry)}  SL: ${fmt(sig.stop_loss ?? sig.stopLoss)}  TP: ${fmt(sig.take_profit ?? sig.takeProfit)}`}
              >
                📈 TradingView
              </button>
              {/* Our own chart button */}
              <button
                onClick={(e) => {
                  e.stopPropagation();
                  window.open('http://localhost:8732/chart', '_blank');
                }}
                style={{
                  marginTop: 5,
                  padding: '3px 8px',
                  fontSize: 10,
                  fontWeight: 700,
                  borderRadius: 6,
                  border: '1px solid rgba(52,211,153,0.4)',
                  background: 'rgba(52,211,153,0.12)',
                  color: '#34d399',
                  cursor: 'pointer',
                  display: 'flex',
                  alignItems: 'center',
                  gap: 3,
                  whiteSpace: 'nowrap',
                }}
                title="Open our Signal Chart with entry/SL/TP lines"
              >
                📊 Signal Chart
              </button>
              {/* Entry/SL/TP quick reference under the button */}
              <div style={{ marginTop: 3, fontSize: 9, color: "#475569", lineHeight: 1.5 }}>
                <span style={{ color: "#63b3ed" }}>E</span> {fmt(sig.entry)} &nbsp;
                <span style={{ color: "#f87171" }}>SL</span> {fmt(sig.stop_loss ?? sig.stopLoss)} &nbsp;
                <span style={{ color: "#34d399" }}>TP</span> {fmt(sig.take_profit ?? sig.takeProfit)}
              </div>
            </>
          )}
        </div>
      </div>

      {/* ── Trade Progress Bar ─────────────────────────────────────── */}
      <div className="trade-bar-wrap">
        {/* Price labels: SL — Entry — [Trail] — TP */}
        <div className="trade-bar-labels">
          <span style={{ color: "#f87171" }}>SL {fmt(sl)}</span>
          <span style={{ color: "#94a3b8" }}>Entry {fmt(entry)}</span>
          {trailAct > 0 && trailPct > entryPct + 2 && (
            <span style={{ color: "#fbbf24" }}>Trail {fmt(trailAct)}</span>
          )}
          <span style={{ color: "#34d399" }}>TP {fmt(tp)}</span>
        </div>

        {/* Bar track */}
        <div className="trade-bar-track" style={{ overflow: "hidden", position: "relative" }}>
          {/* SL danger zone: left edge → entry */}
          <div className="trade-bar-sl" style={{ left: 0, width: `${slZoneW}%` }} />

          {/* Win fill: entry → TP full green for WIN */}
          {resolved && isWin && (
            <div style={{
              position: "absolute", top: 0, height: "100%",
              left: `${entryPct}%`, width: `${100 - entryPct}%`,
              background: "rgba(52,211,153,.40)", borderRadius: "0 4px 4px 0"
            }} />
          )}

          {/* Trail activate marker */}
          {trailPct > 0 && trailPct < 98 && (
            <div className="trade-bar-trail" style={{ left: `${trailPct}%` }} />
          )}

          {/* Entry marker — vertical line */}
          <div style={{
            position: "absolute", left: `${entryPct}%`, top: 0,
            width: 2, height: "100%",
            background: "rgba(255,255,255,.6)", transform: "translateX(-1px)",
            zIndex: 5,
          }} />

          {/* TP right-edge marker */}
          <div className="trade-bar-tp" />

          {/* Exit price cursor — only for LOSS (shows where SL was hit) */}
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

          {/* Pending: pulsing diamond cursor at LIVE price (or entry if no live price yet) */}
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
          {/* Live price label above diamond for pending */}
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

        {/* Stats chips */}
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
          {/* R achieved or RR target */}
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

// ─── Tabs ──────────────────────────────────────────────────────────────────────
type Tab = "overview" | "signals" | "ml" | "demo";

export default function PerformancePage() {
  const [tab, setTab]     = useState<Tab>("overview");
  const [perf, setPerf]   = useState<any>(null);
  const [acc,  setAcc]    = useState<any>(null);
  const [raw,  setRaw]    = useState<any[]>([]);
  const [aiStatus, setAiStatus] = useState<any>(null);
  const [loading, setLoading] = useState(true);
  const [error,   setError]   = useState("");
  const [updated, setUpdated] = useState(0);
  // Live prices for pending signals — updated every 5s
  const [livePrices, setLivePrices] = useState<Record<string, number>>({});

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [perfData, accData, rawData, aiData] = await Promise.allSettled([
        apiFetch("/performance"),
        apiFetch("/live-account"),
        apiFetch("/raw-signals?limit=100"),
        apiFetch("/ai-status"),
      ]);
      if (perfData.status === "fulfilled") setPerf(perfData.value);
      if (accData.status  === "fulfilled") setAcc(accData.value);
      if (rawData.status  === "fulfilled") setRaw(rawData.value.signals || []);
      if (aiData.status   === "fulfilled") setAiStatus(aiData.value);
      setUpdated(Date.now());
    } catch (e: any) {
      setError("Engine offline — start crypto-signal-engine on port 8732");
    }
    setLoading(false);
  }, []);

  useEffect(() => { load(); }, [load]);
  useEffect(() => { const t = setInterval(load, 30_000); return () => clearInterval(t); }, [load]);

  // ── Live price feed for pending signals (every 5s) ───────────────────────
  const fetchLivePrices = useCallback(async () => {
    const signals = perf?.recent || [];
    const pendingPairs = [...new Set(
      signals
        .filter((s: any) => !s.status || s.status === "PENDING")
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
    } catch { /* ignore — price fetch is best-effort */ }
  }, [perf]);

  useEffect(() => {
    fetchLivePrices();
    const t = setInterval(fetchLivePrices, 5_000);
    return () => clearInterval(t);
  }, [fetchLivePrices]);

  // ── Derived stats ────────────────────────────────────────────────────────────
  // Pull thresholds + strategy metadata from server — no hardcoding
  const { config, mlThreshold, mlColor, noMlStrategies } = useConfig();

  const mlSignals     = perf?.recent || [];
  const wins          = perf?.wins     ?? 0;
  const losses        = perf?.losses   ?? 0;
  const pending       = perf?.pending  ?? mlSignals.filter((s: any) => !s.status || s.status === "PENDING").length;
  const totalR        = perf?.total_r  ?? 0;
  const wr            = perf?.win_rate ?? 0;
  const wrColor       = wr >= 70 ? "#34d399" : wr >= 55 ? "#fbbf24" : "#f87171";
  const mlFilter      = perf?.ml_filter || {};
  const allSignals    = perf?.all_signals || {};
  const mlPassedSigs  = mlSignals.filter((s: any) => s.ml_passed !== false);
  const mlBlockedSigs = mlSignals.filter((s: any) => s.ml_passed === false);
  const blocked   = raw.filter((s: any) => s.ml_blocked === 1 || s.ml_blocked === true);
  const passed    = raw.filter((s: any) => !s.ml_blocked);
  const blockRate = mlFilter.block_rate ?? (raw.length > 0 ? Math.round(blocked.length / raw.length * 100) : 0);
  const mlGatedSignals = mlSignals.filter((s: any) => {
    const ind = s.indicators ? (typeof s.indicators === "string" ? JSON.parse(s.indicators) : s.indicators) : {};
    return !noMlStrategies.has(ind.strategy || "");
  });
  const noMlSignals = mlSignals.filter((s: any) => {
    const ind = s.indicators ? (typeof s.indicators === "string" ? JSON.parse(s.indicators) : s.indicators) : {};
    return noMlStrategies.has(ind.strategy || "");
  });

  const accStats  = acc?.stats || {};
  const positions = acc?.open_positions || [];
  const history   = acc?.trade_history  || [];

  // ── Render ────────────────────────────────────────────────────────────────────
  return (
    <>
      <style>{CSS}</style>
      <div className="root">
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

        {/* Tabs */}
        <div className="tabs">
          {([["overview","📊 Overview"], ["signals","✅ Signals"], ["ml","🤖 ML Filter"], ["demo","🎮 Demo"]] as [Tab,string][]).map(([t, label]) => (
            <button key={t} className={`tab ${tab === t ? "active" : ""}`} onClick={() => setTab(t)}>{label}</button>
          ))}
        </div>

        <div className="content">
          {error && <div className="error-bar">⚠️ {error}</div>}

          {/* ═══════════════════════════ OVERVIEW ═══════════════════════════ */}
          {tab === "overview" && (
            <>
              {/* ── Donut chart + signal counters ── */}
              <div className="summary-card" style={{ marginBottom: 10 }}>
                <div className="summary-card-title">
                  <span>Signal Overview <span style={{ fontSize: 9, color: "#64748b", fontWeight: 400 }}>ML≥{mlThreshold}</span></span>
                  <span style={{ color: "#63b3ed", fontSize: 11 }}>{wins + losses + pending} total</span>
                </div>

                <div style={{ display: "flex", alignItems: "center", gap: 16 }}>
                  {/* SVG Donut */}
                  <div style={{ flexShrink: 0 }}>
                    {(() => {
                      const total  = wins + losses + pending;
                      const r      = 38;
                      const cx     = 48;
                      const cy     = 48;
                      const circ   = 2 * Math.PI * r;
                      const wPct   = total > 0 ? wins    / total : 0;
                      const lPct   = total > 0 ? losses  / total : 0;
                      const pPct   = total > 0 ? pending / total : 0;
                      const wDash  = wPct * circ;
                      const lDash  = lPct * circ;
                      const pDash  = pPct * circ;
                      const wOff   = 0;
                      const lOff   = -(wDash);
                      const pOff   = -(wDash + lDash);
                      const empty  = total === 0;
                      return (
                        <svg width="96" height="96" viewBox="0 0 96 96">
                          {/* Track */}
                          <circle cx={cx} cy={cy} r={r} fill="none"
                            stroke="rgba(255,255,255,.07)" strokeWidth="10" />
                          {!empty && (<>
                            {/* Wins — green */}
                            <circle cx={cx} cy={cy} r={r} fill="none"
                              stroke="#34d399" strokeWidth="10"
                              strokeDasharray={`${wDash} ${circ - wDash}`}
                              strokeDashoffset={circ * 0.25 + wOff}
                              strokeLinecap="butt"
                              style={{ transition: "stroke-dasharray .6s ease" }}
                            />
                            {/* Losses — red */}
                            <circle cx={cx} cy={cy} r={r} fill="none"
                              stroke="#f87171" strokeWidth="10"
                              strokeDasharray={`${lDash} ${circ - lDash}`}
                              strokeDashoffset={circ * 0.25 + lOff}
                              strokeLinecap="butt"
                              style={{ transition: "stroke-dasharray .6s ease" }}
                            />
                            {/* Pending — blue */}
                            <circle cx={cx} cy={cy} r={r} fill="none"
                              stroke="#63b3ed" strokeWidth="10"
                              strokeDasharray={`${pDash} ${circ - pDash}`}
                              strokeDashoffset={circ * 0.25 + pOff}
                              strokeLinecap="butt"
                              style={{ transition: "stroke-dasharray .6s ease" }}
                            />
                          </>)}
                          {/* Centre text */}
                          <text x={cx} y={cy - 6} textAnchor="middle"
                            fill={empty ? "#475569" : wrColor}
                            fontSize="16" fontWeight="900" fontFamily="system-ui">
                            {empty ? "—" : `${wr.toFixed(0)}%`}
                          </text>
                          <text x={cx} y={cy + 10} textAnchor="middle"
                            fill="#475569" fontSize="8" fontFamily="system-ui">
                            WIN RATE
                          </text>
                        </svg>
                      );
                    })()}
                  </div>

                  {/* Counter columns */}
                  <div style={{ flex: 1, display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
                    {[
                      { label: "Wins",    val: wins,              color: "#34d399", icon: "✅" },
                      { label: "Losses",  val: losses,            color: "#f87171", icon: "❌" },
                      { label: "Pending", val: pending,           color: "#63b3ed", icon: "⏳" },
                      { label: "Total",   val: wins + losses + pending, color: "#e2e8f0", icon: "📊" },
                    ].map(({ label, val, color, icon }) => (
                      <div key={label} style={{
                        background: "rgba(255,255,255,.03)", borderRadius: 8,
                        padding: "8px 10px", border: "1px solid rgba(255,255,255,.05)"
                      }}>
                        <div style={{ fontSize: 9, color: "#475569", textTransform: "uppercase",
                          letterSpacing: ".5px", marginBottom: 4 }}>{icon} {label}</div>
                        <div style={{ fontSize: 22, fontWeight: 900, color, lineHeight: 1 }}>{val}</div>
                      </div>
                    ))}
                  </div>
                </div>

                {/* Net R + WR bar */}
                <div style={{ marginTop: 12, display: "flex", justifyContent: "space-between",
                  alignItems: "center", marginBottom: 6 }}>
                  <span style={{ fontSize: 11, color: "#64748b" }}>Progress to TP</span>
                  <span style={{ fontSize: 13, fontWeight: 800,
                    color: totalR >= 0 ? "#34d399" : "#f87171" }}>
                    {totalR >= 0 ? "+" : ""}{totalR.toFixed(2)}R net
                  </span>
                </div>
                <WRBar value={wr} color={wrColor} />
                <div style={{ display: "flex", justifyContent: "space-between",
                  marginTop: 6, fontSize: 10, color: "#475569" }}>
                  <span>0%</span>
                  <span style={{ color: wrColor, fontWeight: 700 }}>{wr.toFixed(1)}% win rate</span>
                  <span>100%</span>
                </div>
              </div>

              {/* KPI strip */}
              <div className="stats-grid">
                <StatCard val={`${wr.toFixed(0)}%`}       label="Win Rate"   color={wrColor} />
                <StatCard val={`${totalR >= 0 ? "+" : ""}${totalR.toFixed(1)}R`} label="Net R" color={totalR >= 0 ? "#34d399" : "#f87171"} />
                <StatCard val={`+${(perf?.avg_rr_win ?? 0).toFixed(2)}R`} label="Avg Win"  color="#34d399" />
                <StatCard val={`${wins + losses + pending}`} label="Signals" color="#63b3ed" />
              </div>

              {/* ── AI Watchdog panel ─────────────────────────────────────── */}
              {aiStatus?.regime && (() => {
                const regime   = aiStatus.regime as string;
                const regColor = regime === 'HEALTHY' ? '#3fb950' : regime === 'DANGER' ? '#f85149' : '#fbbf24';
                const regIcon  = regime === 'HEALTHY' ? '🟢' : regime === 'DANGER' ? '🔴' : '🟡';
                const allAlerts = [...(aiStatus.hard_alerts || []), ...(aiStatus.alerts || [])];
                return (
                  <div className="summary-card" style={{ borderColor: `${regColor}44` }}>
                    <div className="summary-card-title">
                      <span>🤖 AI Watchdog</span>
                      <span style={{ color: regColor, fontWeight: 800, fontSize: 12 }}>{regIcon} {regime}</span>
                      <span style={{ color: '#484f58', fontSize: 10, marginLeft: 'auto' }}>{aiStatus.ts}</span>
                    </div>
                    {aiStatus.summary && (
                      <div style={{ fontSize: 12, color: '#c9d1d9', marginBottom: 8, lineHeight: 1.5 }}>
                        {aiStatus.summary}
                      </div>
                    )}
                    {allAlerts.length > 0 && (
                      <div style={{ marginBottom: 8 }}>
                        {allAlerts.slice(0,4).map((a: string, i: number) => (
                          <div key={i} style={{ fontSize: 11, color: '#f87171', padding: '2px 0', display: 'flex', gap: 6 }}>
                            <span>⚠</span><span>{a}</span>
                          </div>
                        ))}
                      </div>
                    )}
                    {(aiStatus.recommendations || []).length > 0 && (
                      <div>
                        {(aiStatus.recommendations as string[]).slice(0,3).map((r, i) => (
                          <div key={i} style={{ fontSize: 11, color: '#58a6ff', padding: '2px 0', display: 'flex', gap: 6 }}>
                            <span style={{ color: '#484f58' }}>{i + 1}.</span><span>{r}</span>
                          </div>
                        ))}
                      </div>
                    )}
                    {aiStatus.notable && (
                      <div style={{ fontSize: 11, color: '#8b949e', marginTop: 6, fontStyle: 'italic' }}>
                        📌 {aiStatus.notable}
                      </div>
                    )}
                  </div>
                );
              })()}

              {/* ML summary */}
              {(mlFilter.blocked_total > 0 || allSignals.total > 0) && (
                <div className="summary-card">
                  <div className="summary-card-title"><span>ML Filter (≥{mlThreshold})</span></div>
                  <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 10 }}>
                    {[
                      { label: "All Signals",   val: allSignals.total ?? 0,         color: "#63b3ed" },
                      { label: "ML Blocked",     val: mlFilter.blocked_total ?? 0,   color: "#f87171" },
                      { label: "Losses Saved",   val: mlFilter.losses_saved ?? 0,    color: "#34d399" },
                    ].map(({ label, val, color }) => (
                      <div key={label} style={{ textAlign: "center", padding: "10px 6px", background: "rgba(255,255,255,.03)", borderRadius: 8 }}>
                        <div style={{ fontSize: 20, fontWeight: 900, color }}>{val}</div>
                        <div style={{ fontSize: 10, color: "#64748b", marginTop: 3 }}>{label}</div>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Demo snapshot */}
              {acc && (
                <div className="summary-card">
                  <div className="summary-card-title"><span>Demo Account</span>
                    <span style={{ color: acc.total_pnl >= 0 ? "#34d399" : "#f87171", fontSize: 12, fontWeight: 800 }}>
                      {acc.total_pnl >= 0 ? "+" : ""}${acc.total_pnl?.toFixed(2)} P&amp;L
                    </span>
                  </div>
                  <div className="demo-header">
                    {[
                      { label: "Balance",   val: `$${acc.balance?.toFixed(2)}`,         color: "#63b3ed" },
                      { label: "Win Rate",  val: `${(accStats.win_rate||0).toFixed(0)}%`, color: accStats.win_rate >= 50 ? "#34d399" : "#fbbf24" },
                      { label: "Record",    val: `${accStats.wins||0}W/${accStats.losses||0}L`, color: "#e2e8f0" },
                      { label: "Open",      val: positions.length,                        color: "#63b3ed" },
                    ].map(({ label, val, color }) => (
                      <div key={label} className="demo-metric">
                        <div className="demo-metric-val" style={{ color }}>{val}</div>
                        <div className="demo-metric-lbl">{label}</div>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* ── Strategy breakdown ──────────────────────────────────────── */}
              {perf?.by_strategy?.length > 0 && (
                <div className="summary-card">
                  <div className="summary-card-title"><span>📊 By Strategy (current rules)</span>
                    <span style={{ color: "#64748b", fontSize: 11 }}>new-rules WR</span>
                  </div>
                  {(perf.by_strategy as any[]).map((s: any) => {
                    const wr = s.win_rate ?? 0;
                    const c  = wr >= 85 ? "#34d399" : wr >= 70 ? "#fbbf24" : "#f87171";
                    return (
                      <div key={s.label} style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 8 }}>
                        <div style={{ width: 130, fontSize: 11, color: "#94a3b8", fontWeight: 600, flexShrink: 0 }}>
                          {s.label}
                        </div>
                        <div style={{ flex: 1, background: "rgba(255,255,255,.04)", borderRadius: 4, height: 6, overflow: "hidden" }}>
                          <div style={{ width: `${wr}%`, background: c, height: "100%", borderRadius: 4, transition: "width .4s" }} />
                        </div>
                        <div style={{ fontSize: 12, fontWeight: 800, color: c, width: 48, textAlign: "right" }}>{wr.toFixed(0)}%</div>
                        <div style={{ fontSize: 10, color: "#64748b", width: 50, textAlign: "right" }}>{s.wins}W/{s.losses}L</div>
                      </div>
                    );
                  })}
                </div>
              )}

              {/* ── Timeframe breakdown ─────────────────────────────────────── */}
              {perf?.by_timeframe?.length > 0 && (
                <div className="summary-card">
                  <div className="summary-card-title"><span>⏱ By Timeframe (current rules)</span></div>
                  <div style={{ display: "grid", gridTemplateColumns: "repeat(3,1fr)", gap: 8 }}>
                    {(perf.by_timeframe as any[]).map((s: any) => {
                      const wr = s.win_rate ?? 0;
                      const c  = wr >= 85 ? "#34d399" : wr >= 70 ? "#fbbf24" : "#f87171";
                      return (
                        <div key={s.label} style={{ background: "rgba(255,255,255,.03)", borderRadius: 8, padding: "10px 8px", textAlign: "center", border: `1px solid ${c}22` }}>
                          <div style={{ fontSize: 15, fontWeight: 900, color: "#e2e8f0" }}>{s.label}</div>
                          <div style={{ fontSize: 20, fontWeight: 900, color: c, margin: "4px 0" }}>{wr.toFixed(0)}%</div>
                          <div style={{ fontSize: 10, color: "#64748b" }}>{s.wins}W / {s.losses}L</div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              )}

              {/* ── Disabled strategies notice ───────────────────────────────── */}
              {perf?.disabled && (
                <div className="summary-card" style={{ borderColor: "rgba(248,113,113,.2)" }}>
                  <div className="summary-card-title"><span style={{ color: "#f87171" }}>❌ Disabled Strategies</span></div>
                  {Object.entries(perf.disabled as Record<string, any>).map(([name, info]) => (
                    <div key={name} style={{ display: "flex", justifyContent: "space-between", alignItems: "center",
                      padding: "6px 0", borderBottom: "1px solid rgba(255,255,255,.04)", fontSize: 11 }}>
                      <span style={{ color: "#f87171", fontWeight: 700 }}>{name.replace(/_/g, " ")}</span>
                      <span style={{ color: "#64748b" }}>{info.reason}</span>
                    </div>
                  ))}
                </div>
              )}
            </>
          )}

          {/* ═══════════════════════════ SIGNALS ═══════════════════════════ */}
          {tab === "signals" && (
            <>
              <div className="summary-card" style={{ marginBottom: 10 }}>
                <div style={{ display: "flex", gap: 16 }}>
                  <div>
                    <div style={{ fontSize: 28, fontWeight: 900, color: wrColor }}>{wr.toFixed(0)}%</div>
                    <div style={{ fontSize: 10, color: "#64748b", marginTop: 2 }}>Win Rate</div>
                  </div>
                  <div>
                    <div style={{ fontSize: 28, fontWeight: 900, color: totalR >= 0 ? "#34d399" : "#f87171" }}>
                      {totalR >= 0 ? "+" : ""}{totalR.toFixed(1)}R
                    </div>
                    <div style={{ fontSize: 10, color: "#64748b", marginTop: 2 }}>Net Return</div>
                  </div>
                  <div style={{ marginLeft: "auto", textAlign: "right" }}>
                    <div style={{ fontSize: 20, fontWeight: 900, color: "#e2e8f0" }}>{wins}W / {losses}L</div>
                    <div style={{ fontSize: 10, color: "#64748b", marginTop: 2 }}>{pending} still open</div>
                  </div>
                </div>
                <WRBar value={wr} color={wrColor} />
              </div>

              <div className="section-title">Signal History — ML≥{mlThreshold} ({mlPassedSigs.length})</div>
              <div className="summary-card">
                {mlPassedSigs.length === 0 ? (
                  <div className="empty">
                    <div className="empty-icon">📭</div>
                    <div className="empty-txt">No ML-approved signals yet</div>
                  </div>
                ) : mlPassedSigs.map((s: any) => <SigRow key={s.id} sig={s} livePrice={livePrices[s.pair]} />)}
              </div>
            </>
          )}

          {/* ═══════════════════════════ ML FILTER ═══════════════════════════ */}
          {tab === "ml" && (
            <>
              {/* Two-column summary: ML-gated vs No-ML */}
              <div className="compare-row">
                {[
                  {
                    label: "🤖 ML-Gated Strategies",
                    sigs:  mlGatedSignals,
                    color: "#63b3ed",
                    note:  "RSI · EMA · MTF · Pump Ex · Peak Rev",
                  },
                  {
                    label: "⚡ No-ML Strategies",
                    sigs:  noMlSignals,
                    color: "#a78bfa",
                    note:  "Vol Spike · Breakout LONG",
                  },
                ].map(({ label, sigs, color, note }) => {
                  const w   = sigs.filter((s: any) => s.status === "WIN"  || s.status === "TP_HIT").length;
                  const l   = sigs.filter((s: any) => s.status === "LOSS" || s.status === "SL_HIT").length;
                  const p   = sigs.filter((s: any) => !s.status || s.status === "PENDING").length;
                  const wr2 = (w + l) > 0 ? w / (w + l) * 100 : 0;
                  const r   = sigs.reduce((a: number, s: any) => a + (s.rr_achieved || 0), 0);
                  return (
                    <div key={label} className="compare-col">
                      <div className="summary-card">
                        <div style={{ fontSize: 10, color: "#475569", textTransform: "uppercase", letterSpacing: ".6px", marginBottom: 6 }}>{label}</div>
                        <div style={{ fontSize: 10, color: "#334155", marginBottom: 8 }}>{note}</div>
                        <div style={{ display: "flex", gap: 10, marginBottom: 8 }}>
                          <div>
                            <div style={{ fontSize: 22, fontWeight: 900, color, lineHeight: 1 }}>{sigs.length}</div>
                            <div style={{ fontSize: 9, color: "#64748b", marginTop: 2 }}>signals</div>
                          </div>
                          <div>
                            <div style={{ fontSize: 22, fontWeight: 900, color: wr2 >= 55 ? "#34d399" : "#fbbf24", lineHeight: 1 }}>{wr2.toFixed(0)}%</div>
                            <div style={{ fontSize: 9, color: "#64748b", marginTop: 2 }}>WR</div>
                          </div>
                          <div>
                            <div style={{ fontSize: 16, fontWeight: 900, color: r >= 0 ? "#34d399" : "#f87171", lineHeight: 1 }}>{r >= 0 ? "+" : ""}{r.toFixed(1)}R</div>
                            <div style={{ fontSize: 9, color: "#64748b", marginTop: 2 }}>Net R</div>
                          </div>
                        </div>
                        <WRBar value={wr2} color={wr2 >= 55 ? "#34d399" : "#fbbf24"} />
                        <div style={{ display: "flex", justifyContent: "space-between", marginTop: 5, fontSize: 10 }}>
                          <span style={{ color: "#34d399" }}>{w}W</span>
                          <span style={{ color: "#63b3ed" }}>{p}P</span>
                          <span style={{ color: "#f87171" }}>{l}L</span>
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>

              {/* ML block stats — from API ml_filter object */}
              <div className="summary-card" style={{ marginBottom: 10 }}>
                <div className="summary-card-title"><span>🚫 ML Block Stats (threshold ≥{mlThreshold})</span></div>
                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr 1fr", gap: 10, marginBottom: 10 }}>
                  {[
                    { label: "All Signals",    val: allSignals.total ?? 0,           color: "#63b3ed" },
                    { label: "ML Passed",       val: mlFilter.passed_total ?? 0,      color: "#34d399" },
                    { label: "ML Blocked",      val: mlFilter.blocked_total ?? 0,     color: "#f87171" },
                    { label: "Losses Saved",    val: mlFilter.losses_saved ?? 0,      color: "#fbbf24" },
                  ].map(({ label, val, color }) => (
                    <div key={label} style={{ textAlign: "center", padding: "8px 6px", background: "rgba(255,255,255,.03)", borderRadius: 8 }}>
                      <div style={{ fontSize: 18, fontWeight: 900, color }}>{val}</div>
                      <div style={{ fontSize: 10, color: "#64748b", marginTop: 3 }}>{label}</div>
                    </div>
                  ))}
                </div>
                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
                  <div style={{ padding: "8px", background: "rgba(52,211,153,.06)", borderRadius: 8, border: "1px solid rgba(52,211,153,.2)" }}>
                    <div style={{ fontSize: 10, color: "#64748b", marginBottom: 4 }}>✅ ML PASSED</div>
                    <div style={{ fontSize: 16, fontWeight: 900, color: "#34d399" }}>{mlFilter.passed_wins}W / {mlFilter.passed_losses}L</div>
                    <div style={{ fontSize: 12, color: "#64748b" }}>{mlFilter.passed_wr}% WR</div>
                  </div>
                  <div style={{ padding: "8px", background: "rgba(248,113,113,.06)", borderRadius: 8, border: "1px solid rgba(248,113,113,.2)" }}>
                    <div style={{ fontSize: 10, color: "#64748b", marginBottom: 4 }}>❌ ML BLOCKED</div>
                    <div style={{ fontSize: 16, fontWeight: 900, color: "#f87171" }}>{mlFilter.blocked_wins}W / {mlFilter.blocked_losses}L</div>
                    <div style={{ fontSize: 12, color: "#64748b" }}>Block rate: {mlFilter.block_rate}%</div>
                  </div>
                </div>
              </div>

              {/* Passed signals list */}
              <div className="section-title">ML Passed — {mlPassedSigs.length} signals</div>
              <div className="summary-card">
                {mlPassedSigs.length === 0 ? (
                  <div className="empty"><div className="empty-icon">🔬</div><div className="empty-txt">No passed signals</div></div>
                ) : mlPassedSigs.map((s: any) => <SigRow key={s.id} sig={s} showML livePrice={livePrices[s.pair]} />)}
              </div>

              {/* Blocked signals list */}
              {mlBlockedSigs.length > 0 && (
                <>
                  <div className="section-title" style={{ color: "#f87171" }}>ML Blocked — {mlBlockedSigs.length} signals (would have been losses)</div>
                  <div className="summary-card">
                    {mlBlockedSigs.map((s: any) => <SigRow key={s.id} sig={s} showML livePrice={livePrices[s.pair]} />)}
                  </div>
                </>
              )}
            </>
          )}

          {/* ═══════════════════════════ DEMO ═══════════════════════════ */}
          {tab === "demo" && acc && (
            <>
              {/* Account metrics */}
              <div className="demo-header" style={{ borderRadius: 12, marginBottom: 12 }}>
                {[
                  { label: "Balance",   val: `$${acc.balance?.toFixed(2)}`,             color: "#63b3ed" },
                  { label: "Total P&L", val: `${acc.total_pnl>=0?"+":""}$${acc.total_pnl?.toFixed(2)}`, color: acc.total_pnl >= 0 ? "#34d399" : "#f87171" },
                  { label: "Win Rate",  val: `${(accStats.win_rate||0).toFixed(0)}%`,   color: accStats.win_rate >= 50 ? "#34d399" : "#fbbf24" },
                  { label: "Record",    val: `${accStats.wins||0}/${accStats.losses||0}`, color: "#e2e8f0" },
                ].map(({ label, val, color }) => (
                  <div key={label} className="demo-metric">
                    <div className="demo-metric-val" style={{ color }}>{val}</div>
                    <div className="demo-metric-lbl">{label}</div>
                  </div>
                ))}
              </div>

              {/* Open positions */}
              {positions.length > 0 && (
                <>
                  <div className="section-title">Open Positions ({positions.length})</div>
                  <div className="summary-card">
                    {positions.map((p: any, i: number) => (
                      <div key={i} className="pos-row">
                        <div>
                          <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                            <span className="pos-sym">{(p.symbol || p.pair || "").replace("USDT", "")}</span>
                            <span className={`badge badge-${(p.side||p.type||"LONG").toLowerCase() === "long" ? "long" : "short"}`}>{p.side || p.type}</span>
                          </div>
                          <div className="pos-info">
                            Entry {fmt(p.entry)} · Mark {fmt(p.mark ?? p.entry)} · Margin ${p.margin?.toFixed(2)}
                          </div>
                        </div>
                        <div style={{ textAlign: "right" }}>
                          <div className="pos-pnl" style={{ color: (p.pnl ?? 0) >= 0 ? "#34d399" : "#f87171" }}>
                            {(p.pnl ?? 0) >= 0 ? "+" : ""}${(p.pnl ?? 0).toFixed(2)}
                          </div>
                          {p.trail_active && <div style={{ fontSize: 10, color: "#fbbf24", marginTop: 2 }}>🔒 Trail active</div>}
                        </div>
                      </div>
                    ))}
                  </div>
                </>
              )}

              {/* Trade history */}
              {history.length > 0 && (
                <>
                  <div className="section-title">Recent Closed Trades ({history.length})</div>
                  <div className="summary-card">
                    {history.slice(0, 10).map((p: any, i: number) => {
                      const isWin2 = p.result === "WIN" || p.result === "TP_HIT" || (p.pnl ?? 0) > 0;
                      return (
                        <div key={i} className="pos-row">
                          <div>
                            <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                              <span className="pos-sym">{(p.symbol || p.pair || "").replace("USDT", "")}</span>
                              <span className={`badge badge-${(p.side||p.type||"LONG").toLowerCase()==="long" ? "long" : "short"}`}>{p.side || p.type}</span>
                              <span className={`badge badge-${isWin2 ? "win" : "loss"}`}>{isWin2 ? "Win" : "Loss"}</span>
                            </div>
                            <div className="pos-info">
                              Entry {fmt(p.entry)} → Exit {fmt(p.exit ?? p.exit_price ?? p.close_price ?? 0)}
                            </div>
                          </div>
                          <div style={{ textAlign: "right" }}>
                            <div className="pos-pnl" style={{ color: (p.pnl ?? 0) >= 0 ? "#34d399" : "#f87171" }}>
                              {(p.pnl ?? 0) >= 0 ? "+" : ""}${(p.pnl ?? 0).toFixed(2)}
                            </div>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </>
              )}

              {positions.length === 0 && history.length === 0 && (
                <div className="empty">
                  <div className="empty-icon">🎮</div>
                  <div className="empty-txt">No demo trades yet — waiting for signals</div>
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </>
  );
}
