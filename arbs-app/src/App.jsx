import { useState, useEffect, useCallback, useRef } from "react";

const API_BASE = import.meta.env.VITE_API_URL || "";

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------
const roiColor = (r) => r >= 3 ? "#00C896" : r >= 1.5 ? "#10B981" : "#34D399";
const dotColor  = (s) => ({ healthy: "#00C896", degraded: "#F59E0B", down: "#EF4444" }[s] || "#2A3347");
const outcomeClass = (o) => ({ home: "op-home", draw: "op-draw", away: "op-away", over: "op-over", under: "op-under" }[o?.toLowerCase()] || "op-other");

function timeAgo(iso) {
  if (!iso) return "never";
  const d = Math.floor((Date.now() - new Date(iso)) / 1000);
  if (d < 60) return `${d}s ago`;
  if (d < 3600) return `${Math.floor(d / 60)}m ago`;
  return `${Math.floor(d / 3600)}h ago`;
}
function fmtTime(iso) {
  if (!iso) return "";
  return new Date(iso).toLocaleString("en-NG", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}
function fmtNGN(n) {
  return "₦" + Number(n).toLocaleString("en-NG", { maximumFractionDigits: 0 });
}
async function apiFetch(path) {
  const r = await fetch(API_BASE + path);
  if (!r.ok) throw new Error("HTTP " + r.status);
  return r.json();
}

// ---------------------------------------------------------------------------
// Detail panel — expanded row
// ---------------------------------------------------------------------------
function DetailPanel({ opp }) {
  const bestOdds = opp.best_odds || {};
  const stakes   = opp.stake_distribution || [];

  return (
    <div style={s.detailInner}>
      {/* Best odds */}
      <div>
        <div style={s.detailLabel}>Best odds by outcome</div>
        <table style={s.dtTable}>
          <thead>
            <tr>{["Outcome","Bookmaker","Decimal","American","Implied"].map(h =>
              <th key={h} style={s.dtTh}>{h}</th>)}
            </tr>
          </thead>
          <tbody>
            {Object.entries(bestOdds).map(([outcome, info]) => (
              <tr key={outcome}>
                <td style={s.dtTd}><span style={{...s.outcomePill, ...outcomeStyle(outcome)}}>{outcome}</span></td>
                <td style={s.dtTd}><span style={s.bkTag}>{info.bookmaker}</span></td>
                <td style={{...s.dtTd, ...s.mono}}>{parseFloat(info.decimal_odd).toFixed(3)}</td>
                <td style={{...s.dtTd, ...s.mono, color:"#9CA3AF"}}>{info.american_odd || "—"}</td>
                <td style={{...s.dtTd, ...s.mono}}>{((1/parseFloat(info.decimal_odd))*100).toFixed(2)}%</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {/* Stakes */}
      <div>
        <div style={s.detailLabel}>Stake distribution — ₦100,000 bankroll</div>
        <table style={s.dtTable}>
          <thead>
            <tr>{["Outcome","Bookmaker","Stake","Odd","Return","Profit"].map(h =>
              <th key={h} style={s.dtTh}>{h}</th>)}
            </tr>
          </thead>
          <tbody>
            {stakes.map((st, i) => {
              const profit = (parseFloat(st.potential_return_ngn) - parseFloat(st.stake_ngn)).toFixed(0);
              return (
                <tr key={i}>
                  <td style={s.dtTd}><span style={{...s.outcomePill, ...outcomeStyle(st.outcome)}}>{st.outcome}</span></td>
                  <td style={s.dtTd}><span style={s.bkTag}>{st.bookmaker}</span></td>
                  <td style={{...s.dtTd, ...s.mono}}>{fmtNGN(st.stake_ngn)}</td>
                  <td style={{...s.dtTd, ...s.mono}}>{parseFloat(st.decimal_odd).toFixed(3)}</td>
                  <td style={{...s.dtTd, ...s.mono}}>{fmtNGN(st.potential_return_ngn)}</td>
                  <td style={{...s.dtTd, ...s.mono, color:"#007A5A", fontWeight:600}}>+{fmtNGN(profit)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      <div style={s.matchIdRow}>Match ID: {opp.match_id}</div>
    </div>
  );
}

function outcomeStyle(o) {
  const map = {
    home:  { background:"#EFF6FF", color:"#1D4ED8" },
    draw:  { background:"#F5F3FF", color:"#6D28D9" },
    away:  { background:"#FFF7ED", color:"#C2410C" },
    over:  { background:"#ECFDF5", color:"#047857" },
    under: { background:"#FFF1F2", color:"#BE123C" },
  };
  return map[o?.toLowerCase()] || { background:"#F3F4F6", color:"#374151" };
}

// ---------------------------------------------------------------------------
// Opportunity row
// ---------------------------------------------------------------------------
function OppRow({ opp, isNew, expanded, onToggle }) {
  const roi   = parseFloat(opp.roi_percent);
  const color = roiColor(roi);
  const impl  = (parseFloat(opp.total_implied_prob) * 100).toFixed(3);
  const barW  = Math.min((roi / 5) * 100, 100).toFixed(0);
  const bestOdds = opp.best_odds || {};

  const oddsChips = Object.entries(bestOdds).slice(0, 3).map(([outcome, info]) => (
    <span key={outcome} style={{...s.outcomePill, ...outcomeStyle(outcome), margin:"0 2px"}}>
      {outcome} <span style={{opacity:.65, fontWeight:400}}>{parseFloat(info.decimal_odd).toFixed(2)}</span>
    </span>
  ));

  return (
    <>
      <tr
        onClick={onToggle}
        style={{
          borderBottom: "1px solid #F9FAFB",
          background: expanded ? "#F8FAFF" : isNew ? "#FFFEF0" : "white",
          cursor: "pointer",
          transition: "background .15s",
        }}
      >
        {/* Match */}
        <td style={s.td}>
          <div style={{ fontSize:13, fontWeight:500, color:"#111827", marginBottom:3 }}>
            {opp.home_team} <span style={{ color:"#9CA3AF", fontWeight:400 }}>vs</span> {opp.away_team}
          </div>
          <div style={{ display:"flex", gap:8, alignItems:"center", fontSize:11, color:"#9CA3AF" }}>
            <span>{opp.sport_slug}</span>
            {opp.match_time && <span>{fmtTime(opp.match_time)}</span>}
            {opp.is_live && <span style={s.liveBadge}>LIVE</span>}
          </div>
        </td>
        {/* ROI */}
        <td style={s.td}>
          <div style={{ fontFamily:"'JetBrains Mono',monospace", fontSize:15, fontWeight:600, color, lineHeight:1 }}>
            +{roi.toFixed(2)}%
          </div>
          <div style={{ height:4, width:64, background:"#E8F8F2", borderRadius:2, marginTop:5 }}>
            <div style={{ height:4, width:`${barW}%`, background:color, borderRadius:2 }} />
          </div>
        </td>
        {/* Best odds chips */}
        <td style={s.td}>{oddsChips}</td>
        {/* Implied */}
        <td style={{...s.td, fontFamily:"'JetBrains Mono',monospace", fontSize:12, color:"#6B7280"}}>{impl}%</td>
        {/* Stakes preview */}
        <td style={s.td}>
          {(opp.stake_distribution || []).slice(0, 2).map((st, i) => (
            <div key={i} style={{ fontSize:11, color:"#6B7280", fontFamily:"'JetBrains Mono',monospace", lineHeight:1.6 }}>
              {fmtNGN(st.stake_ngn)} → <span style={{ color:"#007A5A", fontWeight:500 }}>{st.bookmaker}</span>
            </div>
          ))}
        </td>
        {/* Expand button */}
        <td style={{...s.td, textAlign:"right"}}>
          <button
            onClick={e => { e.stopPropagation(); onToggle(); }}
            style={s.expandBtn}
            aria-label="Expand"
          >
            <span style={{ display:"inline-block", transform: expanded ? "rotate(180deg)" : "none", transition:"transform .2s", lineHeight:1 }}>
              ▾
            </span>
          </button>
        </td>
      </tr>
      {expanded && (
        <tr>
          <td colSpan={6} style={{ padding:0, borderBottom:"1px solid #E8EBF0" }}>
            <DetailPanel opp={opp} />
          </td>
        </tr>
      )}
    </>
  );
}

// ---------------------------------------------------------------------------
// Sidebar bookmaker list
// ---------------------------------------------------------------------------
function Sidebar({ bookmakers, metricArbs, metricRoi, metricProfit }) {
  const healthy = bookmakers.filter(b => b.health_status === "healthy").length;
  return (
    <nav style={s.nav}>
      {/* Logo */}
      <div style={s.navLogo}>
        <div style={s.logoMark}>
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="#0F1623" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
            <path d="M12 2L2 7l10 5 10-5-10-5z"/><path d="M2 17l10 5 10-5"/><path d="M2 12l10 5 10-5"/>
          </svg>
        </div>
        <div>
          <div style={s.logoText}>ArbScan</div>
          <div style={s.logoSub}>NG Markets</div>
        </div>
      </div>

      {/* Nav items */}
      <div style={{ padding:"8px 0" }}>
        {[
          { label:"Opportunities", active:true, badge: metricArbs },
          { label:"Live odds",     active:false },
          { label:"History",       active:false },
        ].map(({ label, active, badge }) => (
          <div key={label} style={{
            ...s.navItem,
            background: active ? "#19202E" : "transparent",
            color: active ? "#fff" : "#8C95A6",
            fontWeight: active ? 500 : 400,
          }}>
            <span style={{ flex:1 }}>{label}</span>
            {badge !== undefined && (
              <span style={{ fontFamily:"'JetBrains Mono',monospace", fontSize:10, fontWeight:600, padding:"1px 7px", borderRadius:10, background:"#00C896", color:"#0F1623" }}>
                {badge}
              </span>
            )}
          </div>
        ))}
      </div>

      {/* Bookmakers */}
      <div style={s.navSection}>Bookmakers ({bookmakers.length || 18})</div>
      <div style={{ flex:1, overflowY:"auto", paddingBottom:12 }}>
        {bookmakers.length === 0
          ? <div style={{ padding:"8px 12px", fontSize:11, color:"#3D4F6A" }}>Loading…</div>
          : bookmakers.map(b => (
            <div key={b.slug} style={s.bkItem}>
              <div style={{ width:5, height:5, borderRadius:"50%", background:dotColor(b.health_status), flexShrink:0 }} />
              <div style={{ fontSize:11.5, color:"#8C95A6", flex:1, overflow:"hidden", textOverflow:"ellipsis", whiteSpace:"nowrap" }}>
                {b.display_name}
              </div>
              <div style={{ fontSize:9, color:"#4D5A6E", background:"#19202E", padding:"1px 5px", borderRadius:3, fontFamily:"monospace", flexShrink:0 }}>
                {(b.scraper_engine || "").replace("_cffi","").replace("wright","pw")}
              </div>
            </div>
          ))
        }
      </div>

      {/* Schedule */}
      <div style={{ padding:"12px 16px", borderTop:"1px solid #2A3347" }}>
        {[["Pre-match","10 min"],["Live scan","30 sec"],["Arb scan","60 sec"]].map(([l,v]) => (
          <div key={l} style={{ display:"flex", justifyContent:"space-between", padding:"3px 0", fontSize:11 }}>
            <span style={{ color:"#6B7585" }}>{l}</span>
            <span style={{ fontFamily:"'JetBrains Mono',monospace", color:"#00C896", fontSize:11 }}>{v}</span>
          </div>
        ))}
      </div>
    </nav>
  );
}

// ---------------------------------------------------------------------------
// Main App
// ---------------------------------------------------------------------------
export default function App() {
  const [arbs, setArbs]             = useState([]);
  const [bookmakers, setBookmakers] = useState([]);
  const [loading, setLoading]       = useState(true);
  const [error, setError]           = useState(null);
  const [lastRefresh, setLastRefresh] = useState(null);
  const [newIds, setNewIds]         = useState(new Set());
  const [expandedId, setExpandedId] = useState(null);
  const [refreshInterval, setRefreshInterval] = useState(60000);
  const [sport, setSport]           = useState("football");
  const [minRoi, setMinRoi]         = useState(0.5);
  const [liveOnly, setLiveOnly]     = useState(false);
  const [sortBy, setSortBy]         = useState("roi_desc");
  const [refreshTick, setRefreshTick] = useState(0);
  const prevIdsRef = useRef(new Set());
  const timerRef   = useRef(null);
  const tickRef    = useRef(null);

  const fetchArbs = useCallback(async (quiet = false) => {
    if (!quiet) setLoading(true);
    try {
      const params = new URLSearchParams({ sport, min_roi: minRoi });
      const data   = await apiFetch(`/api/v1/odds/arbitrage?${params}`);
      const opps   = data.opportunities || [];
      const incoming = new Set(opps.map(o => o.match_id));
      const fresh    = new Set([...incoming].filter(id => !prevIdsRef.current.has(id)));
      prevIdsRef.current = incoming;
      if (fresh.size) {
        setNewIds(fresh);
        setTimeout(() => setNewIds(new Set()), 3000);
      }
      setArbs(opps);
      setLastRefresh(new Date());
      setError(null);
    } catch (e) { setError(e.message); }
    setLoading(false);
  }, [sport, minRoi]);

  const fetchBookmakers = useCallback(async () => {
    try { setBookmakers(await apiFetch("/api/v1/odds/bookmakers")); } catch (_) {}
  }, []);

  useEffect(() => { fetchArbs(); fetchBookmakers(); }, [fetchArbs, fetchBookmakers]);

  useEffect(() => {
    if (timerRef.current) clearInterval(timerRef.current);
    if (refreshInterval > 0) {
      timerRef.current = setInterval(() => { fetchArbs(true); fetchBookmakers(); }, refreshInterval);
    }
    return () => clearInterval(timerRef.current);
  }, [refreshInterval, fetchArbs, fetchBookmakers]);

  useEffect(() => {
    tickRef.current = setInterval(() => setRefreshTick(t => t + 1), 15000);
    return () => clearInterval(tickRef.current);
  }, []);

  // Derived data
  let displayed = arbs.filter(o => parseFloat(o.roi_percent) >= minRoi && (!liveOnly || o.is_live));
  if (sortBy === "roi_desc") displayed.sort((a, b) => b.roi_percent - a.roi_percent);
  else if (sortBy === "roi_asc") displayed.sort((a, b) => a.roi_percent - b.roi_percent);
  else displayed.sort((a, b) => new Date(a.match_time || 0) - new Date(b.match_time || 0));

  const bestRoi   = displayed.length ? Math.max(...displayed.map(o => parseFloat(o.roi_percent))) : null;
  const maxProfit = displayed.length ? Math.max(...displayed.map(o => (parseFloat(o.roi_percent)/100)*100000)) : null;
  const healthy   = bookmakers.filter(b => b.health_status === "healthy").length;

  return (
    <div style={s.shell}>
      <style>{`
        @import url('https://fonts.googleapis.com/css2?family=Inter:ital,opsz,wght@0,14..32,300;0,14..32,400;0,14..32,500;0,14..32,600;1,14..32,400&family=JetBrains+Mono:wght@400;500&display=swap');
        *{box-sizing:border-box;margin:0;padding:0}
        html,body,#root{height:100%;background:#F4F6FA;font-family:'Inter',system-ui,sans-serif}
        button,select,input{font-family:inherit}
        ::-webkit-scrollbar{width:4px}
        ::-webkit-scrollbar-thumb{background:#D1D5DB;border-radius:2px}
        @keyframes shimmer{0%{background-position:200% 0}100%{background-position:-200% 0}}
        @keyframes popIn{0%{opacity:0;transform:translateY(-3px)}100%{opacity:1;transform:translateY(0)}}
        tbody tr:hover td{background:#FAFBFF!important}
      `}</style>

      <Sidebar
        bookmakers={bookmakers}
        metricArbs={displayed.length}
        metricRoi={bestRoi}
        metricProfit={maxProfit}
      />

      <div style={s.main}>
        {/* Top bar */}
        <div style={s.topbar}>
          <div style={{ fontSize:15, fontWeight:600, color:"#111827", letterSpacing:"-.01em" }}>Arbitrage Opportunities</div>
          <div style={{ fontFamily:"'JetBrains Mono',monospace", fontSize:12, fontWeight:500, padding:"3px 10px", borderRadius:12, background:"#E6FBF4", color:"#007A5A" }}>
            {displayed.length} live
          </div>
          <div style={{ display:"flex", alignItems:"center", gap:8, marginLeft:"auto", flexWrap:"wrap" }}>
            {lastRefresh && (
              <span style={{ fontSize:11, color:"#9CA3AF" }}>
                Updated {timeAgo(lastRefresh)}
              </span>
            )}
            <select value={refreshInterval} onChange={e => setRefreshInterval(Number(e.target.value))} style={s.tbSelect}>
              <option value={30000}>Auto 30s</option>
              <option value={60000}>Auto 1m</option>
              <option value={120000}>Auto 2m</option>
              <option value={300000}>Auto 5m</option>
              <option value={0}>Manual</option>
            </select>
            <button onClick={() => fetchArbs(false)} style={s.tbBtn}>↻ Refresh</button>
          </div>
        </div>

        {/* Error bar */}
        {error && (
          <div style={s.errBar}>
            ⚠ API error: {error} — is the server running at {API_BASE || "localhost:8000"}?
          </div>
        )}

        <div style={s.content}>
          {/* Metric cards */}
          <div style={s.metricsRow}>
            {[
              { label:"Live arbs",   val: displayed.length || "—", sub: displayed.length ? "detected now" : "none yet",           accent:"#00C896" },
              { label:"Best ROI",    val: bestRoi != null ? `+${bestRoi.toFixed(2)}%` : "—", sub:"across all markets", accent:"#6366F1" },
              { label:"Bookmakers",  val: bookmakers.length || 18, sub:`${healthy} healthy`, accent:"#F59E0B" },
              { label:"Max profit",  val: maxProfit != null ? fmtNGN(maxProfit.toFixed(0)) : "—", sub:"on ₦100k bankroll", accent:"#EF4444" },
            ].map(({ label, val, sub, accent }) => (
              <div key={label} style={s.metricCard}>
                <div style={{ position:"absolute", top:0, left:0, right:0, height:3, background:accent, borderRadius:"10px 10px 0 0" }} />
                <div style={s.metricLabel}>{label}</div>
                <div style={{ ...s.metricVal, color: label === "Best ROI" || label === "Max profit" || label === "Live arbs" ? accent : "#111827" }}>
                  {val}
                </div>
                <div style={s.metricSub}>{sub}</div>
              </div>
            ))}
          </div>

          {/* Filters */}
          <div style={s.filters}>
            <div style={{ display:"flex", alignItems:"center", gap:6 }}>
              <span style={s.filterLabel}>Sport</span>
              {["football","basketball","tennis"].map(sp => (
                <button key={sp} onClick={() => setSport(sp)} style={{ ...s.sportBtn, ...(sport === sp ? s.sportBtnOn : {}) }}>
                  {sp}
                </button>
              ))}
            </div>
            <div style={{ display:"flex", alignItems:"center", gap:6 }}>
              <span style={s.filterLabel}>Min ROI</span>
              <input type="range" min={0.1} max={5} step={0.1} value={minRoi}
                onChange={e => setMinRoi(Number(e.target.value))} style={{ width:100 }} />
              <span style={{ fontFamily:"'JetBrains Mono',monospace", fontSize:12, fontWeight:500, color:"#6366F1", minWidth:36 }}>
                {minRoi.toFixed(1)}%
              </span>
            </div>
            <div style={{ display:"flex", alignItems:"center", gap:6 }}>
              <span style={s.filterLabel}>Sort</span>
              <select value={sortBy} onChange={e => setSortBy(e.target.value)} style={s.fSelect}>
                <option value="roi_desc">ROI high → low</option>
                <option value="roi_asc">ROI low → high</option>
                <option value="time">Match time</option>
              </select>
            </div>
            <label style={{ display:"flex", alignItems:"center", gap:5, cursor:"pointer", fontSize:12, color:"#6B7280" }}>
              <input type="checkbox" checked={liveOnly} onChange={e => setLiveOnly(e.target.checked)} />
              Live only
            </label>
          </div>

          {/* Table */}
          <div style={s.tableWrap}>
            <div style={s.tableHeader}>
              <div style={{ fontSize:13, fontWeight:600, color:"#111827" }}>Active surebets</div>
              <div style={{ fontSize:11, color:"#9CA3AF" }}>
                {lastRefresh ? `Last update: ${timeAgo(lastRefresh)}` : "Scanning…"}
              </div>
            </div>
            <table style={{ width:"100%", borderCollapse:"collapse" }}>
              <thead>
                <tr style={{ background:"#F4F6FA" }}>
                  {[["Match","30%"],["ROI","13%"],["Best odds","18%"],["Implied","11%"],["Stakes preview","20%"],["","6%"]].map(([h,w]) => (
                    <th key={h} style={{ ...s.th, width:w, textAlign: h === "" ? "right" : "left" }}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {loading ? (
                  <tr><td colSpan={6} style={{ padding:0 }}>
                    {[76,52,52].map((h,i) => (
                      <div key={i} style={{ padding:"12px 18px", borderBottom:"1px solid #F9FAFB", opacity: 1 - i*0.25 }}>
                        <div style={{ height:13, width:"40%", borderRadius:4, marginBottom:6,
                          background:"linear-gradient(90deg,#F3F4F6 25%,#E5E7EB 50%,#F3F4F6 75%)",
                          backgroundSize:"200% 100%", animation:"shimmer 1.5s infinite" }} />
                        <div style={{ height:10, width:"25%", borderRadius:4,
                          background:"linear-gradient(90deg,#F3F4F6 25%,#E5E7EB 50%,#F3F4F6 75%)",
                          backgroundSize:"200% 100%", animation:"shimmer 1.5s infinite" }} />
                      </div>
                    ))}
                  </td></tr>
                ) : displayed.length === 0 ? (
                  <tr><td colSpan={6}>
                    <div style={s.emptyState}>
                      <div style={{ fontSize:36, color:"#D1D5DB", marginBottom:12 }}>◎</div>
                      <div style={{ fontSize:14, fontWeight:600, color:"#374151", marginBottom:6 }}>
                        {arbs.length ? "No opportunities match your filters" : "Scanner active — no arbs detected yet"}
                      </div>
                      <div style={{ fontSize:12, color:"#9CA3AF", maxWidth:380, lineHeight:1.7 }}>
                        {arbs.length
                          ? "Try lowering the minimum ROI or switching sport."
                          : "Odds are scraped every 10 minutes. Click Refresh or wait for the next cycle. Check that bookmaker endpoints are verified in the scraper files."}
                      </div>
                    </div>
                  </td></tr>
                ) : (
                  displayed.map(opp => (
                    <OppRow
                      key={opp.match_id}
                      opp={opp}
                      isNew={newIds.has(opp.match_id)}
                      expanded={expandedId === opp.match_id}
                      onToggle={() => setExpandedId(id => id === opp.match_id ? null : opp.match_id)}
                    />
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Styles
// ---------------------------------------------------------------------------
const s = {
  shell:       { display:"flex", height:"100vh", fontFamily:"'Inter',system-ui,sans-serif", background:"#F4F6FA" },
  nav:         { width:220, minWidth:220, background:"#0F1623", display:"flex", flexDirection:"column", flexShrink:0 },
  navLogo:     { padding:"20px 16px 16px", borderBottom:"1px solid #2A3347", display:"flex", alignItems:"center", gap:10 },
  logoMark:    { width:32, height:32, background:"#00C896", borderRadius:7, display:"flex", alignItems:"center", justifyContent:"center", flexShrink:0 },
  logoText:    { fontSize:15, fontWeight:600, color:"#fff", letterSpacing:"-.02em" },
  logoSub:     { fontSize:10, color:"#8C95A6", marginTop:1, letterSpacing:".04em", textTransform:"uppercase" },
  navSection:  { padding:"16px 16px 6px", fontSize:10, fontWeight:600, letterSpacing:".08em", textTransform:"uppercase", color:"#4D5A6E" },
  navItem:     { display:"flex", alignItems:"center", padding:"9px 12px", margin:"1px 8px", borderRadius:6, cursor:"pointer", fontSize:13, gap:8 },
  bkItem:      { display:"flex", alignItems:"center", gap:7, padding:"5px 12px", margin:"0 8px", borderRadius:5, cursor:"pointer" },
  main:        { flex:1, display:"flex", flexDirection:"column", minWidth:0, overflow:"hidden" },
  topbar:      { background:"#fff", borderBottom:"1px solid #E8EBF0", display:"flex", alignItems:"center", padding:"0 24px", height:52, gap:12, flexShrink:0, flexWrap:"wrap" },
  tbSelect:    { background:"#fff", border:"1px solid #E5E7EB", borderRadius:6, padding:"5px 8px", fontSize:12, color:"#374151", outline:"none", cursor:"pointer" },
  tbBtn:       { background:"#fff", border:"1px solid #E5E7EB", borderRadius:6, padding:"5px 12px", fontSize:12, color:"#374151", cursor:"pointer" },
  errBar:      { background:"#FEF2F2", borderBottom:"1px solid #FECACA", padding:"8px 24px", fontSize:12, color:"#991B1B", flexShrink:0 },
  content:     { flex:1, overflowY:"auto", padding:"20px 24px" },
  metricsRow:  { display:"grid", gridTemplateColumns:"repeat(4,1fr)", gap:12, marginBottom:18 },
  metricCard:  { background:"#fff", border:"1px solid #E8EBF0", borderRadius:10, padding:"16px 18px", position:"relative", overflow:"hidden" },
  metricLabel: { fontSize:11, fontWeight:500, color:"#6B7280", letterSpacing:".03em", marginBottom:8, textTransform:"uppercase" },
  metricVal:   { fontFamily:"'JetBrains Mono',monospace", fontSize:26, fontWeight:600, lineHeight:1, letterSpacing:"-.02em" },
  metricSub:   { fontSize:11, color:"#9CA3AF", marginTop:5 },
  filters:     { background:"#fff", border:"1px solid #E8EBF0", borderRadius:10, padding:"11px 16px", display:"flex", alignItems:"center", gap:20, flexWrap:"wrap", marginBottom:16 },
  filterLabel: { fontSize:10, fontWeight:600, letterSpacing:".07em", textTransform:"uppercase", color:"#9CA3AF" },
  sportBtn:    { padding:"4px 12px", borderRadius:4, border:"1px solid #E5E7EB", fontSize:12, fontWeight:500, color:"#6B7280", background:"#fff", cursor:"pointer" },
  sportBtnOn:  { background:"#EEF2FF", border:"1px solid #c7d2fe", color:"#4338CA", fontWeight:600 },
  fSelect:     { background:"#fff", border:"1px solid #E5E7EB", borderRadius:4, padding:"4px 8px", fontSize:12, color:"#374151", outline:"none", cursor:"pointer" },
  tableWrap:   { background:"#fff", border:"1px solid #E8EBF0", borderRadius:10, overflow:"hidden" },
  tableHeader: { display:"flex", alignItems:"center", justifyContent:"space-between", padding:"14px 18px", borderBottom:"1px solid #E8EBF0" },
  th:          { padding:"9px 14px", fontSize:10, fontWeight:600, letterSpacing:".07em", textTransform:"uppercase", color:"#9CA3AF", borderBottom:"1px solid #E8EBF0", whiteSpace:"nowrap" },
  td:          { padding:"11px 14px", verticalAlign:"middle" },
  liveBadge:   { fontSize:9, fontWeight:700, letterSpacing:".08em", color:"#DC2626", background:"#FEF2F2", padding:"1px 5px", borderRadius:3 },
  outcomePill: { display:"inline-flex", alignItems:"center", gap:3, fontSize:10, fontWeight:600, padding:"2px 7px", borderRadius:10, margin:"0 2px" },
  expandBtn:   { width:28, height:28, borderRadius:6, border:"1px solid #E5E7EB", background:"#fff", cursor:"pointer", display:"flex", alignItems:"center", justifyContent:"center", fontSize:14, color:"#9CA3AF", marginLeft:"auto" },
  detailInner: { padding:"18px 20px", background:"#F8FAFF", display:"grid", gridTemplateColumns:"1fr 1fr", gap:20 },
  detailLabel: { fontSize:10, fontWeight:600, letterSpacing:".07em", textTransform:"uppercase", color:"#9CA3AF", marginBottom:10 },
  dtTable:     { width:"100%", borderCollapse:"collapse", fontSize:12 },
  dtTh:        { textAlign:"left", padding:"5px 10px", fontSize:10, letterSpacing:".05em", textTransform:"uppercase", color:"#9CA3AF", borderBottom:"1px solid #E5E7EB", fontWeight:600, background:"#fff" },
  dtTd:        { padding:"7px 10px", borderBottom:"1px solid #F0F2F8", color:"#374151", verticalAlign:"middle" },
  mono:        { fontFamily:"'JetBrains Mono',monospace", color:"#111827" },
  bkTag:       { display:"inline-block", fontSize:10, fontWeight:600, padding:"2px 7px", borderRadius:4, background:"#EEF2FF", color:"#4338CA" },
  matchIdRow:  { gridColumn:"1/-1", paddingTop:8, borderTop:"1px solid #E8EBF0", fontSize:10, color:"#9CA3AF", fontFamily:"'JetBrains Mono',monospace", marginTop:4 },
  emptyState:  { padding:"60px 24px", textAlign:"center" },
};
