import React, { useState, useEffect, useCallback } from "react";
import browser from "webextension-polyfill";

// ─── Types ────────────────────────────────────────────────────────────────────

interface Signal {
  id: string;
  pair: string;
  timeframe: string;
  type: "LONG" | "SHORT";
  tier: string;
  confidence: number;
  entry: number;
  stopLoss: number;
  takeProfit: number;
  riskReward: number;
  timestamp: number;
  candleTime: number;
  status?: string;
  closePrice?: number;
  rr_achieved?: number;
  reasons?: string[];
  indicators?: Record<string, any>;
  // raw_signals extras
  ml_blocked?: number;
  ml_score?: number;
  strategy?: string;
}

interface DemoStats {
  balance: number;
  total_pnl: number;
  wins: number;
  losses: number;
  win_rate: number;
  total_trades?: number;
}

interface DemoPosition {
  pair: string;
  type: string;
  entry: number;
  size: number;
  pnl: number;
  status: string;
  opened_at?: number;
}

// ─── Helpers ──────────────────────────────────────────────────────────────────

const ENGINE_URL = "http://localhost:8732";

function price(p: number) {
  if (!p) return "—";
  if (p >= 1000) return "$" + p.toLocaleString("en-US", { maximumFractionDigits: 0 });
  if (p >= 1) return "$" + p.toFixed(4);
  return "$" + p.toFixed(6);
}

function age(ts: number) {
  const diff = Date.now() - ts;
  if (diff < 3_600_000) return Math.floor(diff / 60_000) + "m ago";
  if (diff < 86_400_000) return Math.floor(diff / 3_600_000) + "h ago";
  return Math.floor(diff / 86_400_000) + "d ago";
}

function wr_color(wr: number) {
  if (wr >= 60) return "#3fb950";
  if (wr >= 45) return "#d29922";
  return "#f85149";
}

function status_color(s?: string) {
  if (!s) return "#8b949e";
  if (s === "PENDING") return "#58a6ff";
  if (s === "WIN" || s === "TP_HIT") return "#3fb950";
  if (s === "LOSS" || s === "SL_HIT") return "#f85149";
  if (s === "INVALID") return "#484f58";
  return "#8b949e";
}

function status_label(s?: string) {
  if (!s || s === "PENDING") return "Open";
  if (s === "WIN" || s === "TP_HIT") return "✅ Win";
  if (s === "LOSS" || s === "SL_HIT") return "❌ Loss";
  if (s === "INVALID") return "Invalid";
  return s;
}

// ─── Global styles ────────────────────────────────────────────────────────────

const STYLES = `
  @keyframes fadeIn { from { opacity:0; transform:translateY(6px); } to { opacity:1; transform:none; } }
  @keyframes spin   { to { transform:rotate(360deg); } }

  .perf-root { font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif; background:#0d1117; color:#e6edf3; min-height:100%; }
  .perf-row  { display:flex; gap:12px; }
  .perf-col  { flex:1; min-width:0; }

  .card {
    background:#161b22; border:1px solid #30363d; border-radius:10px;
    padding:14px 16px; margin-bottom:12px; animation:fadeIn .25s ease both;
  }
  .card-title { font-size:11px; font-weight:700; color:#8b949e; text-transform:uppercase; letter-spacing:.6px; margin-bottom:10px; }

  .stat-big   { font-size:28px; font-weight:800; line-height:1; }
  .stat-label { font-size:11px; color:#8b949e; margin-top:3px; }

  .signal-row {
    display:grid; grid-template-columns:1fr auto; align-items:center;
    padding:9px 0; border-bottom:1px solid #21262d; gap:8px;
  }
  .signal-row:last-child { border-bottom:none; }
  .pair-name  { font-size:13px; font-weight:700; color:#e6edf3; }
  .pair-meta  { font-size:11px; color:#8b949e; margin-top:2px; }
  .ml-badge   { font-size:10px; font-weight:700; padding:2px 7px; border-radius:10px; white-space:nowrap; }

  .tab-bar { display:flex; gap:4px; margin-bottom:14px; background:#161b22; padding:4px; border-radius:8px; }
  .tab-btn {
    flex:1; padding:7px 10px; border:none; border-radius:6px; font-size:12px;
    font-weight:600; cursor:pointer; transition:all .15s;
  }
  .tab-btn.active   { background:#21262d; color:#e6edf3; }
  .tab-btn.inactive { background:transparent; color:#8b949e; }
  .tab-btn.inactive:hover { color:#c9d1d9; }

  .pill {
    display:inline-flex; align-items:center; gap:4px;
    font-size:10px; font-weight:700; padding:2px 8px; border-radius:10px;
  }
  .pill-long  { background:rgba(63,185,80,.15); color:#3fb950; }
  .pill-short { background:rgba(248,81,73,.15);  color:#f85149; }
  .pill-golden{ background:rgba(255,215,0,.12);  color:#ffd700; }
  .pill-silver{ background:rgba(139,148,158,.12);color:#c9d1d9; }

  .wr-bar { height:6px; border-radius:3px; background:#21262d; margin-top:5px; }
  .wr-fill{ height:100%; border-radius:3px; transition:width .4s; }

  .demo-pos { padding:8px 0; border-bottom:1px solid #21262d; }
  .demo-pos:last-child { border-bottom:none; }

  .spinner { width:18px; height:18px; border:2px solid #30363d; border-top-color:#58a6ff; border-radius:50%; animation:spin .7s linear infinite; display:inline-block; }

  .empty-state { text-align:center; padding:30px 20px; color:#484f58; font-size:13px; }
`;

// ─── Stat Card ────────────────────────────────────────────────────────────────

function StatRow({ label, value, color }: { label: string; value: string; color?: string }) {
  return (
    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "6px 0", borderBottom: "1px solid #21262d" }}>
      <span style={{ fontSize: 12, color: "#8b949e" }}>{label}</span>
      <span style={{ fontSize: 13, fontWeight: 700, color: color || "#e6edf3" }}>{value}</span>
    </div>
  );
}

// ─── Signal Row ───────────────────────────────────────────────────────────────

function SignalRow({ sig, showML }: { sig: Signal; showML?: boolean }) {
  const isLong = sig.type === "LONG";
  const st = sig.status;
  return (
    <div className="signal-row">
      <div>
        <div style={{ display: "flex", alignItems: "center", gap: 6, marginBottom: 2 }}>
          <span className="pair-name">{sig.pair.replace("USDT", "")}</span>
          <span className={`pill ${isLong ? "pill-long" : "pill-short"}`}>{sig.type}</span>
          <span className={`pill ${sig.tier === "GOLDEN" ? "pill-golden" : "pill-silver"}`}>{sig.tier}</span>
          <span style={{ fontSize: 10, color: "#8b949e" }}>{sig.timeframe}</span>
        </div>
        <div className="pair-meta">
          Entry {price(sig.entry)} · SL {price(sig.stopLoss)} · TP {price(sig.takeProfit)} · {sig.confidence}% conf · {age(sig.timestamp)}
        </div>
        {showML && (
          <div style={{ marginTop: 3, display: "flex", gap: 6 }}>
            {sig.ml_blocked === 1 ? (
              <span className="ml-badge" style={{ background: "rgba(248,81,73,.12)", color: "#f85149" }}>ML BLOCKED</span>
            ) : (
              <span className="ml-badge" style={{ background: "rgba(63,185,80,.12)", color: "#3fb950" }}>ML PASSED</span>
            )}
            {sig.ml_score !== undefined && (
              <span style={{ fontSize: 10, color: "#8b949e" }}>score={sig.ml_score?.toFixed(3)}</span>
            )}
            {sig.strategy && (
              <span style={{ fontSize: 10, color: "#8b949e" }}>{sig.strategy}</span>
            )}
          </div>
        )}
      </div>
      <div style={{ textAlign: "right" }}>
        <div style={{ fontSize: 12, fontWeight: 700, color: status_color(st) }}>{status_label(st)}</div>
        {sig.rr_achieved != null && (
          <div style={{ fontSize: 11, color: sig.rr_achieved >= 0 ? "#3fb950" : "#f85149" }}>
            {sig.rr_achieved >= 0 ? "+" : ""}{sig.rr_achieved.toFixed(2)}R
          </div>
        )}
        {(!st || st === "PENDING") && (
          <div style={{ fontSize: 11, color: "#8b949e" }}>1:{sig.riskReward}</div>
        )}
      </div>
    </div>
  );
}

// ─── Summary Panel ────────────────────────────────────────────────────────────

interface SummaryData {
  total: number; wins: number; losses: number; pending: number;
  win_rate: number; total_r: number;
}

function SummaryPanel({ title, data, color }: { title: string; data: SummaryData; color: string }) {
  const wr = data.win_rate || 0;
  return (
    <div className="card">
      <div className="card-title">{title}</div>
      <div style={{ display: "flex", gap: 20, marginBottom: 12 }}>
        <div>
          <div className="stat-big" style={{ color: wr_color(wr) }}>{wr.toFixed(0)}%</div>
          <div className="stat-label">Win Rate</div>
        </div>
        <div>
          <div className="stat-big" style={{ color: data.total_r >= 0 ? "#3fb950" : "#f85149" }}>
            {data.total_r >= 0 ? "+" : ""}{data.total_r?.toFixed(2)}R
          </div>
          <div className="stat-label">Net R</div>
        </div>
        <div>
          <div className="stat-big" style={{ color }}>{data.total}</div>
          <div className="stat-label">Signals</div>
        </div>
      </div>
      <div className="wr-bar">
        <div className="wr-fill" style={{ width: `${Math.min(wr, 100)}%`, background: wr_color(wr) }} />
      </div>
      <div style={{ display: "flex", justifyContent: "space-between", marginTop: 8 }}>
        <span style={{ fontSize: 11, color: "#3fb950" }}>✅ {data.wins} wins</span>
        <span style={{ fontSize: 11, color: "#8b949e" }}>⏳ {data.pending} open</span>
        <span style={{ fontSize: 11, color: "#f85149" }}>❌ {data.losses} losses</span>
      </div>
    </div>
  );
}

// ─── Demo Account Panel ───────────────────────────────────────────────────────

function DemoPanel({ data }: { data: any }) {
  if (!data) return null;
  const stats: DemoStats = data.stats || {};
  const positions: DemoPosition[] = data.open_positions || [];
  const history: DemoPosition[] = data.trade_history || [];
  const pnl = stats.total_pnl || 0;

  return (
    <div className="card">
      <div className="card-title">🎮 Demo Account — ML Approved Signals Only</div>

      {/* Balance row */}
      <div style={{ display: "flex", gap: 16, marginBottom: 14 }}>
        <div>
          <div className="stat-big" style={{ color: "#58a6ff" }}>${(data.balance || 200).toFixed(2)}</div>
          <div className="stat-label">Balance</div>
        </div>
        <div>
          <div className="stat-big" style={{ color: pnl >= 0 ? "#3fb950" : "#f85149" }}>
            {pnl >= 0 ? "+" : ""}${pnl.toFixed(2)}
          </div>
          <div className="stat-label">Total P&L</div>
        </div>
        <div>
          <div className="stat-big" style={{ color: wr_color(stats.win_rate || 0) }}>
            {(stats.win_rate || 0).toFixed(0)}%
          </div>
          <div className="stat-label">Win Rate</div>
        </div>
        <div>
          <div className="stat-big" style={{ color: "#e6edf3" }}>
            {(stats.wins || 0)}W / {(stats.losses || 0)}L
          </div>
          <div className="stat-label">Record</div>
        </div>
      </div>

      {/* Open positions */}
      {positions.length > 0 && (
        <>
          <div style={{ fontSize: 11, fontWeight: 700, color: "#8b949e", textTransform: "uppercase", letterSpacing: ".5px", marginBottom: 6 }}>
            Open Positions ({positions.length})
          </div>
          {positions.slice(0, 5).map((p, idx) => (
            <div key={idx} className="demo-pos">
              <div style={{ display: "flex", justifyContent: "space-between" }}>
                <span style={{ fontSize: 13, fontWeight: 700 }}>{p.pair.replace("USDT", "")} <span style={{ color: p.type === "LONG" ? "#3fb950" : "#f85149", fontSize: 11 }}>{p.type}</span></span>
                <span style={{ fontSize: 13, fontWeight: 700, color: p.pnl >= 0 ? "#3fb950" : "#f85149" }}>
                  {p.pnl >= 0 ? "+" : ""}${p.pnl?.toFixed(2)}
                </span>
              </div>
              <div style={{ fontSize: 11, color: "#8b949e" }}>Entry {price(p.entry)} · Size ${p.size?.toFixed(2)}</div>
            </div>
          ))}
        </>
      )}

      {/* Recent closed trades */}
      {history.length > 0 && (
        <>
          <div style={{ fontSize: 11, fontWeight: 700, color: "#8b949e", textTransform: "uppercase", letterSpacing: ".5px", margin: "12px 0 6px" }}>
            Recent Closed Trades
          </div>
          {history.slice(0, 5).map((p, idx) => (
            <div key={idx} className="demo-pos">
              <div style={{ display: "flex", justifyContent: "space-between" }}>
                <span style={{ fontSize: 13, fontWeight: 700 }}>{p.pair?.replace("USDT", "")} <span style={{ color: p.type === "LONG" ? "#3fb950" : "#f85149", fontSize: 11 }}>{p.type}</span></span>
                <span style={{ fontSize: 13, fontWeight: 700, color: p.pnl >= 0 ? "#3fb950" : "#f85149" }}>
                  {p.pnl >= 0 ? "+" : ""}${p.pnl?.toFixed(2)}
                </span>
              </div>
              <div style={{ fontSize: 11, color: "#8b949e" }}>Entry {price(p.entry)}</div>
            </div>
          ))}
        </>
      )}

      {positions.length === 0 && history.length === 0 && (
        <div className="empty-state">No demo trades yet — waiting for ML-approved signals</div>
      )}
    </div>
  );
}

// ─── Main Component ───────────────────────────────────────────────────────────

export default function PerformancePage() {
  const [tab, setTab] = useState<"overview" | "ml_approved" | "pre_ml">("overview");
  const [mlSignals, setMlSignals]     = useState<Signal[]>([]);
  const [rawSignals, setRawSignals]   = useState<Signal[]>([]);
  const [demo, setDemo]               = useState<any>(null);
  const [loading, setLoading]         = useState(true);
  const [error, setError]             = useState("");
  const [collectorOnline, setCollectorOnline] = useState(false);
  const [lastRefresh, setLastRefresh] = useState(0);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [perfResp, rawResp, demoResp] = await Promise.allSettled([
        fetch(`${ENGINE_URL}/performance`,  { signal: AbortSignal.timeout(5000) }),
        fetch(`${ENGINE_URL}/raw-signals?limit=50`, { signal: AbortSignal.timeout(5000) }),
        fetch(`${ENGINE_URL}/live-account`, { signal: AbortSignal.timeout(5000) }),
      ]);

      // Check if data collector is running (port 8733)
      try {
        const cr = await fetch("http://localhost:8733/health", { signal: AbortSignal.timeout(2000) });
        setCollectorOnline(cr.ok);
      } catch { setCollectorOnline(false); }

      // ML-approved signals from /performance
      if (perfResp.status === "fulfilled" && perfResp.value.ok) {
        const pd = await perfResp.value.json();
        const recent = pd.recent || [];
        setMlSignals(recent.map((r: any) => ({
          id: r.id, pair: r.pair, timeframe: r.timeframe,
          type: r.type, tier: r.tier, confidence: r.confidence,
          entry: r.entry, stopLoss: r.stop_loss, takeProfit: r.take_profit,
          riskReward: r.risk_reward, timestamp: r.timestamp,
          candleTime: r.candle_time, status: r.status,
          closePrice: r.close_price, rr_achieved: r.rr_achieved,
          reasons: typeof r.reasons === "string" ? JSON.parse(r.reasons) : r.reasons,
          indicators: typeof r.indicators === "string" ? JSON.parse(r.indicators) : r.indicators,
        })));
      }

      // Pre-ML signals from /raw-signals (data collector)
      if (rawResp.status === "fulfilled" && rawResp.value.ok) {
        const rd = await rawResp.value.json();
        const sigs = rd.signals || [];
        setRawSignals(sigs.map((r: any) => ({
          id: r.id, pair: r.pair, timeframe: r.timeframe,
          type: r.type, tier: r.tier, confidence: r.confidence,
          entry: r.entry, stopLoss: r.stop_loss, takeProfit: r.take_profit,
          riskReward: r.risk_reward, timestamp: r.timestamp,
          candleTime: r.candle_time, status: r.status,
          ml_blocked: r.ml_blocked, ml_score: r.ml_score,
          strategy: r.strategy,
        })));
      }

      // Demo account
      if (demoResp.status === "fulfilled" && demoResp.value.ok) {
        setDemo(await demoResp.value.json());
      }

      setLastRefresh(Date.now());
    } catch (e) {
      setError("Engine offline — connect to http://localhost:8732");
    }
    setLoading(false);
  }, []);

  useEffect(() => { load(); }, [load]);

  // Auto-refresh every 30s
  useEffect(() => {
    const timer = setInterval(load, 30_000);
    return () => clearInterval(timer);
  }, [load]);

  // ── Compute summary stats ─────────────────────────────────────────────────

  function computeStats(signals: Signal[]): SummaryData {
    const resolved = signals.filter(s => s.status && !["PENDING", "INVALID"].includes(s.status));
    const wins     = resolved.filter(s => s.status === "WIN" || s.status === "TP_HIT");
    const losses   = resolved.filter(s => s.status === "LOSS" || s.status === "SL_HIT");
    const pending  = signals.filter(s => !s.status || s.status === "PENDING");
    const total_r  = resolved.reduce((sum, s) => sum + (s.rr_achieved || 0), 0);
    return {
      total: signals.length,
      wins: wins.length,
      losses: losses.length,
      pending: pending.length,
      win_rate: resolved.length > 0 ? wins.length / resolved.length * 100 : 0,
      total_r,
    };
  }

  const mlStats  = computeStats(mlSignals);
  const rawStats = computeStats(rawSignals);
  const rawBlocked = rawSignals.filter(s => s.ml_blocked === 1);
  const rawPassed  = rawSignals.filter(s => s.ml_blocked !== 1);
  const blockedStats = computeStats(rawBlocked);
  const passedStats  = computeStats(rawPassed);

  // ── Render ────────────────────────────────────────────────────────────────

  return (
    <>
      <style>{STYLES}</style>
      <div className="perf-root" style={{ padding: "12px 14px 20px" }}>

        {/* Header */}
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 14 }}>
          <div>
            <div style={{ fontSize: 16, fontWeight: 800 }}>Performance Board</div>
            <div style={{ fontSize: 11, color: "#8b949e", marginTop: 1 }}>
              {lastRefresh > 0 ? `Updated ${age(lastRefresh)}` : "Loading…"}
            </div>
          </div>
          <button
            onClick={load}
            disabled={loading}
            style={{ background: "#21262d", border: "1px solid #30363d", borderRadius: 7, padding: "6px 12px", color: "#e6edf3", fontSize: 12, cursor: loading ? "wait" : "pointer", display: "flex", alignItems: "center", gap: 6 }}
          >
            {loading ? <span className="spinner" /> : "↻"} Refresh
          </button>
        </div>

        {error && (
          <div style={{ background: "rgba(248,81,73,.1)", border: "1px solid #f85149", borderRadius: 8, padding: "10px 14px", marginBottom: 12, fontSize: 12, color: "#f85149" }}>
            ⚠️ {error}
          </div>
        )}

        {/* Tabs */}
        <div className="tab-bar">
          {(["overview", "ml_approved", "pre_ml"] as const).map(t => (
            <button key={t} className={`tab-btn ${tab === t ? "active" : "inactive"}`} onClick={() => setTab(t)}>
              {t === "overview" ? "📊 Overview" : t === "ml_approved" ? "✅ ML Approved" : "🔬 Pre-ML"}
            </button>
          ))}
        </div>

        {/* ── OVERVIEW TAB ───────────────────────────────────────────────── */}
        {tab === "overview" && (
          <>
            {/* Side-by-side summary */}
            <div style={{ fontSize: 12, fontWeight: 700, color: "#8b949e", textTransform: "uppercase", letterSpacing: ".5px", marginBottom: 8 }}>
              Side-by-side: ML Approved vs All Pre-ML Signals
            </div>
            <div className="perf-row">
              <div className="perf-col">
                <SummaryPanel title="✅ ML Approved (main engine)" data={mlStats} color="#3fb950" />
              </div>
              <div className="perf-col">
                <SummaryPanel title="🔬 All Pre-ML (data collector)" data={rawStats} color="#58a6ff" />
              </div>
            </div>

            {/* ML breakdown */}
            {rawSignals.length > 0 && (
              <div className="card">
                <div className="card-title">ML Filter Breakdown</div>
                <StatRow label="Total pre-ML signals"   value={String(rawSignals.length)} />
                <StatRow label="ML blocked"             value={String(rawBlocked.length)} color="#f85149" />
                <StatRow label="ML passed"              value={String(rawPassed.length)}  color="#3fb950" />
                <StatRow
                  label="Block rate"
                  value={rawSignals.length > 0 ? (rawBlocked.length / rawSignals.length * 100).toFixed(0) + "%" : "—"}
                  color="#d29922"
                />
                <div style={{ marginTop: 10, display: "flex", gap: 10 }}>
                  <div style={{ flex: 1 }}>
                    <div style={{ fontSize: 11, color: "#f85149", marginBottom: 4 }}>Blocked WR</div>
                    <div style={{ fontSize: 18, fontWeight: 800, color: wr_color(blockedStats.win_rate) }}>{blockedStats.win_rate.toFixed(0)}%</div>
                  </div>
                  <div style={{ flex: 1 }}>
                    <div style={{ fontSize: 11, color: "#3fb950", marginBottom: 4 }}>Passed WR</div>
                    <div style={{ fontSize: 18, fontWeight: 800, color: wr_color(passedStats.win_rate) }}>{passedStats.win_rate.toFixed(0)}%</div>
                  </div>
                  <div style={{ flex: 1 }}>
                    <div style={{ fontSize: 11, color: "#8b949e", marginBottom: 4 }}>ML usefulness</div>
                    <div style={{ fontSize: 18, fontWeight: 800, color: passedStats.win_rate > blockedStats.win_rate ? "#3fb950" : "#f85149" }}>
                      {passedStats.win_rate > blockedStats.win_rate ? "✅ Helping" : "❌ Hurting"}
                    </div>
                  </div>
                </div>
              </div>
            )}

            {rawSignals.length === 0 && !loading && (
              <div className="card">
                <div className="card-title">ML Filter Breakdown</div>
                <div className="empty-state">
                  {collectorOnline ? (
                    <>
                      ✅ Data collector is running<br />
                      <span style={{ fontSize: 11, marginTop: 6, display: "block", color: "#8b949e" }}>
                        Waiting for first pre-ML signal to be captured.<br />
                        Signals fire when strategies detect setups on 15m/1h/4h/6h candle closes.
                      </span>
                    </>
                  ) : (
                    <>
                      ⚠️ Data collector offline<br />
                      <span style={{ fontSize: 11, marginTop: 6, display: "block" }}>
                        Run: <code>sudo systemctl start crypto-signal-collector</code>
                      </span>
                    </>
                  )}
                </div>
              </div>
            )}

            {/* Demo panel */}
            <DemoPanel data={demo} />
          </>
        )}

        {/* ── ML APPROVED TAB ───────────────────────────────────────────── */}
        {tab === "ml_approved" && (
          <>
            <SummaryPanel title="✅ ML Approved Signals" data={mlStats} color="#3fb950" />
            <div className="card">
              <div className="card-title">Signal History ({mlSignals.length})</div>
              {mlSignals.length === 0 ? (
                <div className="empty-state">No ML-approved signals yet</div>
              ) : (
                mlSignals.map(sig => <SignalRow key={sig.id} sig={sig} />)
              )}
            </div>
          </>
        )}

        {/* ── PRE-ML TAB ────────────────────────────────────────────────── */}
        {tab === "pre_ml" && (
          <>
            {/* Two-column summary */}
            <div className="perf-row">
              <div className="perf-col">
                <SummaryPanel title="🚫 ML Blocked" data={blockedStats} color="#f85149" />
              </div>
              <div className="perf-col">
                <SummaryPanel title="✅ ML Passed" data={passedStats} color="#3fb950" />
              </div>
            </div>

            {/* All pre-ML signals with ML tag */}
            <div className="card">
              <div className="card-title">All Pre-ML Signals ({rawSignals.length})</div>
              {rawSignals.length === 0 ? (
                <div className="empty-state">
                  No pre-ML signals captured yet<br />
                  <span style={{ fontSize: 11, marginTop: 6, display: "block" }}>Data collector runs on port 8733</span>
                </div>
              ) : (
                rawSignals.map(sig => <SignalRow key={sig.id} sig={sig} showML />)
              )}
            </div>
          </>
        )}

      </div>
    </>
  );
}
