import { useRef, useState } from "react";
import { fmtPct, fmtPts } from "../logic";
import { niceTicks } from "./ExceedanceChart";

// One histogram for every distribution in the app: a player's fantasy points,
// a team total, and the matchup margin. The x-domain always includes every
// marker, so an extreme actual score stays visible outside the forecast range.

export interface Bin {
  x0: number;
  x1: number;
  p: number;
}
export interface Marker {
  x: number;
  label: string;
  kind: "median" | "mean" | "actual" | "live" | "zero";
}

const W = 640;
const H = 240;
const M = { l: 44, r: 16, t: 14, b: 36 };
const PW = W - M.l - M.r;

export function HistogramChart(props: {
  title: string;
  bins: Bin[];
  band?: [number, number];
  bandLabel?: string;
  markers?: Marker[];
  xLabel: string;
  ariaLabel: string;
  signed?: boolean; // colour bars by sign (margin: mine ahead vs opponent ahead)
  height?: number;
}) {
  const { bins: all, band, markers = [] } = props;
  const h = props.height ?? H;
  const ph = h - M.t - M.b;
  // Trim long thin tails (outside ~0.2%–99.8%) so the body stays readable.
  let cum = 0;
  const kept = all.filter((b) => {
    cum += b.p;
    return cum >= 0.002 && cum - b.p <= 0.998;
  });
  const bins = kept.length ? kept : all;
  const xs = [bins[0]?.x0 ?? 0, bins[bins.length - 1]?.x1 ?? 1, ...markers.map((m) => m.x), ...(band ?? [])];
  let x0 = Math.min(...xs);
  let x1 = Math.max(...xs);
  const pad = (x1 - x0 || 10) * 0.04;
  x0 -= pad;
  x1 += pad;
  const pMax = Math.max(...bins.map((b) => b.p), 1e-9);
  const sx = (x: number) => M.l + ((x - x0) / (x1 - x0 || 1)) * PW;
  const sy = (p: number) => M.t + (1 - p / pMax) * ph;
  const [hover, setHover] = useState<number | null>(null);
  const svgRef = useRef<SVGSVGElement>(null);

  const onMove = (e: React.PointerEvent) => {
    const svg = svgRef.current;
    if (!svg) return;
    const rect = svg.getBoundingClientRect();
    const v = x0 + ((((e.clientX - rect.left) / rect.width) * W - M.l) / PW) * (x1 - x0);
    const i = bins.findIndex((b) => v >= b.x0 && v < b.x1);
    setHover(i >= 0 ? i : null);
  };
  const hb = hover !== null ? bins[hover] : null;
  const atLeast = hb ? all.filter((b) => b.x0 >= hb.x0).reduce((s, b) => s + b.p, 0) : 0;
  const point = (m: Marker) => m.kind === "actual" || m.kind === "live";
  const offLeft = markers.filter((m) => point(m) && m.x < (bins[0]?.x0 ?? 0));
  const offRight = markers.filter((m) => point(m) && m.x > (bins[bins.length - 1]?.x1 ?? 0));

  return (
    <figure className="viz-root chart">
      <figcaption className="chart-title">{props.title}</figcaption>
      <ul className="legend" aria-label="Legend">
        <li><span className="key hbar" />Probability</li>
        {band && <li><span className="key band" />{props.bandLabel ?? "10th–90th percentile"}</li>}
        {markers.some((m) => m.kind === "median") && <li><span className="key marker" />Median</li>}
        {markers.some((m) => m.kind === "mean") && <li><span className="key marker mean" />Mean</li>}
        {markers.some((m) => m.kind === "actual") && <li><span className="key actual" />Actual</li>}
        {markers.some((m) => m.kind === "live") && <li><span className="key live" />Scored so far (game in progress)</li>}
        {markers.some((m) => m.kind === "zero") && <li><span className="key marker zero" />Zero (tie)</li>}
      </ul>
      <div className="chart-box">
        <svg
          ref={svgRef}
          viewBox={`0 0 ${W} ${h}`}
          role="img"
          aria-label={props.ariaLabel}
          onPointerMove={onMove}
          onPointerLeave={() => setHover(null)}
        >
          {band && <rect x={sx(band[0])} y={M.t} width={Math.max(0, sx(band[1]) - sx(band[0]))} height={ph} className="band" />}
          {niceTicks(0, pMax, 4).map((p) => (
            <g key={p}>
              <line x1={M.l} x2={W - M.r} y1={sy(p)} y2={sy(p)} className="grid" />
              <text x={M.l - 6} y={sy(p) + 4} className="tick" textAnchor="end">
                {Math.round(p * 1000) / 10}%
              </text>
            </g>
          ))}
          {niceTicks(x0, x1).map((t) => (
            <text key={t} x={sx(t)} y={h - M.b + 16} className="tick" textAnchor="middle">
              {t}
            </text>
          ))}
          <text x={M.l + PW / 2} y={h - 4} className="axis-label" textAnchor="middle">
            {props.xLabel}
          </text>
          {bins.map((b, i) => (
            <rect
              key={`${b.x0}`}
              x={sx(b.x0) + 0.5}
              y={sy(b.p)}
              width={Math.max(1, sx(b.x1) - sx(b.x0) - 1)}
              height={Math.max(0, M.t + ph - sy(b.p))}
              className={`bar${props.signed ? (b.x1 <= 0 ? " neg" : b.x0 >= 0 ? " pos" : " mid") : ""}${hover === i ? " on" : ""}`}
            />
          ))}
          {markers.map((m) => (
            <g key={`${m.kind}${m.x}`}>
              <line x1={sx(m.x)} x2={sx(m.x)} y1={M.t} y2={M.t + ph} className={`marker ${m.kind}`} />
              {point(m) && (
                <>
                  <circle cx={sx(m.x)} cy={M.t + 6} r={5} className={m.kind === "live" ? "live-dot-mark" : "actual-dot"} />
                  <text x={sx(m.x)} y={M.t - 3} className="tick strong-tick" textAnchor={sx(m.x) > W - 80 ? "end" : "middle"}>
                    {m.label}
                  </text>
                </>
              )}
            </g>
          ))}
        </svg>
        {hb && (
          <div className="tooltip" style={{ left: `${(sx((hb.x0 + hb.x1) / 2) / W) * 100}%` }} role="status">
            <strong>{fmtPct(hb.p, 1)}</strong> {fmtPts(hb.x0)} to {fmtPts(hb.x1)}
            <div className="muted">{fmtPct(atLeast, 1)} at least {fmtPts(hb.x0)}</div>
          </div>
        )}
      </div>
      {(offLeft.length > 0 || offRight.length > 0) && (
        <p className="small muted">
          The {markers.some((m) => m.kind === "live") ? "score so far" : "actual score"} is outside the forecast's plotted range (well beyond the 0.2%–99.8% band).
        </p>
      )}
    </figure>
  );
}
