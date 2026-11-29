import React, { useState, useEffect, useCallback } from "react";
import browser from "webextension-polyfill";
import type { SignalOutcome, PerformanceStats, OutcomeStatus, MarketPulse } from "../../shared/types";

// ─── Helpers ──────────────────────────────────────────────────────────────────

function fmtPrice(p: number): string {
  if (p >= 1000) return p.toLocaleString("en-US", { maximumFractionDigits: 2 });
  if (p >= 1)    return p.toFixed(4);
  return p.toFixed(6);
}
function fmtTime(ts: number): string {
  if (!ts) return "—";
  const d = new Date(ts);
  return d.toLocaleDateString() + " " + d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}
function fmtAge(ts: number): string {
  const diff = Date.now() - ts;
  if (diff < 3_600_000)  return Math.floor(diff / 60_000) + "m ago";
  if (diff < 86_400_000) return Math.floor(diff / 3_600_000) + "h ago";
  return Math.floor(diff / 86_400_000) + "d ago";
}
function winRateColor(wr: number): string {
  if (wr >= 65) return "#3fb950";
  if (wr >= 50) return "#d29922";
  return "#f85149";
}
function winRateGradient(wr: number): string {
  if (wr >= 65) return "linear-gradient(135deg,#0d2a12,#12382a)";
  if (wr >= 50) return "linear-gradient(135deg,#1f1a06,#2a2006)";
  return "linear-gradient(135deg,#1f0808,#2a0a0a)";
}

// ─── Global CSS injected once ─────────────────────────────────────────────────

const GLOBAL_CSS = `
  @keyframes spin    { to { transform: rotate(360deg); } }
  @keyframes fadeIn  { from { opacity:0; transform:translateY(8px); } to { opacity:1; transform:none; } }
  @keyframes pulse   { 0%,100%{opacity:1} 50%{opacity:.3} }
  @keyframes shimmer {
    0%   { background-position: -400px 0; }
    100% { background-position:  400px 0; }
  }

  .perf-card {
    background: #161b22;
    border: 1px solid #30363d;
    border-radius: 12px;
    transition: border-color .2s, transform .15s;
    animation: fadeIn .3s ease both;
  }
  .perf-card:hover { border-color: #484f58; transform: translateY(-1px); }

  .perf-tab-btn {
    padding: 7px 20px; border-radius: 7px; border: none;
    font-size: 13px; font-weight: 600; cursor: pointer;
    transition: background .15s, color .15s;
  }
  .perf-tab-btn.active  { background:#21262d; color:#e6edf3; }
  .perf-tab-btn.inactive{ background:transparent; color:#8b949e; }
  .perf-tab-btn.inactive:hover { color:#c9d1d9; }

  .perf-filter-btn {
    padding: 5px 13px; border-radius: 20px; font-size: 12px;
    font-weight: 600; cursor: pointer; transition: all .15s; border: 1.5px solid;
  }

  .history-row { cursor:pointer; transition:background .12s; }
  .history-row:hover td { background:rgba(88,166,255,.04) !important; }

  .sort-th { cursor:pointer; user-select:none; transition:color .12s; white-space:nowrap; }
  .sort-th:hover { color:#79c0ff !important; }

  .badge {
    display:inline-flex; align-items:center; gap:4px;
    font-size:11px; font-weight:700; padding:3px 9px;
    border-radius:20px; white-space:nowrap;
  }

  .glowing-dot {
    width:8px; height:8px; border-radius:50%; display:inline-block;
    animation: pulse 1.8s ease-in-out infinite;
  }

  input[type=text]:focus { outline:2px solid rgba(88,166,255,.5) !important; }
`;

// ─── Status badge ─────────────────────────────────────────────────────────────

const StatusBadge: React.FC<{ s: OutcomeStatus }> = ({ s }) => {
  const cfg: Record<OutcomeStatus, { icon:string; label:string; bg:string; color:string; border:string }> = {
    WIN:     { icon:"✅", label:"WIN",     bg:"rgba(63,185,80,.12)",  color:"#3fb950", border:"rgba(63,185,80,.35)"  },
    LOSS:    { icon:"❌", label:"LOSS",    bg:"rgba(248,81,73,.12)",  color:"#f85149", border:"rgba(248,81,73,.35)"  },
    PENDING: { icon:"⏳", label:"PENDING", bg:"rgba(88,166,255,.1)",  color:"#58a6ff", border:"rgba(88,166,255,.3)"  },
    EXPIRED: { icon:"💤", label:"EXPIRED", bg:"rgba(72,79,88,.2)",    color:"#8b949e", border:"rgba(72,79,88,.4)"    },
  };
  const c = cfg[s];
  return (
    <span className="badge" style={{ background:c.bg, color:c.color, border:`1.5px solid ${c.border}` }}>
      {c.icon} {c.label}
    </span>
  );
};

// ─── Stat Card ────────────────────────────────────────────────────────────────

interface StatCardProps {
  label: string;
  value: string | number;
  sub?: string;
  color?: string;
  icon?: string;
  large?: boolean;
  gradient?: string;
  glow?: string;
}
const StatCard: React.FC<StatCardProps> = ({ label, value, sub, color, icon, large, gradient, glow }) => (
  <div className="perf-card" style={{
    padding: large ? "22px 24px" : "16px 18px",
    background: gradient ?? "#161b22",
    boxShadow: glow ? `0 0 20px ${glow}18` : undefined,
    display: "flex", flexDirection: "column", gap: 5,
  }}>
    <div style={{ display:"flex", alignItems:"center", gap:6 }}>
      {icon && <span style={{ fontSize:14 }}>{icon}</span>}
      <span style={{ fontSize:11, color:"#8b949e", textTransform:"uppercase", letterSpacing:".7px", fontWeight:600 }}>{label}</span>
    </div>
    <div style={{ fontSize: large ? 38 : 26, fontWeight:900, color: color ?? "#e6edf3", lineHeight:1, letterSpacing:"-0.5px" }}>
      {value}
    </div>
    {sub && <div style={{ fontSize:11, color:"#8b949e", marginTop:1 }}>{sub}</div>}
  </div>
);

// ─── Circular Progress ────────────────────────────────────────────────────────

const CircularProgress: React.FC<{ value: number; size?: number; stroke?: number; color?: string; label?: string }> =
  ({ value, size = 80, stroke = 7, color = "#3fb950", label }) => {
  const r   = (size - stroke) / 2;
  const circ = 2 * Math.PI * r;
  const offset = circ - (Math.min(value,100) / 100) * circ;
  return (
    <div style={{ position:"relative", width:size, height:size, display:"inline-flex", alignItems:"center", justifyContent:"center" }}>
      <svg width={size} height={size} style={{ transform:"rotate(-90deg)", position:"absolute" }}>
        <circle cx={size/2} cy={size/2} r={r} fill="none" stroke="#21262d" strokeWidth={stroke} />
        <circle cx={size/2} cy={size/2} r={r} fill="none" stroke={color} strokeWidth={stroke}
          strokeDasharray={circ} strokeDashoffset={offset}
          strokeLinecap="round"
          style={{ transition:"stroke-dashoffset .6s ease" }}
        />
      </svg>
      <div style={{ textAlign:"center", zIndex:1 }}>
        <div style={{ fontSize:17, fontWeight:900, color, lineHeight:1 }}>{Math.round(value)}%</div>
        {label && <div style={{ fontSize:9, color:"#8b949e", marginTop:1 }}>{label}</div>}
      </div>
    </div>
  );
};

// ─── Win Rate Bar ─────────────────────────────────────────────────────────────

const WinRateBar: React.FC<{ wins:number; losses:number; compact?:boolean }> = ({ wins, losses, compact }) => {
  const total = wins + losses;
  if (total === 0) return <span style={{ fontSize:11, color:"#484f58" }}>—</span>;
  const wr   = Math.round((wins / total) * 100);
  const wPct = (wins / total) * 100;
  const col  = winRateColor(wr);
  return (
    <div style={{ display:"flex", alignItems:"center", gap:6 }}>
      <div style={{ flex:1, height: compact ? 5 : 7, borderRadius:4, background:"#21262d", overflow:"hidden", minWidth:60 }}>
        <div style={{ width:`${wPct}%`, height:"100%",
          background:`linear-gradient(90deg,${col}aa,${col})`,
          borderRadius:4, transition:"width .4s ease" }} />
      </div>
      <span style={{ fontSize: compact ? 11 : 12, fontWeight:700, color:col, minWidth:32 }}>{wr}%</span>
      {!compact && <span style={{ fontSize:10, color:"#484f58" }}>{wins}W {losses}L</span>}
    </div>
  );
};

// ─── Enhanced Equity Curve (SVG) ──────────────────────────────────────────────

const EquityCurve: React.FC<{ data: { date:string; cumR:number }[] }> = ({ data }) => {
  if (data.length < 2) {
    return (
      <div style={{ height:160, display:"flex", flexDirection:"column", alignItems:"center",
        justifyContent:"center", color:"#484f58", gap:8 }}>
        <span style={{ fontSize:32, opacity:.3 }}>📈</span>
        <span style={{ fontSize:13 }}>Need at least 2 resolved signals</span>
      </div>
    );
  }

  const W = 800, H = 160, PX = 30, PY = 16;
  const minR   = Math.min(0, ...data.map(d => d.cumR));
  const maxR   = Math.max(0.5, ...data.map(d => d.cumR));
  const range  = maxR - minR || 1;
  const lastR  = data[data.length - 1].cumR;
  const color  = lastR >= 0 ? "#3fb950" : "#f85149";
  const zeroY  = (H - PY) - ((0 - minR) / range) * (H - PY * 2);

  const pts = data.map((d, i) => ({
    x: PX + (i / (data.length - 1)) * (W - PX * 2),
    y: (H - PY) - ((d.cumR - minR) / range) * (H - PY * 2),
    d,
  }));

  // Smooth bezier path
  const pathD = pts.reduce((acc, p, i) => {
    if (i === 0) return `M ${p.x.toFixed(1)} ${p.y.toFixed(1)}`;
    const prev = pts[i - 1];
    const cx   = (prev.x + p.x) / 2;
    return acc + ` C ${cx.toFixed(1)} ${prev.y.toFixed(1)}, ${cx.toFixed(1)} ${p.y.toFixed(1)}, ${p.x.toFixed(1)} ${p.y.toFixed(1)}`;
  }, "");

  const areaD = pathD
    + ` L ${pts[pts.length-1].x.toFixed(1)} ${zeroY.toFixed(1)}`
    + ` L ${pts[0].x.toFixed(1)} ${zeroY.toFixed(1)} Z`;

  // Grid lines (4 horizontal)
  const gridLines = [0, 0.33, 0.66, 1].map(t => {
    const val  = minR + t * range;
    const y    = (H - PY) - ((val - minR) / range) * (H - PY * 2);
    const disp = val >= 0 ? `+${val.toFixed(1)}R` : `${val.toFixed(1)}R`;
    return { y, disp, isZero: Math.abs(val) < range * 0.05 };
  });

  return (
    <div style={{ position:"relative" }}>
      <svg width="100%" viewBox={`0 0 ${W} ${H}`} style={{ display:"block" }}>
        <defs>
          <linearGradient id="areaGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%"   stopColor={color} stopOpacity=".25" />
            <stop offset="100%" stopColor={color} stopOpacity=".01" />
          </linearGradient>
          <filter id="glow">
            <feGaussianBlur stdDeviation="2.5" result="coloredBlur"/>
            <feMerge><feMergeNode in="coloredBlur"/><feMergeNode in="SourceGraphic"/></feMerge>
          </filter>
        </defs>

        {/* Grid lines */}
        {gridLines.map((g, i) => (
          <g key={i}>
            <line x1={PX} y1={g.y.toFixed(1)} x2={W-PX} y2={g.y.toFixed(1)}
              stroke={g.isZero ? "#484f58" : "#21262d"}
              strokeWidth={g.isZero ? 1.5 : 1}
              strokeDasharray={g.isZero ? "6,4" : "4,6"} />
            <text x={PX - 4} y={(g.y + 4).toFixed(1)} fill="#484f58" fontSize="9" textAnchor="end">
              {g.disp}
            </text>
          </g>
        ))}

        {/* Area fill */}
        <path d={areaD} fill="url(#areaGrad)" />

        {/* Line */}
        <path d={pathD} fill="none" stroke={color} strokeWidth="2.5"
          strokeLinecap="round" strokeLinejoin="round" filter="url(#glow)" />

        {/* Dots at significant points — every 5th or start/end */}
        {pts.filter((_, i) => i === 0 || i === pts.length - 1 || i % Math.max(1, Math.floor(pts.length / 8)) === 0).map((p, i) => (
          <circle key={i} cx={p.x.toFixed(1)} cy={p.y.toFixed(1)} r={i === 0 || i === pts.length - 1 ? 4.5 : 3}
            fill={color} stroke="#0d1117" strokeWidth="1.5" />
        ))}

        {/* Start/end labels */}
        <text x={PX} y={H-2} fill="#484f58" fontSize="9">{data[0].date}</text>
        <text x={W - PX} y={H-2} fill="#484f58" fontSize="9" textAnchor="end">{data[data.length-1].date}</text>

        {/* Final R label */}
        <text x={W - PX} y={(pts[pts.length-1].y - 10).toFixed(1)}
          fill={color} fontSize="13" fontWeight="800" textAnchor="end" filter="url(#glow)">
          {lastR >= 0 ? "+" : ""}{lastR.toFixed(2)}R
        </text>
      </svg>
    </div>
  );
};

// ─── Breakdown Table ──────────────────────────────────────────────────────────

const BreakdownTable: React.FC<{
  title: string;
  icon: string;
  data: Record<string, { wins:number; losses:number; winRate:number }>;
  labelMap?: Record<string,string>;
}> = ({ title, icon, data, labelMap }) => {
  const rows = Object.entries(data)
    .filter(([, v]) => v.wins + v.losses > 0)
    .sort((a, b) => b[1].winRate - a[1].winRate);

  if (rows.length === 0) return (
    <div className="perf-card" style={{ padding:"20px", textAlign:"center", color:"#484f58", fontSize:13 }}>
      No data yet
    </div>
  );

  const best = rows[0];

  return (
    <div className="perf-card" style={{ overflow:"hidden" }}>
      {/* Header */}
      <div style={{ padding:"14px 18px", borderBottom:"1px solid #21262d",
        display:"flex", alignItems:"center", justifyContent:"space-between" }}>
        <div style={{ display:"flex", alignItems:"center", gap:7 }}>
          <span style={{ fontSize:16 }}>{icon}</span>
          <span style={{ fontSize:12, fontWeight:700, color:"#8b949e", textTransform:"uppercase", letterSpacing:".6px" }}>
            {title}
          </span>
        </div>
        <span style={{ fontSize:11, color:"#3fb950", fontWeight:700, background:"rgba(63,185,80,.1)",
          padding:"2px 8px", borderRadius:20, border:"1px solid rgba(63,185,80,.25)" }}>
          🏆 {labelMap?.[best[0]] ?? best[0]} {best[1].winRate}%
        </span>
      </div>

      {/* Rows */}
      <div>
        {rows.map(([k, v], i) => {
          const label = labelMap?.[k] ?? k;
          const total = v.wins + v.losses;
          const wr    = v.winRate;
          const col   = winRateColor(wr);
          return (
            <div key={k} style={{
              padding:"11px 18px",
              borderBottom: i < rows.length - 1 ? "1px solid #21262d" : "none",
              display:"grid", gridTemplateColumns:"1fr 1fr auto",
              alignItems:"center", gap:12,
              background: i === 0 ? "rgba(63,185,80,.04)" : "transparent",
            }}>
              <div style={{ display:"flex", alignItems:"center", gap:6 }}>
                {i === 0 && <span style={{ fontSize:11 }}>🏆</span>}
                {i === 1 && <span style={{ fontSize:11 }}>🥈</span>}
                {i === 2 && <span style={{ fontSize:11 }}>🥉</span>}
                {i > 2   && <span style={{ fontSize:11, color:"#484f58" }}>{i+1}.</span>}
                <span style={{ fontSize:13, fontWeight:600, color:"#e6edf3" }}>{label}</span>
              </div>
              <WinRateBar wins={v.wins} losses={v.losses} compact />
              <div style={{ textAlign:"right", minWidth:50 }}>
                <span style={{ fontSize:12, fontWeight:700, color:col }}>{wr}%</span>
                <div style={{ fontSize:10, color:"#484f58" }}>{total} sig</div>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
};

// ─── Signal History Row ───────────────────────────────────────────────────────

const HistoryRow: React.FC<{ o:SignalOutcome; idx:number; onResolved?:()=>void }> = ({ o, idx, onResolved }) => {
  const [open, setOpen] = useState(false);
  const s       = o.signal;
  const isLong  = s.type === "LONG";
  const sideCol = isLong ? "#3fb950" : "#f85149";
  const tierMap: Record<string,string> = { GOLDEN:"🏆", SILVER:"🥈", NORMAL:"⚡" };
  const rrColor = o.status === "WIN" ? "#3fb950" : o.status === "LOSS" ? "#f85149" : "#8b949e";

  // ── Live price tracking for PENDING signals ──────────────────────────────
  const [livePrice, setLivePrice] = useState<number | null>(null);
  const [liveTick,  setLiveTick]  = useState(0);   // increments on each fetch

  useEffect(() => {
    if (o.status !== "PENDING") return;

    let cancelled = false;
    let timer: ReturnType<typeof setInterval>;

    const fetchPrice = async () => {
      try {
        const r = await fetch(
          `https://api.binance.com/api/v3/ticker/price?symbol=${s.pair}`,
          { signal: AbortSignal.timeout(4000) }
        );
        if (!r.ok || cancelled) return;
        const d = await r.json();
        const p = parseFloat(d.price);
        if (isNaN(p) || cancelled) return;
        setLivePrice(p);
        setLiveTick(t => t + 1);

        // Check if hit TP or SL — trigger parent reload if so
        if (isLong) {
          if (p >= s.takeProfit || p <= s.stopLoss) onResolved?.();
        } else {
          if (p <= s.takeProfit || p >= s.stopLoss) onResolved?.();
        }
      } catch { /* network error — keep polling */ }
    };

    fetchPrice();
    timer = setInterval(fetchPrice, 10_000);   // refresh every 10s
    return () => { cancelled = true; clearInterval(timer); };
  }, [o.status, s.pair, s.takeProfit, s.stopLoss, isLong, onResolved]);

  // ── Progress calculations ─────────────────────────────────────────────────
  const slDist = Math.abs(s.entry - s.stopLoss);
  const tpDist = Math.abs(s.takeProfit - s.entry);

  const curR = livePrice && slDist > 0
    ? (isLong ? (livePrice - s.entry) / slDist : (s.entry - livePrice) / slDist)
    : null;

  const slCushion = livePrice && slDist > 0
    ? (isLong ? (livePrice - s.stopLoss) / slDist * 100 : (s.stopLoss - livePrice) / slDist * 100)
    : null;

  // pct = how far from entry toward TP (0% = at entry, 100% = at TP)
  const pctToTP = livePrice && tpDist > 0
    ? Math.min(100, Math.max(-50,
        isLong
          ? (livePrice - s.entry) / tpDist * 100
          : (s.entry - livePrice) / tpDist * 100
      ))
    : null;

  const inProfit  = curR !== null && curR > 0;
  const nearSL    = slCushion !== null && slCushion < 20;
  const liveColor = nearSL ? "#f85149" : inProfit ? "#3fb950" : "#d29922";

  return (
    <>
      <tr className="history-row" onClick={() => setOpen(e => !e)}
        style={{ background: idx % 2 === 0 ? "#0d1117" : "#0f1419" }}>

        {/* Direction */}
        <td style={{ padding:"11px 12px" }}>
          <span style={{ display:"inline-flex", alignItems:"center", gap:4,
            background: isLong ? "rgba(63,185,80,.12)" : "rgba(248,81,73,.12)",
            border:`1px solid ${sideCol}44`, borderRadius:6, padding:"3px 8px",
            fontSize:12, fontWeight:800, color:sideCol }}>
            {isLong ? "▲ LONG" : "▼ SHORT"}
          </span>
        </td>

        {/* Pair */}
        <td style={{ padding:"11px 12px" }}>
          <span style={{ fontSize:13, fontWeight:700, color:"#e6edf3" }}>{s.pair.replace("USDT","")}</span>
          <span style={{ fontSize:11, color:"#484f58" }}>/USDT</span>
        </td>

        {/* TF */}
        <td style={{ padding:"11px 12px" }}>
          <span style={{ fontSize:11, background:"#1c2128", border:"1px solid #30363d",
            borderRadius:5, padding:"2px 7px", color:"#8b949e", fontWeight:600 }}>
            {s.timeframe.toUpperCase()}
          </span>
        </td>

        {/* Tier */}
        <td style={{ padding:"11px 12px" }}>
          <span style={{ fontSize:12 }}>{tierMap[s.tier ?? "NORMAL"]} {s.tier}</span>
        </td>

        {/* Status */}
        <td style={{ padding:"11px 12px" }}><StatusBadge s={o.status} /></td>

        {/* Entry */}
        <td style={{ padding:"11px 12px", fontSize:12, fontVariantNumeric:"tabular-nums", color:"#c9d1d9" }}>
          ${fmtPrice(s.entry)}
        </td>

        {/* SL */}
        <td style={{ padding:"11px 12px", fontSize:12, color:"#f85149", fontVariantNumeric:"tabular-nums" }}>
          ${fmtPrice(s.stopLoss)}
        </td>

        {/* TP */}
        <td style={{ padding:"11px 12px", fontSize:12, color:"#3fb950", fontVariantNumeric:"tabular-nums" }}>
          ${fmtPrice(s.takeProfit)}
        </td>

        {/* R:R */}
        <td style={{ padding:"11px 12px", fontSize:12, fontWeight:700, color:"#d2a8ff" }}>
          1:{s.riskReward}
        </td>

        {/* Achieved R — live for PENDING */}
        <td style={{ padding:"11px 12px" }}>
          {o.status === "PENDING" && curR !== null ? (
            <span style={{ fontSize:13, fontWeight:800, color:liveColor }}>
              {curR >= 0 ? "+" : ""}{curR.toFixed(2)}R
            </span>
          ) : (
            <span style={{ fontSize:13, fontWeight:800, color:rrColor }}>
              {o.rrAchieved !== undefined
                ? (o.rrAchieved >= 0 ? "+" : "") + o.rrAchieved + "R"
                : <span style={{ color:"#484f58" }}>—</span>}
            </span>
          )}
        </td>

        {/* Confidence */}
        <td style={{ padding:"11px 12px" }}>
          <div style={{ display:"flex", alignItems:"center", gap:5 }}>
            <div style={{ width:36, height:4, borderRadius:2, background:"#21262d", overflow:"hidden" }}>
              <div style={{ width:`${s.confidence}%`, height:"100%",
                background: s.confidence >= 85 ? "#3fb950" : s.confidence >= 70 ? "#d29922" : "#f85149",
                borderRadius:2 }} />
            </div>
            <span style={{ fontSize:11, color:"#8b949e" }}>{s.confidence}%</span>
          </div>
        </td>

        {/* Age */}
        <td style={{ padding:"11px 12px", fontSize:11, color:"#484f58" }}>
          {fmtAge(o.openedAt)}
        </td>

        {/* Source */}
        <td style={{ padding:"11px 12px" }}>
          <span style={{ fontSize:10, padding:"2px 6px", borderRadius:4,
            background: o.source === "backtest" ? "#21262d" : "rgba(248,81,73,.1)",
            color: o.source === "backtest" ? "#8b949e" : "#f85149",
            border: `1px solid ${o.source === "backtest" ? "#30363d" : "rgba(248,81,73,.3)"}` }}>
            {o.source === "backtest" ? "📊 BT" : "🔴 Live"}
          </span>
        </td>

        {/* Expand toggle */}
        <td style={{ padding:"11px 12px", textAlign:"center", fontSize:11, color:"#484f58" }}>
          {open ? "▲" : "▼"}
        </td>
      </tr>

      {/* ── Live progress bar for PENDING signals ── */}
      {o.status === "PENDING" && (
        <tr style={{ background: idx % 2 === 0 ? "#0d1117" : "#0f1419" }}>
          <td colSpan={14} style={{ padding:"0 12px 10px", borderBottom:"1px solid #21262d" }}>
            <div style={{ display:"flex", flexDirection:"column", gap:4 }}>

              {/* Progress bar: SL ← [current] → TP */}
              <div style={{ position:"relative", height:8, background:"#21262d", borderRadius:4, overflow:"visible" }}>
                {/* SL zone (red, left) */}
                <div style={{ position:"absolute", left:0, top:0, bottom:0, width:"15%",
                  background:"rgba(248,81,73,.2)", borderRadius:"4px 0 0 4px" }} />
                {/* TP zone (green, right) */}
                <div style={{ position:"absolute", right:0, top:0, bottom:0, width:"15%",
                  background:"rgba(63,185,80,.2)", borderRadius:"0 4px 4px 0" }} />
                {/* Filled bar — entry to current price */}
                {pctToTP !== null && (
                  <div style={{
                    position:"absolute", left:0, top:0, bottom:0,
                    width:`${Math.max(0, Math.min(100, pctToTP))}%`,
                    background: nearSL
                      ? "linear-gradient(90deg,#f85149,#ff7b72)"
                      : pctToTP >= 70
                      ? "linear-gradient(90deg,#3fb950,#56d364)"
                      : "linear-gradient(90deg,#d29922,#e3b341)",
                    borderRadius:4,
                    transition:"width .8s ease",
                  }} />
                )}
                {/* Current price marker */}
                {pctToTP !== null && (
                  <div style={{
                    position:"absolute", top:"-3px", bottom:"-3px",
                    left:`calc(${Math.max(0, Math.min(100, pctToTP))}% - 1px)`,
                    width:2, background:liveColor,
                    borderRadius:2, boxShadow:`0 0 4px ${liveColor}`,
                    transition:"left .8s ease",
                  }} />
                )}
              </div>

              {/* Labels row */}
              <div style={{ display:"flex", justifyContent:"space-between", alignItems:"center", fontSize:10 }}>
                <span style={{ color:"#f85149", fontWeight:700 }}>
                  SL ${fmtPrice(s.stopLoss)}
                </span>
                <div style={{ display:"flex", gap:10, alignItems:"center" }}>
                  {livePrice ? (
                    <>
                      <span style={{ color:liveColor, fontWeight:800, fontSize:11 }}>
                        {curR !== null ? (curR >= 0 ? "+" : "") + curR.toFixed(2) + "R" : ""}
                      </span>
                      <span style={{ color:"#8b949e" }}>
                        ${fmtPrice(livePrice)}
                      </span>
                      {slCushion !== null && (
                        <span style={{ color: nearSL ? "#f85149" : "#484f58" }}>
                          SL cushion {slCushion.toFixed(0)}%
                        </span>
                      )}
                      {pctToTP !== null && pctToTP > 0 && (
                        <span style={{ color:"#8b949e" }}>
                          {pctToTP.toFixed(0)}% to TP
                        </span>
                      )}
                      <span style={{ color:"#30363d", fontSize:9 }}>
                        ↻ {liveTick > 0 ? `${liveTick * 10}s ago` : "live"}
                      </span>
                    </>
                  ) : (
                    <span style={{ color:"#484f58", fontSize:10, animation:"pulse 1s infinite" }}>
                      fetching price…
                    </span>
                  )}
                </div>
                <span style={{ color:"#3fb950", fontWeight:700 }}>
                  TP ${fmtPrice(s.takeProfit)}
                </span>
              </div>
            </div>
          </td>
        </tr>
      )}

      {/* ── Expanded detail ── */}
      {open && (
        <tr style={{ background:"#111820" }}>
          <td colSpan={14} style={{ padding:"14px 18px", borderBottom:"2px solid #30363d" }}>
            <div style={{ display:"grid", gridTemplateColumns:"repeat(auto-fit,minmax(140px,1fr))", gap:12, marginBottom:14 }}>
              {[
                { label:"Opened",       val:fmtTime(o.openedAt) },
                o.closedAt   ? { label:"Closed",      val:fmtTime(o.closedAt) }         : null,
                o.closePrice ? { label:"Close Price",  val:"$" + fmtPrice(o.closePrice) } : null,
                o.maxRunup   !== undefined ? { label:"Max Runup",   val:"+" + o.maxRunup + "R",   col:"#3fb950" } : null,
                o.maxDrawdown!== undefined ? { label:"Max Drawdown",val:"-" + o.maxDrawdown + "R",col:"#f85149" } : null,
              ].filter(Boolean).map((item: any) => (
                <div key={item.label} style={{ background:"#1c2128", border:"1px solid #21262d",
                  borderRadius:8, padding:"10px 12px" }}>
                  <div style={{ fontSize:10, color:"#484f58", marginBottom:3, textTransform:"uppercase" }}>{item.label}</div>
                  <div style={{ fontSize:13, fontWeight:700, color: item.col ?? "#e6edf3" }}>{item.val}</div>
                </div>
              ))}
            </div>

            {/* Reasons */}
            {s.reasons.length > 0 && (
              <div style={{ marginBottom:10 }}>
                <div style={{ fontSize:10, color:"#484f58", marginBottom:5, textTransform:"uppercase", letterSpacing:".5px" }}>
                  Signal Reasons
                </div>
                <div style={{ display:"flex", flexWrap:"wrap", gap:5 }}>
                  {s.reasons.map((r, i) => (
                    <span key={i} style={{ fontSize:11, background:"#1c2128", border:"1px solid #30363d",
                      borderRadius:6, padding:"3px 8px", color:"#8b949e" }}>{r}</span>
                  ))}
                </div>
              </div>
            )}

            {/* Trailing stop */}
            {s.trailActivate && s.trailActivate > 0 && (
              <div style={{ padding:"8px 12px", borderRadius:8, marginBottom:8,
                background:"rgba(63,185,80,.07)", border:"1px solid rgba(63,185,80,.2)" }}>
                <span style={{ fontSize:11, color:"#3fb950", fontWeight:700 }}>🎯 Trailing Stop — </span>
                <span style={{ fontSize:11, color:"#8b949e" }}>
                  Activates @ ${fmtPrice(s.trailActivate)} (+{s.trailActivateR ?? 1.2}R) ·
                  trails {s.trailDistanceR ?? 0.4}R below peak
                </span>
              </div>
            )}

            {/* Patterns + FVG + RSI */}
            <div style={{ display:"flex", flexWrap:"wrap", gap:8, alignItems:"center" }}>
              {(s.indicators as any)?.patterns?.map((p: string, i: number) => (
                <span key={i} style={{ fontSize:11, background:"rgba(121,192,255,.08)",
                  border:"1px solid rgba(121,192,255,.2)", borderRadius:6, padding:"3px 8px", color:"#79c0ff" }}>
                  {p}
                </span>
              ))}
              {(s.indicators as any)?.fvg && (
                <span style={{ fontSize:11, background:"rgba(210,168,255,.08)",
                  border:"1px solid rgba(210,168,255,.2)", borderRadius:6, padding:"3px 8px", color:"#d2a8ff" }}>
                  {(s.indicators as any).fvg}
                </span>
              )}
              {s.indicators?.rsi !== undefined && s.indicators?.rsi !== null && (
                <span style={{ fontSize:11, color:"#8b949e" }}>
                  RSI: <b style={{ color: (s.indicators.rsi as number) < 35 ? "#ff7b72" : "#8b949e" }}>{(s.indicators.rsi as number)}</b>
                  {(s.indicators as any).rsi_4h && <> · 4H: <b>{(s.indicators as any).rsi_4h}</b></>}
                  {(s.indicators as any).rsi_1d && <> · 1D: <b>{(s.indicators as any).rsi_1d}</b></>}
                </span>
              )}
            </div>
          </td>
        </tr>
      )}
    </>
  );
};

// ─── Market Pulse Widget ──────────────────────────────────────────────────────

const REGIME_CFG: Record<string, { icon: string; label: string; color: string; bg: string; border: string; barColor: string }> = {
  TRENDING_BULL: {
    icon: "🚀", label: "Trending Bull",
    color: "#3fb950", bg: "rgba(63,185,80,.07)",   border: "rgba(63,185,80,.25)",  barColor: "#3fb950",
  },
  RECOVERING: {
    icon: "📈", label: "Recovering",
    color: "#56d364", bg: "rgba(86,211,100,.07)",  border: "rgba(86,211,100,.25)", barColor: "#56d364",
  },
  RANGING: {
    icon: "↔️", label: "Ranging",
    color: "#d29922", bg: "rgba(210,153,34,.07)",  border: "rgba(210,153,34,.25)", barColor: "#d29922",
  },
  WEAKENING: {
    icon: "⚠️", label: "Weakening",
    color: "#e88c2a", bg: "rgba(232,140,42,.07)",  border: "rgba(232,140,42,.25)", barColor: "#e88c2a",
  },
  TRENDING_BEAR: {
    icon: "🐻", label: "Trending Bear",
    color: "#f85149", bg: "rgba(248,81,73,.07)",   border: "rgba(248,81,73,.25)",  barColor: "#f85149",
  },
  UNKNOWN: {
    icon: "❓", label: "Unknown",
    color: "#8b949e", bg: "rgba(139,148,158,.07)", border: "rgba(139,148,158,.2)", barColor: "#8b949e",
  },
};

const BIAS_CFG: Record<string, { label: string; color: string; bg: string }> = {
  LONG:    { label: "LONG bias",    color: "#3fb950", bg: "rgba(63,185,80,.12)"  },
  SHORT:   { label: "SHORT bias",   color: "#f85149", bg: "rgba(248,81,73,.12)"  },
  NEUTRAL: { label: "NEUTRAL",      color: "#8b949e", bg: "rgba(139,148,158,.12)"},
};

interface IndicatorPillProps { label: string; value: string; color?: string; }
const IndicatorPill: React.FC<IndicatorPillProps> = ({ label, value, color }) => (
  <div style={{
    display: "flex", flexDirection: "column", alignItems: "center", gap: 3,
    background: "#1c2128", border: "1px solid #30363d", borderRadius: 8,
    padding: "8px 14px", minWidth: 72,
  }}>
    <span style={{ fontSize: 10, color: "#7d8590", letterSpacing: ".5px", textTransform: "uppercase" }}>{label}</span>
    <span style={{ fontSize: 15, fontWeight: 800, color: color ?? "#e6edf3", fontVariantNumeric: "tabular-nums" }}>{value}</span>
  </div>
);

// Radar-style 5-regime confidence bar
const RegimeBar: React.FC<{ scores: Partial<Record<string, number>> }> = ({ scores }) => {
  const order = ["TRENDING_BULL", "RECOVERING", "RANGING", "WEAKENING", "TRENDING_BEAR"];
  const total = Object.values(scores).reduce((a, b) => a + (b ?? 0), 0) || 1;
  return (
    <div style={{ display: "flex", gap: 3, height: 6, borderRadius: 4, overflow: "hidden" }}>
      {order.map(r => {
        const pct = ((scores[r] ?? 0) / total) * 100;
        const cfg = REGIME_CFG[r];
        return (
          <div key={r} title={`${cfg.label}: ${pct.toFixed(0)}%`}
            style={{ width: `${pct}%`, background: cfg.barColor, transition: "width .6s ease" }} />
        );
      })}
    </div>
  );
};

interface MarketPulseWidgetProps { pulse: MarketPulse | null; loading: boolean; }

const MarketPulseWidget: React.FC<MarketPulseWidgetProps> = ({ pulse, loading }) => {
  if (loading) {
    return (
      <div style={{ maxWidth: 1200, margin: "0 auto", padding: "0 24px 32px" }}>
        <div style={{
          background: "#161b22", border: "1px solid #21262d", borderRadius: 14,
          padding: "20px 24px", display: "flex", alignItems: "center", gap: 12,
        }}>
          <div style={{ width: 10, height: 10, borderRadius: "50%", background: "#30363d", animation: "pulse 1.5s infinite" }} />
          <span style={{ fontSize: 13, color: "#484f58" }}>Analysing market regime…</span>
        </div>
      </div>
    );
  }

  if (!pulse) return null;

  const cfg     = REGIME_CFG[pulse.regime] ?? REGIME_CFG.UNKNOWN;
  const biasCfg = BIAS_CFG[pulse.signal_bias] ?? BIAS_CFG.NEUTRAL;
  const ind     = pulse.indicators ?? {};
  const scores  = pulse.scores     ?? {};

  const rsiColor = (v: number) =>
    v >= 65 ? "#f85149" : v >= 55 ? "#d29922" : v <= 35 ? "#58a6ff" : "#8b949e";
  const adxColor = (v: number) => v >= 35 ? "#3fb950" : v >= 25 ? "#d29922" : "#f85149";
  const slopeColor = (v: number) => v > 0 ? "#3fb950" : v > -0.5 ? "#d29922" : "#f85149";
  const pctColor  = (v: number) => v > 0 ? "#3fb950" : v > -3 ? "#d29922" : "#f85149";

  const fmtPct = (v?: number) => v !== undefined ? `${v > 0 ? "+" : ""}${v.toFixed(1)}%` : "—";
  const fmtNum = (v?: number, d = 1) => v !== undefined ? v.toFixed(d) : "—";

  // Confidence bar width
  const confPct = Math.max(0, Math.min(100, pulse.confidence));

  return (
    <div style={{ maxWidth: 1200, margin: "0 auto", padding: "0 24px 40px" }}>

      {/* ── Header ── */}
      <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 12 }}>
        <span style={{ fontSize: 11, fontWeight: 700, color: "#484f58",
          textTransform: "uppercase", letterSpacing: "1px" }}>🧠 Market Intelligence</span>
        <div style={{ flex: 1, height: 1, background: "#21262d" }} />
        <span style={{ fontSize: 10, color: "#484f58" }}>
          Updated {pulse.timestamp ? new Date(pulse.timestamp).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "—"}
        </span>
      </div>

      {/* ── Main card ── */}
      <div style={{
        background: cfg.bg, border: `1.5px solid ${cfg.border}`,
        borderRadius: 14, padding: "20px 22px",
        boxShadow: `0 0 24px ${cfg.color}10`,
        animation: "fadeIn .4s ease",
      }}>

        {/* Top row: regime badge + confidence + BTC price */}
        <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between",
          flexWrap: "wrap", gap: 12, marginBottom: 16 }}>

          {/* Left — regime */}
          <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
            <div style={{
              width: 52, height: 52, borderRadius: 14, fontSize: 26,
              display: "flex", alignItems: "center", justifyContent: "center",
              background: `${cfg.color}18`, border: `1.5px solid ${cfg.border}`,
            }}>
              {cfg.icon}
            </div>
            <div>
              <div style={{ fontSize: 20, fontWeight: 900, color: cfg.color, letterSpacing: "-.3px" }}>
                {cfg.label}
              </div>
              <div style={{ fontSize: 12, color: "#8b949e", marginTop: 2 }}>
                {pulse.what_it_means}
              </div>
            </div>
          </div>

          {/* Right — BTC price + bias badge */}
          <div style={{ display: "flex", flexDirection: "column", alignItems: "flex-end", gap: 6 }}>
            <div style={{ fontSize: 22, fontWeight: 900, color: "#e6edf3",
              fontVariantNumeric: "tabular-nums" }}>
              ${pulse.btc_price > 0 ? pulse.btc_price.toLocaleString("en-US", { maximumFractionDigits: 0 }) : "—"}
            </div>
            <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
              {/* Bias badge */}
              <span style={{
                fontSize: 11, fontWeight: 800, padding: "3px 10px", borderRadius: 20,
                background: biasCfg.bg, color: biasCfg.color,
                border: `1px solid ${biasCfg.color}44`,
              }}>
                {pulse.signal_bias === "LONG" ? "▲" : pulse.signal_bias === "SHORT" ? "▼" : "—"} {biasCfg.label}
              </span>
              {/* Mode badge */}
              <span style={{
                fontSize: 11, fontWeight: 700, padding: "3px 10px", borderRadius: 20,
                background: pulse.active_mode === "LONG" ? "rgba(63,185,80,.1)" : "rgba(248,81,73,.1)",
                color: pulse.active_mode === "LONG" ? "#3fb950" : "#f85149",
                border: `1px solid ${pulse.active_mode === "LONG" ? "rgba(63,185,80,.3)" : "rgba(248,81,73,.3)"}`,
              }}>
                {pulse.active_mode} mode
              </span>
            </div>
          </div>
        </div>

        {/* Confidence bar */}
        <div style={{ marginBottom: 16 }}>
          <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 4 }}>
            <span style={{ fontSize: 10, color: "#7d8590", textTransform: "uppercase", letterSpacing: ".5px" }}>
              Classifier confidence
            </span>
            <span style={{ fontSize: 11, fontWeight: 800, color: cfg.color }}>{confPct}%</span>
          </div>
          <div style={{ height: 6, background: "#21262d", borderRadius: 4, overflow: "hidden" }}>
            <div style={{
              height: "100%", width: `${confPct}%`,
              background: `linear-gradient(90deg, ${cfg.color}88, ${cfg.color})`,
              borderRadius: 4, transition: "width .8s ease",
            }} />
          </div>
        </div>

        {/* Regime distribution bar */}
        {Object.keys(scores).length > 0 && (
          <div style={{ marginBottom: 16 }}>
            <div style={{ fontSize: 10, color: "#7d8590", textTransform: "uppercase",
              letterSpacing: ".5px", marginBottom: 5 }}>
              Regime distribution
            </div>
            <RegimeBar scores={scores} />
            <div style={{ display: "flex", gap: 10, marginTop: 5, flexWrap: "wrap" }}>
              {["TRENDING_BULL","RECOVERING","RANGING","WEAKENING","TRENDING_BEAR"].map(r => {
                const c = REGIME_CFG[r];
                return (
                  <span key={r} style={{ fontSize: 9, color: c.color, display: "flex", alignItems: "center", gap: 3 }}>
                    <span style={{ width: 6, height: 6, borderRadius: "50%", background: c.color, display: "inline-block" }} />
                    {c.label}
                  </span>
                );
              })}
            </div>
          </div>
        )}

        {/* Indicator pills */}
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          {ind.rsi_4h !== undefined && (
            <IndicatorPill label="RSI 4h" value={fmtNum(ind.rsi_4h)} color={rsiColor(ind.rsi_4h)} />
          )}
          {ind.adx !== undefined && (
            <IndicatorPill label="ADX" value={fmtNum(ind.adx)} color={adxColor(ind.adx)} />
          )}
          {ind.ema200_slope !== undefined && (
            <IndicatorPill label="EMA200 slope" value={`${fmtPct(ind.ema200_slope)}`} color={slopeColor(ind.ema200_slope)} />
          )}
          {ind.pct_vs_ema20_4h !== undefined && (
            <IndicatorPill label="vs EMA20 (4h)" value={fmtPct(ind.pct_vs_ema20_4h)} color={pctColor(ind.pct_vs_ema20_4h)} />
          )}
          {ind.pct_vs_ema50_1d !== undefined && (
            <IndicatorPill label="vs EMA50 (1D)" value={fmtPct(ind.pct_vs_ema50_1d)} color={pctColor(ind.pct_vs_ema50_1d)} />
          )}
          {ind.vol_ratio !== undefined && (
            <IndicatorPill label="Vol ratio" value={`×${ind.vol_ratio.toFixed(2)}`}
              color={ind.vol_ratio > 1.3 ? "#3fb950" : ind.vol_ratio < 0.7 ? "#f85149" : "#8b949e"} />
          )}
          {ind.macd_hist !== undefined && (
            <IndicatorPill label="MACD hist" value={ind.macd_hist >= 0 ? `+${ind.macd_hist.toFixed(1)}` : ind.macd_hist.toFixed(1)}
              color={ind.macd_hist >= 0 ? "#3fb950" : "#f85149"} />
          )}
        </div>

      </div>
    </div>
  );
};

// ─── Main Performance Page ────────────────────────────────────────────────────

type FilterType = "ALL" | "WIN" | "LOSS" | "PENDING" | "EXPIRED";
type SortKey    = "time" | "rr" | "conf" | "pair";
type SectionKey = "overview" | "breakdown" | "history";

const PYTHON_ENGINE_URL  = "http://localhost:8732";

// ── Source type ───────────────────────────────────────────────────────────────

const FILTER_CFG: Record<FilterType,{ icon:string; label:string; color:string; border:string; activeBg:string }> = {
  ALL:     { icon:"🔵", label:"All",     color:"#58a6ff", border:"rgba(88,166,255,.4)",  activeBg:"rgba(88,166,255,.12)"  },
  WIN:     { icon:"✅", label:"Wins",    color:"#3fb950", border:"rgba(63,185,80,.4)",   activeBg:"rgba(63,185,80,.12)"   },
  LOSS:    { icon:"❌", label:"Losses",  color:"#f85149", border:"rgba(248,81,73,.4)",   activeBg:"rgba(248,81,73,.12)"   },
  PENDING: { icon:"⏳", label:"Pending", color:"#d29922", border:"rgba(210,153,34,.4)",  activeBg:"rgba(210,153,34,.12)"  },
  EXPIRED: { icon:"💤", label:"Expired", color:"#8b949e", border:"rgba(139,148,158,.4)", activeBg:"rgba(139,148,158,.1)"  },
};

// ─── Build PerformanceStats + SignalOutcome[] from Python engine /performance ──
// Single source of truth — engine DB tracks ALL resolved signals including ones
// that closed before the extension's 5-second poll had a chance to see them.
// The /performance endpoint returns LIVE-ONLY stats (backtest sources filtered by db.py).
function buildStatsFromEngine(data: any): { stats: PerformanceStats; outcomes: SignalOutcome[]; newRules: any } {
  const recent: any[] = data.recent ?? [];

  // Server-computed live-only totals — always authoritative
  const serverWins   = data.wins         ?? null;
  const serverLosses = data.losses       ?? null;
  const serverWR     = data.win_rate     ?? null;
  const serverPF     = data.profit_factor ?? null;
  const serverNetR   = data.total_r      ?? null;
  const serverAvgW   = data.avg_rr_win   ?? null;
  const serverAvgL   = data.avg_rr_loss  ?? null;
  // New-rules stats — signals that would pass today's filters (forward-looking WR)
  const newRules     = data.new_rules    ?? null;

  const outcomes: SignalOutcome[] = recent
    .filter((r: any) => (r.confidence ?? 0) >= 65)
    .map((r: any) => {
      let reasons: string[] = [];
      try { reasons = typeof r.reasons === "string" ? JSON.parse(r.reasons) : (r.reasons ?? []); } catch { reasons = []; }
      let indicators: any = { rsi: 0, emaStack: "", macdCross: false, nearLevel: null };
      try {
        const ind = typeof r.indicators === "string" ? JSON.parse(r.indicators) : (r.indicators ?? {});
        indicators = { rsi: ind.rsi ?? null, emaStack: ind.emaStack ?? "", macdCross: ind.macdCross ?? false, nearLevel: ind.nearLevel ?? null, ...ind };
      } catch { /* use defaults */ }

      const signal: any = {
        id: r.id, pair: r.pair, timeframe: r.timeframe, type: r.type,
        tier: r.tier ?? "NORMAL", confidence: r.confidence,
        reasons, entry: r.entry, stopLoss: r.stop_loss,
        takeProfit: r.take_profit, riskReward: r.risk_reward,
        trailActivate: r.trail_activate ?? 0, trailDistance: r.trail_distance ?? 0,
        trailActivateR: 1.2, trailDistanceR: 0.4,
        timestamp: r.timestamp, candleTime: r.candle_time, indicators,
      };

      const status = (["WIN","LOSS","EXPIRED","PENDING"].includes(r.status) ? r.status : "PENDING") as OutcomeStatus;
      return {
        signal, status, openedAt: r.timestamp,
        closedAt:   r.closed_at   ?? undefined,
        closePrice: r.close_price ?? undefined,
        rrAchieved: r.rr_achieved ?? undefined,
        source: "forward" as const,
      };
    });

  const resolved = outcomes.filter(o => o.status === "WIN" || o.status === "LOSS");
  const wins     = resolved.filter(o => o.status === "WIN");
  const losses   = resolved.filter(o => o.status === "LOSS");
  const pending  = outcomes.filter(o => o.status === "PENDING").length;
  const expired  = outcomes.filter(o => o.status === "EXPIRED").length;

  const winRate       = resolved.length > 0 ? Math.round((wins.length / resolved.length) * 100) : 0;
  const avgRRAchieved = wins.length > 0 ? parseFloat((wins.reduce((s, o) => s + (o.rrAchieved ?? 0), 0) / wins.length).toFixed(2)) : 0;
  const avgRRTarget   = resolved.length > 0 ? parseFloat((resolved.reduce((s, o) => s + o.signal.riskReward, 0) / resolved.length).toFixed(2)) : 0;
  const totalWinR     = wins.reduce((s, o) => s + (o.rrAchieved ?? 0), 0);
  const totalLossR    = Math.abs(losses.reduce((s, o) => s + (o.rrAchieved ?? 0), 0));
  const profitFactor  = totalLossR > 0 ? parseFloat((totalWinR / totalLossR).toFixed(2)) : totalWinR > 0 ? 99 : 0;
  const avgConfidence = outcomes.length > 0 ? Math.round(outcomes.reduce((s, o) => s + o.signal.confidence, 0) / outcomes.length) : 0;

  const makeGroup = (key: (o: SignalOutcome) => string) => {
    const g: Record<string,{wins:number;losses:number;winRate:number}> = {};
    for (const o of resolved) {
      const k = key(o); if (!g[k]) g[k] = {wins:0,losses:0,winRate:0};
      if (o.status === "WIN") g[k].wins++; else g[k].losses++;
    }
    for (const k of Object.keys(g)) {
      const t = g[k].wins + g[k].losses;
      g[k].winRate = t > 0 ? Math.round((g[k].wins / t) * 100) : 0;
    }
    return g;
  };

  const byPair      = makeGroup(o => o.signal.pair);
  const byTimeframe = makeGroup(o => o.signal.timeframe);
  const byTier      = makeGroup(o => o.signal.tier ?? "NORMAL");
  const byType      = makeGroup(o => o.signal.type);
  const best = (g: typeof byPair) =>
    Object.entries(g).filter(([,v]) => v.wins + v.losses >= 2)
      .sort((a,b) => b[1].winRate - a[1].winRate)[0]?.[0] ?? "—";

  const sorted = [...resolved].sort((a,b) => (a.closedAt ?? 0) - (b.closedAt ?? 0));
  let cumR = 0;
  const equityCurve = sorted.map(o => {
    cumR += o.rrAchieved ?? 0;
    return { date: new Date(o.closedAt ?? 0).toLocaleDateString(), cumR: parseFloat(cumR.toFixed(2)) };
  });

  const stats: PerformanceStats = {
    // ALL totals come from server (live-only, backtest filtered)
    totalSignals: serverWins !== null ? (serverWins + (serverLosses ?? 0) + (data.pending ?? 0)) : outcomes.length,
    wins:         serverWins   ?? wins.length,
    losses:       serverLosses ?? losses.length,
    pending, expired,
    winRate:      serverWR !== null ? parseFloat(serverWR.toFixed(1))   : winRate,
    // avgRRAchieved: prefer server value (covers all wins, not just recent 104)
    avgRRAchieved: serverAvgW ?? avgRRAchieved,
    avgRRTarget,
    profitFactor: serverPF     ?? profitFactor,
    // Extra fields surfaced from server
    netR:         serverNetR   ?? parseFloat((wins.reduce((s,o)=>s+(o.rrAchieved??0),0) - Math.abs(losses.reduce((s,o)=>s+(o.rrAchieved??0),0))).toFixed(2)),
    avgRRLoss:    serverAvgL   ?? (losses.length > 0 ? parseFloat((losses.reduce((s,o)=>s+(o.rrAchieved??0),0)/losses.length).toFixed(2)) : 0),
    bestPair: best(byPair), bestTimeframe: best(byTimeframe), bestTier: best(byTier),
    avgConfidence, byPair, byTimeframe, byTier, byType,
    last30Days: outcomes.slice(0, 100), equityCurve,
  };

  return { stats, outcomes, newRules };
}

const PerformancePage: React.FC = () => {
  const [stats,       setStats]       = useState<PerformanceStats | null>(null);
  const [outcomes,    setOutcomes]    = useState<SignalOutcome[]>([]);
  const [loading,     setLoading]     = useState(true);
  const [syncing,     setSyncing]     = useState(false);
  const [newRulesStats, setNewRulesStats] = useState<{wins:number;losses:number;win_rate:number;profit_factor:number;total_r:number;avg_rr_win:number} | null>(null);
  const [syncResult,  setSyncResult]  = useState("");
  const [filter,      setFilter]      = useState<FilterType>("ALL");
  const [sortKey,     setSortKey]     = useState<SortKey>("time");
  const [sortDir,     setSortDir]     = useState<"asc"|"desc">("desc");
  const [search,      setSearch]      = useState("");
  const [section,     setSection]     = useState<SectionKey>("overview");
  const [engineOnline,setEngineOnline]= useState(false);
  const [regime,      setRegime]      = useState<string>("");
  const [btcReason,   setBtcReason]   = useState<string>("");
  const [backtestSummary, setBacktestSummary] = useState<{total:number;wins:number;win_rate:number}|null>(null);
  const [marketPulse,  setMarketPulse]  = useState<MarketPulse | null>(null);
  const [pulseLoading, setPulseLoading] = useState(true);
  // ── Source selector ──────────────────────────────────────────────────────
  const [boardSource] = useState<string>("local");
  const [tvSymbol, setTvSymbol]   = useState<string>("BTCUSDT");

  const TV_PAIRS = [
    "BTCUSDT","ETHUSDT","SOLUSDT","BNBUSDT","XRPUSDT",
    "ADAUSDT","AVAXUSDT","DOTUSDT","LINKUSDT","NEARUSDT",
  ];

  const load = useCallback(async () => {
    try {
      const engineUrl = PYTHON_ENGINE_URL;

      // ── PRIMARY: Python engine is the single source of truth ─────────────
      let loaded = false;
      try {
        const r = await fetch(`${engineUrl}/performance`, { signal: AbortSignal.timeout(4000) });
        if (r.ok) {
          const data = await r.json();
          const { stats, outcomes, newRules } = buildStatsFromEngine(data);
          setStats(stats);
          setOutcomes(outcomes);
          if (newRules) setNewRulesStats(newRules);
          setEngineOnline(true);
          if (data.backtest_summary) setBacktestSummary(data.backtest_summary);
          loaded = true;
          // Fetch regime info from /health
          try {
            const rs = await fetch(`${engineUrl}/health`, { signal: AbortSignal.timeout(3000) });
            if (rs.ok) {
              const sd = await rs.json();
              setRegime(sd.market_trend ?? "");
              setBtcReason(sd.btc_trend_reason ?? "");
            }
          } catch { /* non-critical */ }

          // ── Fetch market regime from /market ─────────────────────────────
          try {
            const mr = await fetch(`${engineUrl}/market`, { signal: AbortSignal.timeout(4000) });
            if (mr.ok) {
              const md = await mr.json();
              setMarketPulse(md as MarketPulse);
            }
          } catch { /* non-critical */ }
          finally { setPulseLoading(false); }
        }
      } catch {
        setEngineOnline(false);
      }

      // ── FALLBACK: extension local tracker if engine offline ───────────────
      if (!loaded) {
        const resp = await browser.runtime.sendMessage({ type: "GET_PERFORMANCE" }) as any;
        if (resp?.stats)    setStats(resp.stats);
        if (resp?.outcomes) setOutcomes(resp.outcomes);
      }
    } catch (e) {
      console.error("Failed to load performance:", e);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);
  useEffect(() => { setLoading(true); setStats(null); setOutcomes([]); load(); }, [boardSource]);

  const runSync = async () => {
    setSyncing(true); setSyncResult("⏳ Syncing from Python engine…");
    try {
      const r = await browser.runtime.sendMessage({ type: "RUN_BACKTEST" }) as any;
      setSyncResult(r.success
        ? `✅ Synced ${r.added} new signal${r.added !== 1 ? "s" : ""} from engine`
        : `❌ ${r.error}`);
      await load();
    } catch (e) {
      setSyncResult(`❌ ${String(e)}`);
    } finally {
      setSyncing(false);
    }
  };

  const clearAll = async () => {
    if (!confirm("Clear all performance data? This cannot be undone.")) return;
    await browser.runtime.sendMessage({ type: "CLEAR_PERFORMANCE" });
    await browser.storage.local.remove(["signalOutcomes", "recentSignals", "urgentSignal"]);
    setStats(null); setOutcomes([]); setSyncResult("");
    setTimeout(load, 500);
  };

  // Filter + sort — exclude <70% confidence and test signals
  const filtered = outcomes
    .filter(o => (o.signal.confidence ?? 0) >= 70)
    .filter(o => (o.source ?? "live") !== "test")
    .filter(o => filter === "ALL" || o.status === filter)
    .filter(o => !search
      || o.signal.pair.toLowerCase().includes(search.toLowerCase())
      || o.signal.type.toLowerCase().includes(search.toLowerCase()))
    .sort((a, b) => {
      let d = 0;
      if (sortKey === "time") d = (a.openedAt ?? 0) - (b.openedAt ?? 0);
      if (sortKey === "rr")   d = (a.rrAchieved ?? 0) - (b.rrAchieved ?? 0);
      if (sortKey === "conf") d = a.signal.confidence - b.signal.confidence;
      if (sortKey === "pair") d = a.signal.pair.localeCompare(b.signal.pair);
      return sortDir === "desc" ? -d : d;
    });

  const toggleSort = (key: SortKey) => {
    if (sortKey === key) setSortDir(d => d === "asc" ? "desc" : "asc");
    else { setSortKey(key); setSortDir("desc"); }
  };

  // ── Loading screen ───────────────────────────────────────────────────────
  if (loading) return (
    <div style={{ display:"flex", alignItems:"center", justifyContent:"center",
      height:"100vh", flexDirection:"column", gap:14, background:"#0d1117" }}>
      <style>{GLOBAL_CSS}</style>
      <div style={{ width:44, height:44, border:"3px solid #21262d",
        borderTopColor:"#58a6ff", borderRadius:"50%", animation:"spin .8s linear infinite" }} />
      <div style={{ color:"#8b949e", fontSize:14 }}>Loading performance data…</div>
    </div>
  );

  const noData = !stats || stats.totalSignals === 0;

  // ── Win/Loss counts for filter badges ────────────────────────────────────
  const filterCounts: Record<FilterType,number> = {
    ALL:     outcomes.length,
    WIN:     outcomes.filter(o => o.status === "WIN").length,
    LOSS:    outcomes.filter(o => o.status === "LOSS").length,
    PENDING: outcomes.filter(o => o.status === "PENDING").length,
    EXPIRED: outcomes.filter(o => o.status === "EXPIRED").length,
  };

  return (
    <div style={{ background:"#0d1117", minHeight:"100vh", color:"#e6edf3",
      fontFamily:"-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif" }}>
      <style>{GLOBAL_CSS}</style>

      {/* ── TOP NAVBAR ───────────────────────────────────────────────────── */}
      <div style={{
        position:"sticky", top:0, zIndex:100,
        background:"rgba(13,17,23,.92)", backdropFilter:"blur(12px)",
        borderBottom:"1px solid #21262d",
        padding:"0 24px",
      }}>
        <div style={{ maxWidth:1200, margin:"0 auto", display:"flex",
          alignItems:"center", justifyContent:"space-between", height:58 }}>

          {/* Logo + title */}
          <div style={{ display:"flex", alignItems:"center", gap:10 }}>
            <div style={{ width:34, height:34, borderRadius:8,
              background:"linear-gradient(135deg,#1a3a5c,#0d1117)",
              border:"1px solid #30363d", display:"flex", alignItems:"center", justifyContent:"center", fontSize:18 }}>
              📊
            </div>
            <div>
              <div style={{ fontSize:15, fontWeight:800, letterSpacing:"-.3px" }}>Performance</div>
              <div style={{ fontSize:11, color:"#8b949e" }}>Crypto Signal Pro</div>
            </div>
          </div>

          {/* Engine status pill */}
          <div style={{ display:"flex", alignItems:"center", gap:8 }}>

          {/* Engine status pill */}
            <div style={{ display:"flex", alignItems:"center", gap:6,
              background: engineOnline ? "rgba(63,185,80,.08)" : "rgba(248,81,73,.08)",
              border:`1px solid ${engineOnline ? "rgba(63,185,80,.3)" : "rgba(248,81,73,.3)"}`,
              borderRadius:20, padding:"4px 12px 4px 8px" }}>
              <span className="glowing-dot"
                style={{ background: engineOnline ? "#3fb950" : "#f85149",
                  boxShadow: engineOnline ? "0 0 6px #3fb950" : "none" }} />
              <span style={{ fontSize:11, fontWeight:700,
                color: engineOnline ? "#3fb950" : "#f85149" }}>
                {engineOnline ? "Engine Online" : "Engine Offline"}
              </span>
            </div>
          </div>

          {/* Action buttons */}
          <div style={{ display:"flex", gap:7 }}>
            <button onClick={runSync} disabled={syncing} style={{
              padding:"7px 14px", borderRadius:7,
              border:"1px solid " + (syncing ? "#21262d" : "#30363d"),
              background: syncing ? "#161b22" : "#1c2128",
              color: syncing ? "#484f58" : "#e6edf3",
              cursor: syncing ? "not-allowed" : "pointer",
              fontSize:12, fontWeight:600, display:"flex", alignItems:"center", gap:5,
            }}>
              {syncing
                ? <><span style={{ display:"inline-block", animation:"spin .8s linear infinite" }}>⟳</span> Syncing…</>
                : "⟳ Sync Engine"}
            </button>
            <button onClick={load} style={{
              padding:"7px 12px", borderRadius:7, border:"1px solid #30363d",
              background:"#1c2128", color:"#e6edf3", cursor:"pointer", fontSize:12, fontWeight:600,
            }}>↺ Refresh</button>
            <button onClick={clearAll} style={{
              padding:"7px 12px", borderRadius:7, border:"1px solid rgba(248,81,73,.3)",
              background:"rgba(248,81,73,.07)", color:"#f85149", cursor:"pointer", fontSize:12,
            }}>🗑</button>
          </div>
        </div>
      </div>

      {/* ── SYNC RESULT TOAST ─────────────────────────────────────────────── */}

      {syncResult && (
        <div style={{ maxWidth:1200, margin:"12px auto 0", padding:"0 24px" }}>
          <div style={{ background:"#1c2128", border:"1px solid #30363d",
            borderRadius:8, padding:"9px 14px", fontSize:12, color:"#8b949e",
            display:"flex", alignItems:"center", justifyContent:"space-between" }}>
            <span>{syncResult}</span>
            <button onClick={() => setSyncResult("")} style={{ background:"none", border:"none",
              color:"#484f58", cursor:"pointer", fontSize:14 }}>✕</button>
          </div>
        </div>
      )}

      {/* ── TRADINGVIEW CHART ─────────────────────────────────────────────── */}
      <div style={{ background:"#0d1117", borderBottom:"1px solid #21262d", padding:"16px 24px 0" }}>
        <div style={{ maxWidth:1200, margin:"0 auto" }}>

          {/* Pair selector */}
          <div style={{ display:"flex", alignItems:"center", gap:8, marginBottom:12, flexWrap:"wrap" }}>
            <span style={{ fontSize:11, color:"#8b949e", fontWeight:700, textTransform:"uppercase", letterSpacing:".6px" }}>
              📈 Live Chart
            </span>
            {TV_PAIRS.map(p => (
              <button key={p} onClick={() => setTvSymbol(p)} style={{
                padding:"3px 10px", borderRadius:20, fontSize:11, fontWeight:700,
                cursor:"pointer", border:"1px solid",
                background: tvSymbol === p ? "rgba(88,166,255,.15)" : "transparent",
                borderColor: tvSymbol === p ? "rgba(88,166,255,.5)" : "#30363d",
                color: tvSymbol === p ? "#58a6ff" : "#8b949e",
                transition:"all .15s",
              }}>
                {p.replace("USDT","")}
              </button>
            ))}
          </div>

          {/* TradingView iframe */}
          <div style={{ borderRadius:"10px 10px 0 0", overflow:"hidden", border:"1px solid #21262d", borderBottom:"none" }}>
            <iframe
              key={tvSymbol}
              src={`https://s.tradingview.com/widgetembed/?frameElementId=tv_perf&symbol=BINANCE%3A${tvSymbol}&interval=240&hidesidetoolbar=1&symboledit=0&saveimage=0&toolbarbg=0d1117&studies=RSI%40tv-basicstudies&theme=dark&style=1&timezone=Asia%2FKarachi&withdateranges=1&locale=en`}
              style={{ width:"100%", height:420, border:"none", display:"block" }}
              allowFullScreen
              title={`TradingView ${tvSymbol}`}
            />
          </div>
        </div>
      </div>

      <div style={{ maxWidth:1200, margin:"0 auto", padding:"20px 24px 40px" }}>

        {/* ── NO DATA STATE ──────────────────────────────────────────────── */}
        {noData ? (
          <div style={{ textAlign:"center", padding:"80px 20px", animation:"fadeIn .4s ease" }}>
            <div style={{ fontSize:72, opacity:.25, marginBottom:20 }}>📊</div>
            <div style={{ fontSize:22, fontWeight:800, marginBottom:10 }}>No Performance Data Yet</div>
            <div style={{ fontSize:14, color:"#8b949e", maxWidth:380, margin:"0 auto 28px", lineHeight:1.6 }}>
              Signals are tracked automatically as they fire. Sync from the engine to import historical accuracy data.
            </div>
            <button onClick={runSync} disabled={syncing} style={{
              padding:"12px 28px", borderRadius:8, border:"none",
              background:"linear-gradient(135deg,#58a6ff,#388bfd)",
              color:"#0d1117", cursor:"pointer", fontSize:14, fontWeight:800,
              boxShadow:"0 4px 20px rgba(88,166,255,.3)",
            }}>
              {syncing ? "⏳ Syncing…" : "⟳ Sync from Engine"}
            </button>
          </div>        ) : (
          <>
            {/* ── SECTION TABS ─────────────────────────────────────────── */}
            <div style={{ display:"flex", gap:3, marginBottom:24,
              background:"#161b22", padding:4, borderRadius:9, width:"fit-content",
              border:"1px solid #21262d" }}>
              {(["overview","breakdown","history"] as SectionKey[]).map(s => (
                <button key={s} className={`perf-tab-btn ${section===s ? "active" : "inactive"}`}
                  onClick={() => setSection(s)}
                  style={{ textTransform:"capitalize" }}>
                  {{ overview:"📈 Overview", breakdown:"🔢 Breakdown", history:"📋 History" }[s]}
                </button>
              ))}
            </div>

            {/* ════════════════════════════════════════════════════════════
                OVERVIEW
            ════════════════════════════════════════════════════════════ */}
            {section === "overview" && (
              <div style={{ display:"flex", flexDirection:"column", gap:18, animation:"fadeIn .3s ease" }}>

                {/* ── Data source indicator (single line, no duplicate stats) ── */}
                <div style={{
                  display:"flex", alignItems:"center", gap:8,
                  padding:"8px 14px", borderRadius:8,
                  background: engineOnline ? "rgba(63,185,80,.06)" : "rgba(88,166,255,.06)",
                  border:`1px solid ${engineOnline ? "rgba(63,185,80,.2)" : "rgba(88,166,255,.2)"}`,
                }}>
                  <span className="glowing-dot" style={{
                    background: engineOnline ? "#3fb950" : "#58a6ff",
                    boxShadow: engineOnline ? "0 0 5px #3fb950" : "none",
                  }} />
                  <span style={{ fontSize:11, color: engineOnline ? "#3fb950" : "#58a6ff", fontWeight:700 }}>
                    {engineOnline
                      ? "📡 Live data from Python Engine — EMA Bear/Bull Pullback · RSI Confluence · Pattern Engine"
                      : "⚠ Engine offline — showing locally cached data (may be incomplete)"}
                  </span>
                </div>

                {/* ── Market Regime Banner ── */}
                {regime && boardSource === "local" && (() => {
                  const isBull   = regime === "bullish";
                  const regimeLabel = btcReason.match(/Regime=([^\s|]+)/)?.[1] ?? (isBull ? "TRENDING_BULL" : "BEAR");
                  const isTrending  = regimeLabel === "TRENDING_BULL";
                  const isRanging   = regimeLabel === "RANGING_BULL";
                  const isWeak      = regimeLabel === "WEAK_BULL";
                  const isBear      = regimeLabel === "BEAR" || !isBull;
                  const icon  = isTrending ? "🟢" : isRanging ? "🟡" : isWeak ? "🟠" : "🔴";
                  const color = isTrending ? "#3fb950" : isRanging ? "#d29922" : isWeak ? "#e88c2a" : "#f85149";
                  const bg    = isTrending ? "rgba(63,185,80,.07)" : isRanging ? "rgba(210,153,34,.07)" : isBear ? "rgba(248,81,73,.07)" : "rgba(232,140,42,.07)";
                  const longStatus = isTrending
                    ? "✅ EMA Pullback LONGs ACTIVE"
                    : isBear
                    ? "🚫 EMA Pullback LONGs PAUSED — bear market"
                    : "⚠ EMA Pullback LONGs PAUSED — market not trending";
                  return (
                    <div style={{
                      display:"flex", alignItems:"flex-start", gap:10,
                      padding:"10px 14px", borderRadius:8,
                      background: bg, border:`1px solid ${color}33`,
                    }}>
                      <span style={{ fontSize:16, lineHeight:1 }}>{icon}</span>
                      <div style={{ flex:1, minWidth:0 }}>
                        <div style={{ display:"flex", alignItems:"center", gap:8, marginBottom:3 }}>
                          <span style={{ fontSize:12, fontWeight:800, color, letterSpacing:".3px" }}>
                            Market Regime: {regimeLabel}
                          </span>
                          <span style={{ fontSize:11, color:"#8b949e", fontWeight:600 }}>{longStatus}</span>
                        </div>
                        <div style={{ fontSize:10, color:"#8b949e", lineHeight:1.5, fontFamily:"monospace",
                          whiteSpace:"nowrap", overflow:"hidden", textOverflow:"ellipsis" }}>
                          {btcReason}
                        </div>
                      </div>
                    </div>
                  );
                })()}

                {/* ── Backtest disclaimer ── */}
                {backtestSummary && backtestSummary.total > 0 && (
                  <div style={{
                    display:"flex", alignItems:"center", gap:8,
                    padding:"8px 14px", borderRadius:8,
                    background:"rgba(88,166,255,.05)", border:"1px solid rgba(88,166,255,.15)",
                  }}>
                    <span style={{ fontSize:13 }}>ℹ</span>
                    <span style={{ fontSize:11, color:"#8b949e" }}>
                      Stats above show <strong style={{color:"#e6edf3"}}>live signals only</strong> ({stats!.wins}W/{stats!.losses}L).
                      {" "}{backtestSummary.total} backtest seeds excluded from WR calculation
                      {" "}(backtest WR: {backtestSummary.win_rate}% — inflated by perfect-hindsight data).
                    </span>
                  </div>
                )}

                {/* ── Hero stats row ── */}
                <div style={{ display:"grid", gridTemplateColumns:"220px 1fr", gap:14 }}>

                  {/* Big win rate card */}
                  {(() => {
                    const displayWR  = stats!.winRate;
                    const displayCol = winRateColor(displayWR);
                    const label      = displayWR >= 60 ? "🔥 Excellent"
                                     : displayWR >= 50 ? "📈 Profitable"
                                     : displayWR >= 43 ? "📊 Breakeven"
                                     : "⚠ Needs Work";
                    return (
                      <div className="perf-card" style={{
                        padding:"22px", textAlign:"center",
                        background: winRateGradient(displayWR),
                        border:`1px solid ${displayCol}44`,
                        boxShadow:`0 0 28px ${displayCol}18`,
                        display:"flex", flexDirection:"column", alignItems:"center", gap:10,
                      }}>
                        <CircularProgress value={displayWR} size={110} stroke={9} color={displayCol} label="WIN RATE" />
                        <div>
                          <div style={{ fontSize:13, fontWeight:700, color:displayCol }}>{label}</div>
                          <div style={{ fontSize:11, color:"#8b949e", marginTop:3 }}>
                            {stats!.wins}W · {stats!.losses}L · {stats!.pending}P
                          </div>
                        </div>
                      </div>
                    );
                  })()}

                  {/* Grid of stats */}
                  <div style={{ display:"grid", gridTemplateColumns:"repeat(3,1fr)", gap:10 }}>
                    <StatCard icon="🎯" label="Total Signals"
                      value={String(stats!.totalSignals)}
                      sub={`${stats!.pending} pending`}
                      color="#58a6ff" />
                    <StatCard icon="💰" label="Avg Win R"
                      value={`+${stats!.avgRRAchieved}R`}
                      sub="avg R per winning trade" color="#3fb950" />
                    <StatCard icon="📉" label="Avg Loss R"
                      value={`${stats!.avgRRLoss ?? "-1.0"}R`}
                      sub="avg R per losing trade"
                      color={(stats!.avgRRLoss ?? -1) > -0.8 ? "#d29922" : "#f85149"} />
                    <StatCard icon="⚡" label="Profit Factor"
                      value={stats!.profitFactor}
                      sub="total wins ÷ losses (R)"
                      color={stats!.profitFactor >= 1.5 ? "#3fb950" : stats!.profitFactor >= 1 ? "#d29922" : "#f85149"}
                      gradient={stats!.profitFactor >= 1.5 ? "linear-gradient(135deg,#0a1f0d,#0d2615)" : undefined} />
                    <StatCard icon="📊" label="Net R"
                      value={`${(stats!.netR ?? 0) >= 0 ? "+" : ""}${stats!.netR ?? 0}R`}
                      sub="cumulative R"
                      color={(stats!.netR ?? 0) >= 0 ? "#3fb950" : "#f85149"}
                      gradient={(stats!.netR ?? 0) >= 0 ? "linear-gradient(135deg,#0a1f0d,#0d2615)" : undefined} />
                    <StatCard icon="🧠" label="Avg Confidence" value={`${stats!.avgConfidence}%`} sub="signal quality score" />
                    <div className="perf-card" style={{ padding:"16px 18px" }}>
                      <div style={{ fontSize:11, color:"#8b949e", textTransform:"uppercase", letterSpacing:".7px", marginBottom:10 }}>
                        🏆 Best Performer
                      </div>
                      <div style={{ fontSize:16, fontWeight:800, color:"#ffd700", marginBottom:3 }}>
                        {stats!.bestPair.replace("USDT","")}
                      </div>
                      <div style={{ fontSize:11, color:"#8b949e" }}>
                        {stats!.bestTimeframe.toUpperCase()} · {stats!.bestTier}
                      </div>
                    </div>
                  </div>
                </div>

                {/* ── Status pills ── */}
                <div style={{ display:"grid", gridTemplateColumns:"repeat(4,1fr)", gap:10 }}>
                  {[
                    { label:"Wins",    value: String(stats!.wins),
                      icon:"✅", col:"#3fb950", bg:"rgba(63,185,80,.08)",  border:"rgba(63,185,80,.2)",
                      sub: undefined },
                    { label:"Losses",  value: String(stats!.losses),
                      icon:"❌", col:"#f85149", bg:"rgba(248,81,73,.08)",  border:"rgba(248,81,73,.2)",
                      sub: undefined },
                    { label:"Pending",           value: String(stats!.pending),
                      icon:"⏳", col:"#58a6ff", bg:"rgba(88,166,255,.07)", border:"rgba(88,166,255,.2)",
                      sub: undefined },
                    { label:"~1/day expected",   value: "~1",
                      icon:"📅", col:"#d29922", bg:"rgba(210,153,34,.07)", border:"rgba(210,153,34,.2)",
                      sub: "30m/4h/6h" },
                  ].map(({ label, value, icon, col, bg, border, sub }) => (
                    <div key={label} style={{ background:bg, border:`1px solid ${border}`,
                      borderRadius:10, padding:"14px 16px", textAlign:"center" }}>
                      <div style={{ fontSize:11, marginBottom:5 }}>{icon} {label}</div>
                      <div style={{ fontSize:30, fontWeight:900, color:col, lineHeight:1 }}>{value}</div>
                      {sub && <div style={{ fontSize:10, color:"#484f58", marginTop:4 }}>{sub}</div>}
                    </div>
                  ))}
                </div>
                {/* ── Equity curve ── */}
                <div className="perf-card" style={{ padding:"18px 22px" }}>
                  <div style={{ display:"flex", alignItems:"center", justifyContent:"space-between", marginBottom:14 }}>
                    <div>
                      <div style={{ fontSize:12, fontWeight:700, color:"#8b949e", textTransform:"uppercase", letterSpacing:".6px" }}>
                        Cumulative R Equity Curve
                      </div>
                      <div style={{ fontSize:11, color:"#484f58", marginTop:2 }}>
                        Each point = a resolved signal · Y axis in R units
                      </div>
                    </div>
                    {stats!.equityCurve.length > 0 && (
                      <div style={{
                        fontSize:22, fontWeight:900,
                        color: stats!.equityCurve[stats!.equityCurve.length-1].cumR >= 0 ? "#3fb950" : "#f85149",
                      }}>
                        {stats!.equityCurve[stats!.equityCurve.length-1].cumR >= 0 ? "+" : ""}
                        {stats!.equityCurve[stats!.equityCurve.length-1].cumR.toFixed(2)}R
                      </div>
                    )}
                  </div>
                  <EquityCurve data={stats!.equityCurve} />
                </div>

              </div>
            )}

            {/* ════════════════════════════════════════════════════════════
                BREAKDOWN
            ════════════════════════════════════════════════════════════ */}
            {section === "breakdown" && (
              <div style={{ display:"grid", gridTemplateColumns:"repeat(auto-fit,minmax(300px,1fr))", gap:14, animation:"fadeIn .3s ease" }}>
                <BreakdownTable icon="🪙" title="By Pair"      data={stats!.byPair}
                  labelMap={Object.fromEntries(Object.keys(stats!.byPair).map(k => [k, k.replace("USDT","") + "/USDT"]))} />
                <BreakdownTable icon="⏱" title="By Timeframe" data={stats!.byTimeframe} />
                <BreakdownTable icon="💎" title="By Tier"      data={stats!.byTier} />
                <BreakdownTable icon="📊" title="By Direction" data={stats!.byType} />
              </div>
            )}

            {/* ════════════════════════════════════════════════════════════
                HISTORY
            ════════════════════════════════════════════════════════════ */}
            {section === "history" && (
              <div style={{ animation:"fadeIn .3s ease" }}>

                {/* Filter bar */}
                <div style={{ display:"flex", gap:6, marginBottom:14, flexWrap:"wrap", alignItems:"center" }}>
                  <div style={{ position:"relative" }}>
                    <input
                      type="text"
                      placeholder="🔍 Search pair or direction…"
                      value={search}
                      onChange={e => setSearch(e.target.value)}
                      style={{ padding:"7px 12px", paddingLeft:14,
                        background:"#161b22", border:"1px solid #30363d", borderRadius:7,
                        color:"#e6edf3", fontSize:12, outline:"none", width:210 }}
                    />
                  </div>

                  {(["ALL","WIN","LOSS","PENDING","EXPIRED"] as FilterType[]).map(f => {
                    const cfg = FILTER_CFG[f];
                    const active = filter === f;
                    return (
                      <button key={f} className="perf-filter-btn" onClick={() => setFilter(f)}
                        style={{
                          color: active ? cfg.color : "#8b949e",
                          borderColor: active ? cfg.border : "#30363d",
                          background: active ? cfg.activeBg : "transparent",
                        }}>
                        {cfg.icon} {cfg.label}
                        <span style={{ marginLeft:5, fontSize:10, opacity:.7 }}>({filterCounts[f]})</span>
                      </button>
                    );
                  })}

                  <span style={{ marginLeft:"auto", fontSize:11, color:"#484f58" }}>
                    Showing {filtered.length} signal{filtered.length !== 1 ? "s" : ""}
                  </span>
                </div>

                {/* Table */}
                <div style={{ overflowX:"auto", borderRadius:10, border:"1px solid #21262d" }}>
                  <table style={{ width:"100%", borderCollapse:"collapse", fontSize:13 }}>
                    <thead>
                      <tr style={{ background:"#161b22", borderBottom:"1px solid #30363d" }}>
                        {([
                          { key:"pair" as SortKey, label:"Direction" },
                          { key:"pair" as SortKey, label:"Pair"      },
                          { key:null,              label:"TF"        },
                          { key:null,              label:"Tier"      },
                          { key:null,              label:"Status"    },
                          { key:null,              label:"Entry"     },
                          { key:null,              label:"SL"        },
                          { key:null,              label:"TP"        },
                          { key:null,              label:"R:R"       },
                          { key:"rr" as SortKey,   label:"Achieved"  },
                          { key:"conf" as SortKey, label:"Conf"      },
                          { key:"time" as SortKey, label:"Age"       },
                          { key:null,              label:"Source"    },
                          { key:null,              label:""          },
                        ]).map(({ key, label }, i) => (
                          <th key={i} className={key ? "sort-th" : ""}
                            onClick={() => key && toggleSort(key)}
                            style={{ padding:"10px 12px", textAlign:"left", fontSize:10,
                              color: key && sortKey === key ? "#58a6ff" : "#8b949e",
                              fontWeight:700, letterSpacing:".5px", textTransform:"uppercase" }}>
                            {label}{key && sortKey === key ? (sortDir === "desc" ? " ↓" : " ↑") : ""}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {filtered.length === 0 ? (
                        <tr>
                          <td colSpan={14} style={{ padding:"40px", textAlign:"center", color:"#484f58", fontSize:13 }}>
                            <div style={{ fontSize:36, opacity:.3, marginBottom:8 }}>🔍</div>
                            No signals match your filter
                          </td>
                        </tr>
                      ) : (
                        filtered.map((o, i) => <HistoryRow key={o.signal.id} o={o} idx={i} onResolved={load} />)
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
          </>
        )}
      </div>

      {/* ── MARKET INTELLIGENCE — always visible, with or without signal data ── */}
      <MarketPulseWidget pulse={marketPulse} loading={pulseLoading} />

      {/* ── DEMO ACCOUNT ───────────────────────────────────────────────────── */}
      <DemoPanel />

    </div>
  );
};

// ── Demo Account Panel ────────────────────────────────────────────────────────

const DemoPanel: React.FC = () => {
  const [demo, setDemo]       = React.useState<any>(null);
  const [loading, setLoading] = React.useState(true);

  const load = React.useCallback(async () => {
    try {
      const r = await fetch(`${PYTHON_ENGINE_URL}/live-account`, { signal: AbortSignal.timeout(4000) });
      if (r.ok) setDemo(await r.json());
    } catch {}
    finally { setLoading(false); }
  }, []);

  React.useEffect(() => { load(); const t = setInterval(load, 15000); return () => clearInterval(t); }, [load]);

  const closePos = async (symbol: string) => {
    if (!confirm(`Close ${symbol} at market price?`)) return;
    try {
      await fetch(`${PYTHON_ENGINE_URL}/close-position`, {
        method: 'POST', headers: {'Content-Type':'application/json'},
        body: JSON.stringify({symbol})
      });
      setTimeout(load, 500);
    } catch {}
  };

  const fmtP = (n: number) => {
    if (!n || isNaN(n)) return '—';
    if (n >= 1000) return n.toLocaleString('en-US', {maximumFractionDigits:2});
    if (n >= 1)    return n.toFixed(4);
    if (n >= 0.01) return n.toFixed(5);
    return n.toFixed(8);
  };

  const col = (n: number) => n >= 0 ? '#3fb950' : '#f85149';

  if (loading) return null;
  if (!demo?.demo_mode) return null;

  const bal   = demo.balance        ?? 0;
  const eq    = demo.equity         ?? bal;
  const pnl   = demo.total_pnl      ?? 0;
  const pct   = demo.total_pnl_pct  ?? 0;
  const unr   = demo.unrealized_pnl ?? 0;
  const stats = demo.stats          ?? {};
  const pos   = demo.open_positions ?? [];
  const hist  = demo.trade_history  ?? [];

  return (
    <div style={{ maxWidth:1200, margin:'0 auto', padding:'0 24px 40px' }}>
      {/* Header */}
      <div style={{ display:'flex', alignItems:'center', justifyContent:'space-between',
                    marginBottom:16 }}>
        <div style={{ display:'flex', alignItems:'center', gap:10 }}>
          <span style={{ fontSize:20 }}>💹</span>
          <div>
            <div style={{ fontSize:16, fontWeight:800 }}>Demo Account</div>
            <div style={{ fontSize:11, color:'#8b949e' }}>$10 margin × 5x leverage · Real Binance prices</div>
          </div>
        </div>
        <span style={{ background:'rgba(163,113,247,.15)', border:'1px solid rgba(163,113,247,.4)',
                       color:'#a371f7', fontSize:11, fontWeight:700, padding:'3px 10px', borderRadius:12 }}>
          🎮 DEMO MODE
        </span>
      </div>

      {/* Account cards */}
      <div style={{ display:'grid', gridTemplateColumns:'repeat(5,1fr)', gap:10, marginBottom:16 }}>
        {[
          { label:'Balance (free)',   val:`$${bal.toFixed(2)}`, color:'#e6edf3',
            sub: pos.length > 0 ? `$${(pos.reduce((s:number,p:any)=>s+p.margin,0)).toFixed(0)} locked in ${pos.length} trade${pos.length>1?'s':''}` : 'no open trades' },
          { label:'Equity',           val:`$${eq.toFixed(2)}`,  color: col(eq-200),
            sub: 'balance + unrealized' },
          { label:'Unrealized P&L',   val:`${unr>=0?'+':''}$${unr.toFixed(2)}`, color: col(unr),
            sub: pos.length > 0 ? `${pos.length} open position${pos.length>1?'s':''}` : '—' },
          { label:'Closed P&L',       val:`${pnl>=0?'+':''}$${pnl.toFixed(2)}`, color: col(pnl),
            sub: `${(demo.stats?.wins??0)}W / ${(demo.stats?.losses??0)}L resolved` },
          { label:'Account Return',   val:`${pct>=0?'+':''}${pct.toFixed(2)}%`, color: col(pct),
            sub: `equity vs $200 start` },
        ].map(({label,val,color,sub}) => (
          <div key={label} style={{ background:'#161b22', border:'1px solid #30363d',
                                     borderRadius:10, padding:'12px 14px' }}>
            <div style={{ fontSize:10, color:'#8b949e', textTransform:'uppercase',
                           letterSpacing:'.6px', marginBottom:6 }}>{label}</div>
            <div style={{ fontSize:16, fontWeight:800, color, lineHeight:1 }}>{val}</div>
            {sub && <div style={{ fontSize:9, color:'#484f58', marginTop:4 }}>{sub}</div>}
          </div>
        ))}
      </div>

      {/* Stats row */}
      {stats.total > 0 && (
        <div style={{ display:'grid', gridTemplateColumns:'repeat(4,1fr)', gap:10, marginBottom:16 }}>
          {[
            { label:'Wins',          val:String(stats.wins),    color:'#3fb950' },
            { label:'Losses',        val:String(stats.losses),  color:'#f85149' },
            { label:'Win Rate',      val:`${stats.win_rate}%`,  color: stats.win_rate>=50?'#3fb950':'#d29922' },
            { label:'Total P&L',     val:`${(pnl+unr)>=0?'+':''}$${(pnl+unr).toFixed(2)}`,
              color:col(pnl+unr),
              sub: `closed $${pnl>=0?'+':''}${pnl.toFixed(2)} + open $${unr>=0?'+':''}${unr.toFixed(2)}` },
          ].map(({label,val,color,sub}:any) => (
            <div key={label} style={{ background:'#161b22', border:'1px solid #30363d',
                                       borderRadius:8, padding:'10px 14px', textAlign:'center' }}>
              <div style={{ fontSize:20, fontWeight:900, color, lineHeight:1 }}>{val}</div>
              <div style={{ fontSize:9, color:'#8b949e', marginTop:4, textTransform:'uppercase', letterSpacing:'.5px' }}>{label}</div>
              {sub && <div style={{ fontSize:9, color:'#484f58', marginTop:2 }}>{sub}</div>}
            </div>
          ))}
        </div>
      )}

      {/* Open positions */}
      {pos.length > 0 && (
        <div style={{ background:'#161b22', border:'1px solid #30363d', borderRadius:12,
                       overflow:'hidden', marginBottom:16 }}>
          <div style={{ padding:'10px 16px', borderBottom:'1px solid #21262d',
                         fontSize:11, fontWeight:700, color:'#8b949e',
                         textTransform:'uppercase', letterSpacing:'.7px' }}>
            📈 Open Positions ({pos.length})
          </div>
          {pos.map((p: any, i: number) => {
            const pc = p.pnl>=0?'#3fb950':'#f85149';
            const pnlPct = p.margin ? (p.pnl/p.margin*100) : 0;
            return (
              <div key={i} style={{ padding:'12px 16px', borderBottom: i<pos.length-1 ? '1px solid #21262d' : 'none' }}>
                <div style={{ display:'flex', justifyContent:'space-between', alignItems:'center', marginBottom:8 }}>
                  <div style={{ display:'flex', alignItems:'center', gap:8 }}>
                    <span style={{ fontSize:15, fontWeight:800 }}>{p.symbol.replace('USDT','/USDT')}</span>
                    <span style={{ fontSize:10, fontWeight:800, padding:'2px 6px', borderRadius:4,
                      border:`1px solid ${p.side==='SHORT'?'rgba(248,81,73,.4)':'rgba(63,185,80,.4)'}`,
                      color: p.side==='SHORT'?'#f85149':'#3fb950',
                      background: p.side==='SHORT'?'rgba(248,81,73,.1)':'rgba(63,185,80,.1)' }}>
                      {p.side}
                    </span>
                    <span style={{ fontSize:10, color:'#8b949e' }}>{p.leverage}x · {p.timeframe} · {p.confidence}%</span>
                  </div>
                  <div style={{ textAlign:'right' }}>
                    <div style={{ fontSize:16, fontWeight:900, color:pc }}>{p.pnl>=0?'+':''}${p.pnl.toFixed(4)}</div>
                    <div style={{ fontSize:10, color:pc }}>{pnlPct>=0?'+':''}{ pnlPct.toFixed(1)}% margin</div>
                  </div>
                </div>
                <div style={{ display:'grid', gridTemplateColumns:'repeat(4,1fr)', gap:6, marginBottom:8 }}>
                  {[['Entry',`$${fmtP(p.entry)}`],['Mark',`$${fmtP(p.mark)}`],['Margin',`$${p.margin}`],['Notional',`$${p.notional}`]].map(([l,v])=>(
                    <div key={l} style={{ background:'#0d1117', borderRadius:6, padding:'6px 8px',
                                           border:'1px solid #21262d', textAlign:'center' }}>
                      <div style={{ fontSize:9, color:'#484f58' }}>{l}</div>
                      <div style={{ fontSize:11, fontWeight:600, color:'#e6edf3', marginTop:2 }}>{v}</div>
                    </div>
                  ))}
                </div>
                <div style={{ display:'grid', gridTemplateColumns:'repeat(3,1fr)', gap:6, marginBottom:8 }}>
                  {[['🛑 SL',fmtP(p.sl),'#f85149'],['✅ TP',fmtP(p.tp),'#3fb950'],['🎯 Trail',fmtP(p.trailAct),'#26a69a']].map(([l,v,c])=>(
                    <div key={String(l)} style={{ borderRadius:6, padding:'7px 10px',
                      border:`1px solid ${String(c)}44`,
                      background:`${String(c)}11`, textAlign:'center' }}>
                      <div style={{ fontSize:9, fontWeight:700, color:String(c) }}>{l}</div>
                      <div style={{ fontSize:12, fontWeight:800, color:String(c), marginTop:2 }}>${v}</div>
                    </div>
                  ))}
                </div>
                <div style={{ display:'flex', justifyContent:'space-between', alignItems:'center', marginBottom:6 }}>
                  <span style={{ fontSize:10, color: p.trail_active?'#3fb950':'#26a69a', fontWeight:600 }}>
                    {p.trail_active ? '🎯 Trailing active' : '🛡️ Auto SL/TP active'}
                  </span>
                </div>
                <button onClick={() => closePos(p.symbol)}
                  style={{ width:'100%', padding:'6px', background:'rgba(248,81,73,.1)',
                    border:'1px solid rgba(248,81,73,.3)', borderRadius:6,
                    color:'#f85149', fontSize:11, fontWeight:700, cursor:'pointer' }}>
                  Close at Market
                </button>
              </div>
            );
          })}
        </div>
      )}

      {/* Trade history */}
      {hist.length > 0 && (
        <div style={{ background:'#161b22', border:'1px solid #30363d', borderRadius:12, overflow:'hidden' }}>
          <div style={{ padding:'10px 16px', borderBottom:'1px solid #21262d',
                         fontSize:11, fontWeight:700, color:'#8b949e',
                         textTransform:'uppercase', letterSpacing:'.7px', display:'flex',
                         justifyContent:'space-between' }}>
            <span>📋 Closed Trades</span>
            <span style={{ color:'#484f58' }}>{hist.length} trades</span>
          </div>
          <div style={{ padding:'0 16px' }}>
            {hist.slice(0,15).map((t: any, i: number) => {
              const tc = t.pnl>=0?'#3fb950':'#f85149';
              return (
                <div key={i} style={{ display:'flex', alignItems:'center', gap:8,
                                       padding:'8px 0', borderBottom: i<Math.min(hist.length,15)-1 ? '1px solid #21262d' : 'none' }}>
                  <span style={{ fontSize:13 }}>{t.result==='WIN'?'✅':'🔴'}</span>
                  <span style={{ fontSize:12, fontWeight:700, color:'#e6edf3', width:60 }}>{(t.symbol||'').replace('USDT','')}</span>
                  <span style={{ fontSize:10, color:'#8b949e', width:20 }}>{t.side==='SHORT'?'S':'L'}</span>
                  <span style={{ fontSize:10, color:'#484f58', width:24 }}>{t.timeframe}</span>
                  <span style={{ fontSize:11, color:'#8b949e', flex:1 }}>${fmtP(t.entry||0)}</span>
                  <span style={{ fontSize:10, color:'#30363d' }}>→</span>
                  <span style={{ fontSize:11, color:'#e6edf3', flex:1 }}>${fmtP(t.exit||0)}</span>
                  <span style={{ fontSize:12, fontWeight:800, width:70, textAlign:'right', color:tc }}>
                    {t.pnl>=0?'+':''}${(t.pnl||0).toFixed(3)}
                  </span>
                  <span style={{ fontSize:10, width:48, textAlign:'right', color:tc }}>
                    {t.pnl_pct != null ? `${t.pnl_pct>=0?'+':''}${t.pnl_pct.toFixed(1)}%` : ''}
                  </span>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
};

export default PerformancePage;
