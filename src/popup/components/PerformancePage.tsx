import React, { useState, useEffect, useCallback } from "react";
import browser from "webextension-polyfill";
import type { SignalOutcome, PerformanceStats, OutcomeStatus } from "../../shared/types";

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
  if (diff < 3600000) return Math.floor(diff/60000) + "m ago";
  if (diff < 86400000) return Math.floor(diff/3600000) + "h ago";
  return Math.floor(diff/86400000) + "d ago";
}
function winRateColor(wr: number): string {
  if (wr >= 65) return "#26a69a";
  if (wr >= 50) return "#ff9800";
  return "#ef5350";
}
function statusBadge(s: OutcomeStatus): React.ReactElement {
  const cfg: Record<OutcomeStatus, { label: string; bg: string; color: string }> = {
    WIN:     { label: "✅ WIN",     bg: "rgba(38,166,154,0.15)", color: "#26a69a" },
    LOSS:    { label: "❌ LOSS",    bg: "rgba(239,83,80,0.15)",  color: "#ef5350" },
    PENDING: { label: "⏳ PENDING", bg: "rgba(88,166,255,0.12)", color: "#58a6ff" },
    EXPIRED: { label: "⏱ EXPIRED", bg: "rgba(72,79,88,0.3)",    color: "#8b949e" },
  };
  const c = cfg[s];
  return (
    <span style={{ fontSize:11, fontWeight:700, padding:"2px 8px", borderRadius:4, background:c.bg, color:c.color }}>
      {c.label}
    </span>
  );
}

// ─── Stat Card ─────────────────────────────────────────────────────────────────

const StatCard: React.FC<{ label: string; value: string | number; sub?: string; color?: string; large?: boolean }> =
  ({ label, value, sub, color, large }) => (
  <div style={{
    background:"#1c2128", border:"1px solid #30363d", borderRadius:10,
    padding: large ? "20px 24px" : "14px 18px",
    display:"flex", flexDirection:"column", gap:4,
  }}>
    <div style={{ fontSize:11, color:"#8b949e", textTransform:"uppercase", letterSpacing:"0.6px" }}>{label}</div>
    <div style={{ fontSize: large ? 36 : 24, fontWeight:800, color: color ?? "#e6edf3", lineHeight:1 }}>
      {value}
    </div>
    {sub && <div style={{ fontSize:11, color:"#8b949e" }}>{sub}</div>}
  </div>
);

// ─── Mini bar ─────────────────────────────────────────────────────────────────

const WinRateBar: React.FC<{ wins: number; losses: number }> = ({ wins, losses }) => {
  const total = wins + losses;
  if (total === 0) return <span style={{fontSize:11,color:"#484f58"}}>no data</span>;
  const wr = Math.round((wins / total) * 100);
  const wPct = (wins / total) * 100;
  return (
    <div style={{ display:"flex", alignItems:"center", gap:6 }}>
      <div style={{ flex:1, height:6, borderRadius:3, background:"#21262d", overflow:"hidden" }}>
        <div style={{ width:`${wPct}%`, height:"100%", background: winRateColor(wr), borderRadius:3 }} />
      </div>
      <span style={{ fontSize:12, fontWeight:700, color: winRateColor(wr), minWidth:36 }}>{wr}%</span>
      <span style={{ fontSize:10, color:"#484f58" }}>{wins}W/{losses}L</span>
    </div>
  );
};

// ─── Equity Curve (SVG) ───────────────────────────────────────────────────────

const EquityCurve: React.FC<{ data: { date: string; cumR: number }[] }> = ({ data }) => {
  if (data.length < 2) {
    return (
      <div style={{ height:140, display:"flex", alignItems:"center", justifyContent:"center", color:"#484f58", fontSize:13 }}>
        Not enough data yet — needs at least 2 resolved signals
      </div>
    );
  }
  const W = 800, H = 140, PAD = 20;
  const minR = Math.min(0, ...data.map(d => d.cumR));
  const maxR = Math.max(1, ...data.map(d => d.cumR));
  const range = maxR - minR || 1;
  const pts = data.map((d, i) => ({
    x: PAD + (i / (data.length - 1)) * (W - PAD * 2),
    y: (H - PAD) - ((d.cumR - minR) / range) * (H - PAD * 2),
  }));
  const pathD = pts.map((p, i) => `${i === 0 ? "M" : "L"} ${p.x.toFixed(1)} ${p.y.toFixed(1)}`).join(" ");
  const areaD = pathD + ` L ${pts[pts.length-1].x.toFixed(1)} ${H-PAD} L ${pts[0].x.toFixed(1)} ${H-PAD} Z`;
  const zero = (H - PAD) - ((0 - minR) / range) * (H - PAD * 2);
  const lastR = data[data.length-1].cumR;
  const color = lastR >= 0 ? "#26a69a" : "#ef5350";

  return (
    <svg width="100%" viewBox={`0 0 ${W} ${H}`} style={{ display:"block" }}>
      <line x1={PAD} y1={zero.toFixed(1)} x2={W-PAD} y2={zero.toFixed(1)}
        stroke="#30363d" strokeWidth="1" strokeDasharray="4,4" />
      <path d={areaD} fill={color} opacity="0.08" />
      <path d={pathD} fill="none" stroke={color} strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
      {pts.filter((_,i) => i === 0 || i === pts.length-1).map((p, i) => (
        <circle key={i} cx={p.x.toFixed(1)} cy={p.y.toFixed(1)} r="4" fill={color} />
      ))}
      <text x={PAD} y={H-4} fill="#484f58" fontSize="10">{data[0].date}</text>
      <text x={W-PAD} y={H-4} fill="#484f58" fontSize="10" textAnchor="end">{data[data.length-1].date}</text>
      <text x={W-PAD} y={pts[pts.length-1].y-8} fill={color} fontSize="11" fontWeight="700" textAnchor="end">
        {lastR >= 0 ? "+" : ""}{lastR.toFixed(1)}R
      </text>
    </svg>
  );
};

// ─── Signal History Row ───────────────────────────────────────────────────────

const HistoryRow: React.FC<{ o: SignalOutcome; idx: number }> = ({ o, idx }) => {
  const [expanded, setExpanded] = useState(false);
  const s = o.signal;
  const isLong = s.type === "LONG";
  const sideColor = isLong ? "#26a69a" : "#ef5350";
  const tierIcons: Record<string, string> = { GOLDEN:"🏆", SILVER:"🥈", NORMAL:"⚡" };

  return (
    <>
      <tr
        style={{ background: idx % 2 === 0 ? "#0d1117" : "#111820", cursor:"pointer" }}
        onClick={() => setExpanded(e => !e)}
      >
        <td style={{ padding:"10px 12px", fontSize:13, fontWeight:700, color:sideColor }}>
          {isLong ? "▲" : "▼"} {s.type}
        </td>
        <td style={{ padding:"10px 12px", fontSize:12, fontWeight:600 }}>
          {s.pair.replace("USDT","")}<span style={{ color:"#484f58" }}>/USDT</span>
        </td>
        <td style={{ padding:"10px 12px", fontSize:11, color:"#8b949e" }}>{s.timeframe.toUpperCase()}</td>
        <td style={{ padding:"10px 12px" }}>
          <span style={{ fontSize:11 }}>{tierIcons[s.tier ?? "NORMAL"]} {s.tier}</span>
        </td>
        <td style={{ padding:"10px 12px" }}>{statusBadge(o.status)}</td>
        <td style={{ padding:"10px 12px", fontSize:12, fontVariantNumeric:"tabular-nums" }}>
          ${fmtPrice(s.entry)}
        </td>
        <td style={{ padding:"10px 12px", fontSize:12, color:"#ef5350", fontVariantNumeric:"tabular-nums" }}>
          ${fmtPrice(s.stopLoss)}
        </td>
        <td style={{ padding:"10px 12px", fontSize:12, color:"#26a69a", fontVariantNumeric:"tabular-nums" }}>
          ${fmtPrice(s.takeProfit)}
        </td>
        <td style={{ padding:"10px 12px", fontSize:12 }}>
          1:{s.riskReward}
        </td>
        <td style={{ padding:"10px 12px", fontSize:11, color:"#26a69a", fontVariantNumeric:"tabular-nums" }}>
          {s.trailActivate && s.trailActivate > 0
            ? `$${fmtPrice(s.trailActivate)}`
            : <span style={{ color:"#484f58" }}>—</span>}
        </td>
        <td style={{ padding:"10px 12px", fontSize:12, fontWeight:700,
          color: o.status==="WIN" ? "#26a69a" : o.status==="LOSS" ? "#ef5350" : "#8b949e" }}>
          {o.rrAchieved !== undefined ? (o.rrAchieved >= 0 ? "+" : "") + o.rrAchieved + "R" : "—"}
        </td>
        <td style={{ padding:"10px 12px", fontSize:11, color:"#484f58" }}>
          {s.confidence}%
        </td>
        <td style={{ padding:"10px 12px", fontSize:11, color:"#484f58" }}>
          {fmtAge(o.openedAt)}
        </td>
        <td style={{ padding:"10px 12px", fontSize:11, color:"#484f58" }}>
          {o.source === "backtest" ? "📊 BT" : "🔴 Live"}
        </td>
        <td style={{ padding:"10px 12px", fontSize:11, color:"#58a6ff" }}>
          {expanded ? "▲" : "▼"}
        </td>
      </tr>
      {expanded && (
        <tr style={{ background:"#161b22" }}>
          <td colSpan={15} style={{ padding:"12px 16px" }}>
            <div style={{ display:"grid", gridTemplateColumns:"1fr 1fr 1fr", gap:16, marginBottom:10 }}>
              <div>
                <div style={{ fontSize:10, color:"#484f58", marginBottom:4 }}>OPENED</div>
                <div style={{ fontSize:12 }}>{fmtTime(o.openedAt)}</div>
              </div>
              {o.closedAt && (
                <div>
                  <div style={{ fontSize:10, color:"#484f58", marginBottom:4 }}>CLOSED</div>
                  <div style={{ fontSize:12 }}>{fmtTime(o.closedAt)}</div>
                </div>
              )}
              {o.closePrice && (
                <div>
                  <div style={{ fontSize:10, color:"#484f58", marginBottom:4 }}>CLOSE PRICE</div>
                  <div style={{ fontSize:12 }}>${fmtPrice(o.closePrice)}</div>
                </div>
              )}
              {o.maxRunup !== undefined && (
                <div>
                  <div style={{ fontSize:10, color:"#484f58", marginBottom:4 }}>MAX RUNUP</div>
                  <div style={{ fontSize:12, color:"#26a69a" }}>+{o.maxRunup}R</div>
                </div>
              )}
              {o.maxDrawdown !== undefined && (
                <div>
                  <div style={{ fontSize:10, color:"#484f58", marginBottom:4 }}>MAX DRAWDOWN</div>
                  <div style={{ fontSize:12, color:"#ef5350" }}>-{o.maxDrawdown}R</div>
                </div>
              )}
            </div>
            <div style={{ fontSize:10, color:"#484f58", marginBottom:4 }}>SIGNAL REASONS</div>
            <div style={{ display:"flex", flexWrap:"wrap", gap:4 }}>
              {s.reasons.map((r, i) => (
                <span key={i} style={{ fontSize:11, background:"#1c2128", border:"1px solid #30363d", borderRadius:4, padding:"2px 6px", color:"#8b949e" }}>
                  {r}
                </span>
              ))}
            </div>

            {/* Trailing stop info */}
            {s.trailActivate && s.trailActivate > 0 && (
              <div style={{ marginTop:8, padding:"6px 10px", borderRadius:6,
                background:"rgba(38,166,154,0.08)", border:"1px solid rgba(38,166,154,0.25)" }}>
                <span style={{ fontSize:10, color:"#26a69a", fontWeight:700 }}>🎯 TRAILING STOP: </span>
                <span style={{ fontSize:11, color:"#8b949e" }}>
                  Activates @ ${fmtPrice(s.trailActivate)} (+{s.trailActivateR ?? 0.5}R) ·
                  trails {s.trailDistanceR ?? 0.35}R below peak
                </span>
              </div>
            )}

            {/* Patterns */}
            {(s.indicators as any)?.patterns?.length > 0 && (
              <div style={{ marginTop:8 }}>
                <div style={{ fontSize:10, color:"#484f58", marginBottom:4 }}>REVERSAL PATTERNS</div>
                <div style={{ display:"flex", flexWrap:"wrap", gap:4 }}>
                  {((s.indicators as any).patterns as string[]).map((p, i) => (
                    <span key={i} style={{ fontSize:11, background:"rgba(88,166,255,0.1)",
                      border:"1px solid rgba(88,166,255,0.25)", borderRadius:4, padding:"2px 6px", color:"#79c0ff" }}>
                      {p}
                    </span>
                  ))}
                </div>
              </div>
            )}

            {/* FVG */}
            {(s.indicators as any)?.fvg && (
              <div style={{ marginTop:6, fontSize:11, padding:"4px 8px", borderRadius:4,
                background:"rgba(210,168,255,0.08)", border:"1px solid rgba(210,168,255,0.2)", color:"#d2a8ff" }}>
                {(s.indicators as any).fvg}
              </div>
            )}

            {/* RSI multi-TF */}
            {s.indicators?.rsi !== undefined && (
              <div style={{ marginTop:6, display:"flex", gap:10, flexWrap:"wrap" }}>
                <span style={{ fontSize:11, color:"#8b949e" }}>
                  RSI: <strong style={{ color: s.indicators.rsi < 35 ? "#ff7b72" : "#8b949e" }}>{s.indicators.rsi}</strong>
                </span>
                {(s.indicators as any).rsi_4h && (
                  <span style={{ fontSize:11, color:"#8b949e" }}>
                    4H: <strong style={{ color: (s.indicators as any).rsi_4h < 40 ? "#ff7b72" : "#8b949e" }}>{(s.indicators as any).rsi_4h}</strong>
                  </span>
                )}
                {(s.indicators as any).rsi_1d && (
                  <span style={{ fontSize:11, color:"#8b949e" }}>
                    1D: <strong>{(s.indicators as any).rsi_1d}</strong>
                  </span>
                )}
              </div>
            )}

            {s.indicators?.emaStack && (
              <div style={{ marginTop:6, fontSize:11, color:"#484f58", fontFamily:"monospace" }}>
                {s.indicators.emaStack}
              </div>
            )}
          </td>
        </tr>
      )}
    </>
  );
};

// ─── Breakdown Table ───────────────────────────────────────────────────────────

const BreakdownTable: React.FC<{
  title: string;
  data: Record<string, { wins: number; losses: number; winRate: number }>;
  labelMap?: Record<string, string>;
}> = ({ title, data, labelMap }) => {
  const rows = Object.entries(data).sort((a, b) => b[1].winRate - a[1].winRate);
  if (rows.length === 0) return null;
  return (
    <div style={{ background:"#1c2128", border:"1px solid #30363d", borderRadius:10, overflow:"hidden" }}>
      <div style={{ padding:"12px 16px", fontSize:12, fontWeight:700, color:"#8b949e",
        textTransform:"uppercase", letterSpacing:"0.6px", borderBottom:"1px solid #30363d" }}>
        {title}
      </div>
      <table style={{ width:"100%", borderCollapse:"collapse" }}>
        <thead>
          <tr style={{ background:"#161b22" }}>
            <th style={{ padding:"8px 12px", fontSize:11, color:"#484f58", textAlign:"left", fontWeight:600 }}>Name</th>
            <th style={{ padding:"8px 12px", fontSize:11, color:"#484f58", textAlign:"left", fontWeight:600 }}>Win Rate</th>
            <th style={{ padding:"8px 12px", fontSize:11, color:"#484f58", textAlign:"right", fontWeight:600 }}>Signals</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(([k, v], i) => (
            <tr key={k} style={{ borderTop:"1px solid #21262d", background: i%2===0?"transparent":"#111820" }}>
              <td style={{ padding:"8px 12px", fontSize:13, fontWeight:600 }}>
                {labelMap?.[k] ?? k}
              </td>
              <td style={{ padding:"8px 12px", minWidth:160 }}>
                <WinRateBar wins={v.wins} losses={v.losses} />
              </td>
              <td style={{ padding:"8px 12px", fontSize:12, color:"#8b949e", textAlign:"right" }}>
                {v.wins + v.losses}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};

// ─── Main Performance Page ────────────────────────────────────────────────────

type FilterType = "ALL" | "WIN" | "LOSS" | "PENDING" | "EXPIRED";
type SortKey   = "time" | "rr" | "conf" | "pair";

const PYTHON_ENGINE_URL = 'http://localhost:8732';

const PerformancePage: React.FC = () => {
  const [stats, setStats]       = useState<PerformanceStats | null>(null);
  const [outcomes, setOutcomes] = useState<SignalOutcome[]>([]);
  const [loading, setLoading]   = useState(true);
  const [backtesting, setBT]    = useState(false);
  const [btResult, setBTResult] = useState<string>("");
  const [filter, setFilter]     = useState<FilterType>("ALL");
  const [sortKey, setSortKey]   = useState<SortKey>("time");
  const [sortDir, setSortDir]   = useState<"asc"|"desc">("desc");
  const [search, setSearch]     = useState("");
  const [activeSection, setSection] = useState<"overview"|"breakdown"|"history">("overview");
  const [engineStats, setEngineStats] = useState<any>(null);

  // Load from extension background AND Python engine
  const load = useCallback(async () => {
    try {
      // Load from extension background (locally tracked signals)
      const resp = await browser.runtime.sendMessage({ type: "GET_PERFORMANCE" }) as any;
      if (resp?.stats)    setStats(resp.stats);
      if (resp?.outcomes) setOutcomes(resp.outcomes);

      // Also fetch live stats from Python engine directly
      try {
        const r = await fetch(`${PYTHON_ENGINE_URL}/performance`, { signal: AbortSignal.timeout(3000) });
        if (r.ok) {
          const d = await r.json();
          setEngineStats(d);
        }
      } catch { /* engine offline */ }

    } catch (e) {
      console.error("Failed to load performance:", e);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const runBacktest = async () => {
    setBT(true); setBTResult("⏳ Syncing from Python engine...");
    try {
      const r = await browser.runtime.sendMessage({ type: "RUN_BACKTEST" }) as any;
      setBTResult(r.success
        ? `✅ Synced ${r.added} signals from Python engine (RSI Confluence + Trailing Stop)`
        : `❌ Error: ${r.error}`);
      await load();
    } catch (e) {
      setBTResult(`❌ Error: ${String(e)}`);
    } finally {
      setBT(false);
    }
  };

  const clearData = async () => {
    if (!confirm("Clear all performance data? This cannot be undone.")) return;
    // Clear extension local storage outcomes
    await browser.runtime.sendMessage({ type: "CLEAR_PERFORMANCE" });
    // Also clear recentSignals cache so old signals don't re-populate
    await browser.storage.local.remove(['signalOutcomes', 'recentSignals', 'urgentSignal']);
    setStats(null); setOutcomes([]); setBTResult(""); setEngineStats(null);
    // Reload fresh from clean engine DB
    setTimeout(() => load(), 500);
  };

  // Filter + sort outcomes — only show >=70% confidence
  const filtered = outcomes
    .filter(o => (o.signal.confidence ?? 0) >= 70)          // ← min 70% conf
    .filter(o => (o.source ?? 'live') !== 'test')           // ← exclude test signals
    .filter(o => filter === "ALL" || o.status === filter)
    .filter(o => !search || o.signal.pair.toLowerCase().includes(search.toLowerCase()) || o.signal.type.toLowerCase().includes(search.toLowerCase()))
    .sort((a, b) => {
      let diff = 0;
      if (sortKey === "time")  diff = (a.openedAt ?? 0) - (b.openedAt ?? 0);
      if (sortKey === "rr")    diff = (a.rrAchieved ?? 0) - (b.rrAchieved ?? 0);
      if (sortKey === "conf")  diff = a.signal.confidence - b.signal.confidence;
      if (sortKey === "pair")  diff = a.signal.pair.localeCompare(b.signal.pair);
      return sortDir === "desc" ? -diff : diff;
    });

  const toggleSort = (key: SortKey) => {
    if (sortKey === key) setSortDir(d => d === "asc" ? "desc" : "asc");
    else { setSortKey(key); setSortDir("desc"); }
  };

  if (loading) {
    return (
      <div style={{ display:"flex", alignItems:"center", justifyContent:"center", height:"100vh", flexDirection:"column", gap:16 }}>
        <div style={{ width:40, height:40, border:"3px solid #30363d", borderTopColor:"#58a6ff", borderRadius:"50%", animation:"spin 0.8s linear infinite" }} />
        <div style={{ color:"#8b949e", fontSize:14 }}>Loading performance data...</div>
        <style>{`@keyframes spin { to { transform: rotate(360deg); } }`}</style>
      </div>
    );
  }

  const noData = !stats || stats.totalSignals === 0;

  return (
    <div style={{ maxWidth:1200, margin:"0 auto", padding:"24px 20px", minHeight:"100vh" }}>
      {/* Header */}
      <div style={{ display:"flex", alignItems:"center", justifyContent:"space-between", marginBottom:24, flexWrap:"wrap", gap:12 }}>
        <div>
          <h1 style={{ fontSize:26, fontWeight:800, letterSpacing:"-0.5px" }}>
            📊 Signal Performance
          </h1>
          <div style={{ fontSize:13, color:"#8b949e", marginTop:4 }}>
            {stats ? `${stats.totalSignals} total signals · Last 30 days` : "No data yet"}
          </div>
        </div>
        <div style={{ display:"flex", gap:8, flexWrap:"wrap" }}>
          <button onClick={runBacktest} disabled={backtesting} style={{
            padding:"8px 16px", borderRadius:6, border:"1px solid #30363d",
            background: backtesting ? "#161b22" : "#1c2128", color: backtesting ? "#484f58" : "#e6edf3",
            cursor: backtesting ? "not-allowed" : "pointer", fontSize:13, fontWeight:600,
          }}>
            {backtesting ? "⏳ Syncing..." : "� Sync from Engine"}
          </button>
          <button onClick={load} style={{
            padding:"8px 16px", borderRadius:6, border:"1px solid #30363d",
            background:"#1c2128", color:"#e6edf3", cursor:"pointer", fontSize:13,
          }}>🔄 Refresh</button>
          <button onClick={clearData} style={{
            padding:"8px 16px", borderRadius:6, border:"1px solid #ef535040",
            background:"rgba(239,83,80,0.08)", color:"#ef5350", cursor:"pointer", fontSize:13,
          }}>🗑 Clear</button>
        </div>
      </div>

      {btResult && (
        <div style={{ background:"#1c2128", border:"1px solid #30363d", borderRadius:8, padding:"10px 14px", marginBottom:20, fontSize:13, color:"#8b949e" }}>
          {btResult}
        </div>
      )}

      {noData ? (
        <div style={{ textAlign:"center", padding:"60px 20px" }}>
          <div style={{ fontSize:64, marginBottom:16, opacity:0.4 }}>📊</div>
          <div style={{ fontSize:18, fontWeight:700, marginBottom:8 }}>No performance data yet</div>
          <div style={{ fontSize:14, color:"#8b949e", marginBottom:24, maxWidth:400, margin:"0 auto 24px" }}>
            Signals generating now will be tracked automatically. Run a backtest to see historical accuracy from the last 30 days.
          </div>
          <button onClick={runBacktest} disabled={backtesting} style={{
            padding:"12px 24px", borderRadius:8, border:"none",
            background:"#58a6ff", color:"#0d1117", cursor:"pointer", fontSize:14, fontWeight:700,
          }}>
            {backtesting ? "⏳ Syncing from engine..." : "� Sync from Engine"}
          </button>
        </div>
      ) : (
        <>
          {/* Section nav */}
          <div style={{ display:"flex", gap:4, marginBottom:24, background:"#161b22", padding:4, borderRadius:8, width:"fit-content" }}>
            {(["overview","breakdown","history"] as const).map(s => (
              <button key={s} onClick={() => setSection(s)} style={{
                padding:"6px 16px", borderRadius:6, border:"none",
                background: activeSection===s ? "#21262d" : "transparent",
                color: activeSection===s ? "#e6edf3" : "#8b949e",
                cursor:"pointer", fontSize:13, fontWeight: activeSection===s ? 600 : 400,
                textTransform:"capitalize",
              }}>{s}</button>
            ))}
          </div>

          {/* ── OVERVIEW ─────────────────────────────────────────────────── */}
          {activeSection === "overview" && (
            <div style={{ display:"flex", flexDirection:"column", gap:20 }}>

              {/* ── Python Engine Live Stats ── */}
              {engineStats && (
                <div style={{
                  background:"rgba(38,166,154,0.08)", border:"1px solid rgba(38,166,154,0.3)",
                  borderRadius:10, padding:"14px 18px",
                }}>
                  <div style={{ fontSize:11, color:"#26a69a", fontWeight:700, textTransform:"uppercase", letterSpacing:"0.6px", marginBottom:10 }}>
                    🐍 Python Engine — RSI Confluence + EMA200 + Trailing Stop (Live)
                  </div>
                  <div style={{ display:"grid", gridTemplateColumns:"repeat(auto-fit, minmax(120px, 1fr))", gap:12 }}>
                    {[
                      { label:"Total",         value: engineStats.total },
                      { label:"Wins",          value: engineStats.wins,           color:"#26a69a" },
                      { label:"Losses",        value: engineStats.losses,         color:"#ef5350" },
                      { label:"Pending",       value: engineStats.pending ?? 0,   color:"#58a6ff" },
                      { label:"Win Rate",      value: `${engineStats.win_rate}%`, color: engineStats.win_rate >= 50 ? "#26a69a" : "#ff9800" },
                      { label:"Avg R:R Win",   value: `1:${engineStats.avg_rr_win}`,  color:"#26a69a" },
                      { label:"Profit Factor", value: engineStats.profit_factor,  color: engineStats.profit_factor >= 1 ? "#26a69a" : "#ef5350" },
                    ].map(({ label, value, color }) => (
                      <div key={label}>
                        <div style={{ fontSize:10, color:"#484f58", marginBottom:3 }}>{label}</div>
                        <div style={{ fontSize:18, fontWeight:800, color: color ?? "#e6edf3" }}>{value}</div>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Top stats row */}
              <div style={{ display:"grid", gridTemplateColumns:"repeat(auto-fit, minmax(160px, 1fr))", gap:12 }}>
                <StatCard large label="Win Rate"
                  value={`${stats!.winRate}%`}
                  sub={`${stats!.wins}W / ${stats!.losses}L`}
                  color={winRateColor(stats!.winRate)} />
                <StatCard label="Total Signals"     value={stats!.totalSignals}  sub={`${stats!.pending} pending`} />
                <StatCard label="Avg R:R Target"    value={`1:${stats!.avgRRTarget}`}   sub="planned at entry" />
                <StatCard label="Avg R:R Achieved"  value={`1:${stats!.avgRRAchieved}`} sub="actual w/ trailing" color="#26a69a" />
                <StatCard label="Profit Factor"     value={stats!.profitFactor}  sub="wins / losses (R)" color={stats!.profitFactor >= 1.5 ? "#26a69a" : "#ef5350"} />
                <StatCard label="Avg Confidence"    value={`${stats!.avgConfidence}%`}  sub="signal score" />
              </div>

              {/* Best performers */}
              <div style={{ display:"grid", gridTemplateColumns:"repeat(3,1fr)", gap:12 }}>
                {[
                  { label:"🏆 Best Pair",        value: stats!.bestPair.replace("USDT","") },
                  { label:"⏱ Best Timeframe",    value: stats!.bestTimeframe.toUpperCase() },
                  { label:"💎 Best Tier",         value: stats!.bestTier },
                ].map(({ label, value }) => (
                  <div key={label} style={{ background:"#1c2128", border:"1px solid #30363d", borderRadius:10, padding:"14px 18px" }}>
                    <div style={{ fontSize:11, color:"#8b949e", marginBottom:6 }}>{label}</div>
                    <div style={{ fontSize:20, fontWeight:800, color:"#ffd700" }}>{value}</div>
                  </div>
                ))}
              </div>

              {/* Equity curve */}
              <div style={{ background:"#1c2128", border:"1px solid #30363d", borderRadius:10, padding:"16px 20px" }}>
                <div style={{ fontSize:12, fontWeight:700, color:"#8b949e", textTransform:"uppercase", letterSpacing:"0.6px", marginBottom:12 }}>
                  Cumulative R Equity Curve
                </div>
                <EquityCurve data={stats!.equityCurve} />
              </div>

              {/* Status breakdown */}
              <div style={{ display:"grid", gridTemplateColumns:"repeat(4,1fr)", gap:8 }}>
                {([
                  { label:"✅ Wins",    value: stats!.wins,    color:"#26a69a" },
                  { label:"❌ Losses",  value: stats!.losses,  color:"#ef5350" },
                  { label:"⏳ Pending", value: stats!.pending, color:"#58a6ff" },
                  { label:"⏱ Expired", value: stats!.expired, color:"#484f58" },
                ]).map(({ label, value, color }) => (
                  <div key={label} style={{ background:"#1c2128", border:"1px solid #30363d", borderRadius:8, padding:"12px 14px", textAlign:"center" }}>
                    <div style={{ fontSize:22, fontWeight:800, color }}>{value}</div>
                    <div style={{ fontSize:11, color:"#8b949e", marginTop:2 }}>{label}</div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* ── BREAKDOWN ────────────────────────────────────────────────── */}
          {activeSection === "breakdown" && (
            <div style={{ display:"grid", gridTemplateColumns:"repeat(auto-fit, minmax(320px, 1fr))", gap:16 }}>
              <BreakdownTable title="By Pair" data={stats!.byPair}
                labelMap={Object.fromEntries(Object.keys(stats!.byPair).map(k => [k, k.replace("USDT","") + "/USDT"]))} />
              <BreakdownTable title="By Timeframe" data={stats!.byTimeframe} />
              <BreakdownTable title="By Tier" data={stats!.byTier} />
              <BreakdownTable title="By Direction" data={stats!.byType} />
            </div>
          )}

          {/* ── HISTORY ──────────────────────────────────────────────────── */}
          {activeSection === "history" && (
            <div>
              {/* Filters + search */}
              <div style={{ display:"flex", gap:8, marginBottom:16, flexWrap:"wrap", alignItems:"center" }}>
                <input
                  placeholder="Search pair or type..."
                  value={search}
                  onChange={e => setSearch(e.target.value)}
                  style={{ padding:"6px 12px", background:"#1c2128", border:"1px solid #30363d", borderRadius:6,
                    color:"#e6edf3", fontSize:13, outline:"none", width:200 }}
                />
                {(["ALL","WIN","LOSS","PENDING","EXPIRED"] as FilterType[]).map(f => (
                  <button key={f} onClick={() => setFilter(f)} style={{
                    padding:"5px 12px", borderRadius:6, border:"1px solid " + (filter===f ? "#58a6ff" : "#30363d"),
                    background: filter===f ? "rgba(88,166,255,0.12)" : "#1c2128",
                    color: filter===f ? "#58a6ff" : "#8b949e",
                    cursor:"pointer", fontSize:12, fontWeight: filter===f ? 700 : 400,
                  }}>{f}</button>
                ))}
                <span style={{ marginLeft:"auto", fontSize:12, color:"#484f58" }}>
                  {filtered.length} signals
                </span>
              </div>

              {/* Table */}
              <div style={{ overflowX:"auto", borderRadius:10, border:"1px solid #30363d" }}>
                <table style={{ width:"100%", borderCollapse:"collapse", fontSize:13 }}>
                  <thead>
                    <tr style={{ background:"#161b22", borderBottom:"1px solid #30363d" }}>
                      {[
                        { key:"pair" as SortKey, label:"Direction" },
                        { key:"pair" as SortKey, label:"Pair" },
                        { key:null, label:"TF" },
                        { key:null, label:"Tier" },
                        { key:null, label:"Status" },
                        { key:null, label:"Entry" },
                        { key:null, label:"SL" },
                        { key:null, label:"TP" },
                        { key:null, label:"Trail @" },
                        { key:null, label:"Target R:R" },
                        { key:"rr" as SortKey, label:"Result" },
                        { key:"conf" as SortKey, label:"Conf%" },
                        { key:"time" as SortKey, label:"Age" },
                        { key:null, label:"Source" },
                        { key:null, label:"" },
                      ].map(({ key, label }, i) => (
                        <th key={i} onClick={() => key && toggleSort(key)}
                          style={{ padding:"10px 12px", textAlign:"left", fontSize:11,
                            color: key && sortKey===key ? "#58a6ff" : "#484f58",
                            fontWeight:600, cursor: key ? "pointer" : "default",
                            whiteSpace:"nowrap", userSelect:"none" }}>
                          {label}{key && sortKey===key ? (sortDir==="desc"?" ↓":" ↑") : ""}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {filtered.length === 0 ? (
                      <tr><td colSpan={15} style={{ padding:32, textAlign:"center", color:"#484f58", fontSize:13 }}>
                        No signals match your filter
                      </td></tr>
                    ) : (
                      filtered.map((o, i) => <HistoryRow key={o.signal.id} o={o} idx={i} />)
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
};

export default PerformancePage;
