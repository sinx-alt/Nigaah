import { useMemo, useRef, useState } from "react";
import type { PointerEvent } from "react";
import type { Boundary, Cell, Sensor } from "./types";
import { format } from "./api";

const W = 900, H = 570;
const colors = ["#51613b", "#829044", "#b2a04b", "#d9a441", "#d47836", "#c0562b"];

function rings(boundary: Boundary): number[][][] {
  return boundary.features.flatMap(feature => {
    const g = feature.geometry;
    return g.type === "Polygon" ? g.coordinates as number[][][] :
      g.type === "MultiPolygon" ? (g.coordinates as number[][][][]).flat() : [];
  });
}

export function MapView({ boundary, cells, truncated, sensor }: {
  boundary: Boundary; cells: Cell[]; truncated: boolean; sensor: Sensor;
}) {
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 0, y: 0 });
  const [hover, setHover] = useState<Cell | null>(null);
  const drag = useRef<{ x: number; y: number; px: number; py: number } | null>(null);
  const svg = useRef<SVGSVGElement>(null);
  const projection = useMemo(() => {
    const lines = rings(boundary);
    const points = lines.flat();
    if (!points.length) return null;
    const west = Math.min(...points.map(p => p[0])), east = Math.max(...points.map(p => p[0]));
    const south = Math.min(...points.map(p => p[1])), north = Math.max(...points.map(p => p[1]));
    const aspect = Math.cos((south + north) / 2 * Math.PI / 180);
    const scale = Math.min((W - 120) / ((east - west) * aspect), (H - 90) / (north - south));
    const x = (lon: number) => W / 2 + (lon - (west + east) / 2) * aspect * scale;
    const y = (lat: number) => H / 2 - (lat - (south + north) / 2) * scale;
    const paths = lines.map(line => line.map((p, i) =>
      `${i ? "L" : "M"}${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join(" ") + " Z");
    return { x, y, paths, dx: 0.05 * aspect * scale, dy: 0.05 * scale };
  }, [boundary]);
  const max = Math.max(1, ...cells.map(c => c.count));
  function color(n: number) {
    return colors[Math.min(colors.length - 1, Math.floor(Math.sqrt(n / max) * colors.length))];
  }
  function down(e: PointerEvent<SVGSVGElement>) {
    if (e.button !== 0) return;
    drag.current = { x: e.clientX, y: e.clientY, px: pan.x, py: pan.y };
    e.currentTarget.setPointerCapture(e.pointerId);
  }
  function move(e: PointerEvent<SVGSVGElement>) {
    if (!drag.current || !svg.current) return;
    const rect = svg.current.getBoundingClientRect();
    const scale = Math.min(rect.width / W, rect.height / H);
    setPan({ x: drag.current.px + (e.clientX - drag.current.x) / scale,
             y: drag.current.py + (e.clientY - drag.current.y) / scale });
    setHover(null);
  }
  function reset() { setZoom(1); setPan({ x: 0, y: 0 }); }
  return <div className="map-wrap">
    <svg ref={svg} viewBox={`0 0 ${W} ${H}`} className="map-svg"
      onPointerDown={down} onPointerMove={move} onPointerUp={() => { drag.current = null; }}
      onPointerCancel={() => { drag.current = null; }} aria-label="State detection grid map">
      <defs>
        <pattern id="map-grid" width="38" height="38" patternUnits="userSpaceOnUse">
          <path d="M 38 0 L 0 0 0 38" fill="none" stroke="#353332" strokeWidth="1" />
        </pattern>
      </defs>
      <rect width={W} height={H} fill="#242223" />
      <rect width={W} height={H} fill="url(#map-grid)" />
      {projection && <g transform={`translate(${W / 2 + pan.x} ${H / 2 + pan.y}) scale(${zoom}) translate(${-W / 2} ${-H / 2})`}>
        <path d={projection.paths.join(" ")} fill="#33332c" fillRule="evenodd"
          stroke="#777863" strokeWidth={1.7 / zoom} />
        {cells.map(c => <rect key={`${c.latitude},${c.longitude}`}
          x={projection.x(c.longitude) - projection.dx / 2}
          y={projection.y(c.latitude) - projection.dy / 2}
          width={projection.dx} height={projection.dy} fill={color(c.count)}
          stroke="#242223" strokeWidth={0.7 / zoom}
          onPointerEnter={() => { if (!drag.current) setHover(c); }}
          onPointerLeave={() => setHover(null)}>
          <title>{format(c.count)} {sensor === "merged" ? "cell-days" : "detections"}</title>
        </rect>)}
      </g>}
    </svg>
    <div className="map-tools">
      <button aria-label="Zoom in" onClick={() => setZoom(z => Math.min(6, z * 1.4))}>+</button>
      <button aria-label="Zoom out" onClick={() => setZoom(z => Math.max(0.7, z / 1.4))}>−</button>
      <button aria-label="Reset map view" onClick={reset}>⌂</button>
    </div>
    <div className="map-note">geoBoundaries · 0.05° grid {truncated && "· top 5,000 cells"}</div>
    {hover && <div className="map-tooltip">{format(hover.count)} · {hover.latitude.toFixed(2)}°, {hover.longitude.toFixed(2)}°</div>}
    <div className="legend"><span>{sensor === "merged" ? "Cell-days" : "Detections"}</span><div className="legend-colors">
      {colors.map(c => <i key={c} style={{ background: c }} />)}
    </div><div className="legend-labels"><span>Low</span><span>{format(max)}</span></div></div>
  </div>;
}
