import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { format, query, useApi } from "./api";
import { heatTone, MapView } from "./MapView";
import type {
  Analysis, Cell, Filters, Month, Provenance, Region, Sensor, StateName, Summary, Tab,
} from "./types";
import "./style.css";

const STATES: StateName[] = ["Punjab", "Uttarakhand", "Odisha"];
const SENSORS: Sensor[] = ["modis", "viirs", "merged"];
const LABELS: Record<Sensor, string> = { modis: "MODIS", viirs: "Suomi VIIRS", merged: "Merged" };
const TABS: Tab[] = ["Map", "Burning Calendar", "Anomaly", "Method"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const DEFAULT_FILTERS: Filters = { modis: 30, viirs: ["n", "h"], kind: "0" };

function Icon({ name }: { name: Tab }) {
  const paths: Record<Tab, string> = {
    Map: "M3 6l6-3 6 3 6-3v15l-6 3-6-3-6 3z M9 3v15 M15 6v15",
    "Burning Calendar": "M4 6h16v15H4z M4 10h16 M8 3v5 M16 3v5",
    Anomaly: "M3 18l5-6 4 3 5-9 4 3 M3 21h18",
    Method: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18z M12 11v6 M12 7v1",
  };
  return <svg className="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round"><path d={paths[name]} /></svg>;
}

function Notice({ loading, error, empty }: { loading: boolean; error: string | null; empty?: boolean }) {
  if (loading) return <div className="notice">Loading archive data…</div>;
  if (error) return <div className="notice error">Could not load data. {error}</div>;
  if (empty) return <div className="notice">No archive detections are available for this selection.</div>;
  return null;
}

function SensorSelect({ value, onChange }: { value: Sensor; onChange: (s: Sensor) => void }) {
  return <div className="segments" aria-label="Sensor">
    {SENSORS.map(s => <button key={s} className={s === value ? "selected" : ""}
      aria-pressed={s === value} onClick={() => onChange(s)}>{s === "viirs" ? "VIIRS" : LABELS[s]}</button>)}
  </div>;
}

function FilterPanel({ filters, setFilters }: { filters: Filters; setFilters: (f: Filters) => void }) {
  function toggle(level: string) {
    setFilters({ ...filters, viirs: filters.viirs.includes(level)
      ? filters.viirs.filter(v => v !== level) : [...filters.viirs, level].sort() });
  }
  return <div className="filter-panel">
    <div className="field">
      <label htmlFor="modis">MODIS confidence minimum <b>{filters.modis}</b></label>
      <input id="modis" type="range" min="0" max="100" step="5" value={filters.modis}
        onChange={e => setFilters({ ...filters, modis: Number(e.target.value) })} />
      <div className="range-labels"><span>0</span><span>100</span></div>
    </div>
    <div className="field"><span className="label">VIIRS confidence</span>
      <div className="checks">{[["l", "Low"], ["n", "Nominal"], ["h", "High"]].map(([v, label]) =>
        <label key={v}><input type="checkbox" checked={filters.viirs.includes(v)}
          onChange={() => toggle(v)} /> {label}</label>)}</div>
    </div>
    <div className="field"><label htmlFor="kind">Detection type</label>
      <select id="kind" value={filters.kind} onChange={e => setFilters({ ...filters, kind: e.target.value })}>
        <option value="0">0 · Presumed vegetation</option>
        <option value="all">All types</option>
        <option value="1">1 · Active volcano</option>
        <option value="2">2 · Other static land source</option>
        <option value="3">3 · Offshore</option>
      </select>
    </div>
    <button className="text-button" onClick={() => setFilters(DEFAULT_FILTERS)}>Reset filters</button>
  </div>;
}

function CountCards({ data, loading, error }: { data: Summary | null; loading: boolean; error: string | null }) {
  return <section className="count-section">
    <Notice loading={loading} error={error} />
    {data && <div className="count-cards">{SENSORS.map(s => <div className="count-card" key={s}>
      <div className="eyebrow">{LABELS[s]}</div>
      <strong>{format(data[s])}</strong>
      <span>{s === "merged" ? "Unique cell-days" : "Raw sensor detections"}</span>
      {s !== "merged" && <small>{data.coverage_days[s]} / {data.total_days} days with at least one detection</small>}
      {s !== "merged" && data.coverage_days[s] / data.total_days < 0.5 &&
        <small className="coverage-warning">Few days with at least one detection</small>}
      {s === "merged" && <small>Provisional · uncalibrated</small>}
    </div>)}</div>}
  </section>;
}

function CalendarView({ months, sensor, onPick }: {
  months: Month[]; sensor: Sensor; onPick: (year: number, month: number) => void;
}) {
  const years = [...new Set(months.map(m => m.year))].sort((a, b) => b - a);
  const max = Math.max(0, ...months.map(m => m[sensor] ?? 0));
  const lookup = new Map(months.map(m => [`${m.year}-${m.month}`, m]));
  const peaks = new Map<number, { month: number; value: number }>();
  for (const m of months) {
    const value = m[sensor] ?? 0;
    const peak = peaks.get(m.year);
    if (value > 0 && (!peak || value > peak.value || (value === peak.value && m.month < peak.month)))
      peaks.set(m.year, { month: m.month, value });
  }
  return <><div className="calendar-legend">
    <span>{sensor === "merged" ? "Cell-days" : "Detections"} · log scale</span>
    <div className="legend-colors" />
    <div className="legend-labels"><span>Low · {max ? 1 : 0}</span><span>High · {format(max)}</span></div>
  </div><div className="calendar-scroll"><table className="calendar">
    <thead><tr><th>Year</th>{MONTHS.map(m => <th key={m}>{m}</th>)}</tr></thead>
    <tbody>{years.map(year => <tr key={year}><th>{year}</th>{MONTHS.map((m, i) => {
      const row = lookup.get(`${year}-${i + 1}`);
      const value = row?.[sensor] ?? null;
      const coverage = row?.coverage[sensor];
      const tone = value != null && value > 0 ? heatTone(value, max) : null;
      const peak = peaks.get(year)?.month === i + 1;
      const title = `${m} ${year}: ${value == null ? "No data" : format(value) + (sensor === "merged" ? " cell-days" : " detections")} · ${coverage ? `${coverage.days}/${coverage.total_days} days with at least one detection` : "No data"}`;
      return <td key={m}><button title={title} aria-label={title} disabled={value == null}
        className={`heat ${value == null ? "missing" : ""} ${coverage?.low && value != null ? "low" : ""} ${tone?.className ?? "neutral"} ${peak ? "peak" : ""}`}
        style={tone?.style}
        onClick={() => onPick(year, i + 1)}><span>{value == null ? "—" : format(value)}</span></button></td>;
    })}</tr>)}</tbody>
  </table></div></>;
}

function RangeChart({ item }: { item: Analysis }) {
  if (item.p10 == null || item.p90 == null || item.median == null) return null;
  const max = Math.max(1, item.p90, item.current ?? 0, item.p95 ?? 0) * 1.08;
  const x = (v: number) => 16 + v / max * 288;
  return <div className={`range-chart ${item.class ?? ""}`}>
    <svg viewBox="0 0 320 56" role="img" aria-label="Baseline percentile range and current value">
      <line x1="16" x2="304" y1="26" y2="26" strokeWidth="3" />
      <rect x={x(item.p10)} y="17" width={Math.max(2, x(item.p90) - x(item.p10))} height="18"
        rx="4" />
      <line x1={x(item.median)} x2={x(item.median)} y1="13" y2="39" strokeWidth="2" />
      {item.current != null && <circle cx={x(item.current)} cy="26" r="6" strokeWidth="2" />}
    </svg>
    <div className="chart-key"><span><i className="green-dot" /> P10–P90</span>
      <span><i className="amber-dot" /> This year</span></div>
  </div>;
}

function AnalysisCard({ sensor, item }: { sensor: Sensor; item: Analysis }) {
  return <article className="analysis-card">
    <div className="card-top"><span className="eyebrow">{LABELS[sensor]}</span>
      {item.class && <span className={`badge ${item.class}`}>{item.class}</span>}</div>
    <strong className="analysis-value">{format(item.current)}</strong>
    <span className="muted">{sensor === "merged" ? "Cell-days" : "Detections"}</span>
    {item.current == null || item.insufficient_baseline ? <div className="warning">{item.warning}</div> : <>
      <div className="deviation">{item.deviation_percent == null ? "Deviation unavailable" :
        `${item.deviation_percent > 0 ? "+" : ""}${item.deviation_percent.toFixed(1)}% vs median`}</div>
      <RangeChart item={item} />
      <div className="stat-line"><span>Median <b>{format(item.median)}</b></span>
        <span>P95 <b>{format(item.p95)}</b></span></div>
    </>}
    <p>{item.why}</p>
    <small>{item.coverage ? `${item.coverage.days}/${item.coverage.total_days} days with at least one detection` : "No data"} ·
      {" "}{item.years_used.length} baseline years</small>
    {item.coverage?.low && <div className="warning">Few days with at least one detection.</div>}
  </article>;
}

function Method() {
  return <div className="method-grid">
    <article className="method-card"><div className="eyebrow">01 / Source</div><h2>Country archive</h2>
      <p>NASA FIRMS country archive, SP. MODIS and Suomi VIIRS are shown separately. The MVP uses one archive source across all years.</p>
      <blockquote>Counts come from the NASA FIRMS country archive (SP). In our Punjab test window (15 Oct-15 Nov 2025), the area API returned more detections than the archive (MODIS 3,487 vs 3,218; Suomi VIIRS 6,427 vs 4,363). Cause not verified.</blockquote>
      <p>On individual days, sensors can return very different counts. MODIS on 10 Nov 2025 returned 7 and Suomi VIIRS on 12 Nov 2025 returned 10 in the area-API test. Other sensor-day counts reached hundreds. Cause not verified.</p>
    </article>
    <article className="method-card"><div className="eyebrow">02 / Method</div><h2>Cell-day harmonisation</h2>
      <p>Default filters retain type 0, MODIS confidence of at least 30, and VIIRS confidence n or h. The two confidence scales are never averaged.</p>
      <p>Merged counts snap detections to 0.01° cells and count unique cell–day pairs across sensors. This is harmonised, provisional / uncalibrated. Merged values require loaded archives for both sensors in the month.</p>
      <p>The day count means days with at least one detection before filtering. A hatched cell means fewer than half the calendar days have detections. This measure cannot establish satellite observation effort.</p>
    </article>
    <article className="method-card"><div className="eyebrow">03 / Limitations</div><h2>Reading the results</h2>
      <p>Counts are detections and do not measure burned area. Nearby detections do not prove damage. Satellite overpass timing can miss activity.</p>
      <p>Baselines compare the same month in other years. P10, P90 and P95 use linear interpolation. Fewer than five baseline years produces an insufficient-baseline warning. A zero median has no percentage deviation.</p>
      <p>Missing months remain blank. Maps use 0.05° grid cells. The highest-count 5,000 cells are shown when the limit is reached.</p>
    </article>
  </div>;
}

function App() {
  const [tab, setTab] = useState<Tab>("Map");
  const [state, setState] = useState<StateName>("Punjab");
  const [sensor, setSensor] = useState<Sensor>("merged");
  const [filters, setFilters] = useState<Filters>(DEFAULT_FILTERS);
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [year, setYear] = useState(0);
  const [month, setMonth] = useState(11);
  const regions = useApi<{ regions: Region[] }>("/api/regions");
  const provenance = useApi<Provenance>("/api/data/provenance");
  useEffect(() => {
    if (!provenance.data?.years.length || year) return;
    const latest = Math.max(...provenance.data.years);
    setYear(latest); setStart(`${latest}-10-15`); setEnd(`${latest}-11-15`);
  }, [provenance.data, year]);
  const q = query(filters);
  const valid = Boolean(start && end && start <= end);
  const range = valid ? `start=${start}&end=${end}&${q}` : null;
  const summary = useApi<Summary>(tab !== "Method" && range ? `/api/regions/${state}/summary?${range}` : null);
  const grid = useApi<{ cells: Cell[]; truncated: boolean }>(
    tab === "Map" && range ? `/api/hotspots?state=${state}&sensor=${sensor}&${range}` : null);
  const calendar = useApi<{ months: Month[] }>(
    tab === "Burning Calendar" ? `/api/regions/${state}/calendar?${q}` : null);
  const anomaly = useApi<{ analysis: Record<Sensor, Analysis> }>(
    tab === "Anomaly" && year ? `/api/regions/${state}/anomaly?year=${year}&month=${month}&${q}` : null);
  const boundary = regions.data?.regions.find(r => r.name === state)?.boundary;
  const years = [...(provenance.data?.years ?? [])].reverse();
  function pick(y: number, m: number) { setYear(y); setMonth(m); setTab("Anomaly"); }
  return <div className="app">
    <header className="topbar">
      <div className="brand"><div className="brand-mark"><svg viewBox="0 0 40 40" fill="none">
        <circle cx="20" cy="20" r="15" /><circle cx="20" cy="20" r="9" />
        <path d="M20 20L32 8 M20 5v4 M5 20h4 M20 31v4" /><circle cx="20" cy="20" r="2" />
      </svg></div><div><b>Nigaah</b><span>Detection explorer</span></div></div>
      <nav aria-label="Main navigation">{TABS.map(t => <button key={t} className={tab === t ? "active" : ""}
        onClick={() => setTab(t)}><Icon name={t} />{t}</button>)}</nav>
      <div className="source-pill"><i /> FIRMS · SP</div>
    </header>
    <main>
      <div className="page-heading"><div><div className="eyebrow">India / Archive explorer</div>
        <h1>{tab === "Map" ? "Detection map" : tab === "Burning Calendar" ? "Burning Calendar" :
          tab === "Anomaly" ? "Seasonal anomaly" : "About & method"}</h1>
        <p>{tab === "Map" ? "Explore satellite detections across selected states." :
          tab === "Burning Calendar" ? "Compare monthly detection patterns across years." :
          tab === "Anomaly" ? "Compare a month with the same season in other years." :
          "Source, counting methods and interpretation."}</p></div>
        <button className="refresh" onClick={() => window.location.reload()}>↻ Refresh data</button>
      </div>
      {tab === "Method" ? <Method /> : <div className="workspace">
        <aside className="controls">
          <div className="section-title">Explore controls</div>
          <div className="field"><label htmlFor="state">State</label>
            <select id="state" value={state} onChange={e => setState(e.target.value as StateName)}>
              {STATES.map(s => <option key={s}>{s}</option>)}
            </select>
          </div>
          {tab === "Map" && <><div className="field"><label htmlFor="start">Start date</label>
            <input id="start" type="date" value={start} onChange={e => setStart(e.target.value)} /></div>
            <div className="field"><label htmlFor="end">End date</label>
              <input id="end" type="date" value={end} onChange={e => setEnd(e.target.value)} /></div>
            {!valid && start && <div className="warning">End must be on or after start.</div>}</>}
          {tab !== "Anomaly" && <div className="field"><span className="label">Sensor</span>
            <SensorSelect value={sensor} onChange={setSensor} /></div>}
          {tab === "Anomaly" && <><div className="field"><label htmlFor="year">Year</label>
            <select id="year" value={year} onChange={e => setYear(Number(e.target.value))}>
              {years.map(y => <option key={y}>{y}</option>)}
            </select></div>
            <div className="field"><label htmlFor="month">Month</label>
              <select id="month" value={month} onChange={e => setMonth(Number(e.target.value))}>
                {MONTHS.map((m, i) => <option key={m} value={i + 1}>{m}</option>)}
              </select></div></>}
          <details open><summary>Detection filters</summary><FilterPanel filters={filters} setFilters={setFilters} /></details>
          <div className="control-foot">Country archive · SP<br />{years.length ? `${Math.min(...years)}–${Math.max(...years)} loaded` : "No years loaded"}</div>
        </aside>
        <div className="content">
          {tab === "Map" && <>
            <div className="panel-heading"><div><div className="eyebrow">Spatial view</div>
              <h2>{state} · {LABELS[sensor]}</h2></div><span className="tag">0.05° cells</span></div>
            <Notice loading={regions.loading || grid.loading} error={regions.error || grid.error}
              empty={Boolean(grid.data && !grid.data.cells.length)} />
            {boundary && grid.data && <MapView key={state} boundary={boundary} sensor={sensor} cells={grid.data.cells}
              truncated={grid.data.truncated} />}
            <div className="subheading">Counts in selected period</div>
            <CountCards data={summary.data} loading={summary.loading} error={summary.error} />
          </>}
          {tab === "Burning Calendar" && <>
            <div className="panel-heading"><div><div className="eyebrow">Monthly patterns</div>
              <h2>{state} · {LABELS[sensor]}</h2></div></div>
            <p className="hint">Select a month to inspect its baseline. Hatched cells have fewer days with at least one detection than half the month.</p>
            <Notice loading={calendar.loading} error={calendar.error} empty={Boolean(calendar.data && !calendar.data.months.length)} />
            {calendar.data && <CalendarView months={calendar.data.months} sensor={sensor} onPick={pick} />}
            <div className="subheading">Counts in selected period</div>
            <CountCards data={summary.data} loading={summary.loading} error={summary.error} />
          </>}
          {tab === "Anomaly" && <>
            <div className="panel-heading"><div><div className="eyebrow">Seasonal baseline</div>
              <h2>Normal for this time of year?</h2></div></div>
            <Notice loading={anomaly.loading} error={anomaly.error} />
            {anomaly.data && <div className="analysis-grid">{SENSORS.map(s =>
              <AnalysisCard key={s} sensor={s} item={anomaly.data!.analysis[s]} />)}</div>}
          </>}
        </div>
      </div>}
      {(regions.error || provenance.error) && <div className="notice error">API unavailable. Start the backend on port 8000.</div>}
    </main>
    <footer>NASA FIRMS country archive · Detections do not measure burned area.</footer>
  </div>;
}

createRoot(document.getElementById("root")!).render(<App />);
