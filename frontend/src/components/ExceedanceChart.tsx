import { useMemo, useRef, useState } from "react";
import type { LadderData, LadderPoint } from "../api";
import { fmtCents, fmtPct } from "../logic";

// x: threshold ("at least x"), y: probability of reaching it.
// Orange bars: YES bid to YES ask (a missing side extends dotted to 0 or 100%).
// Blue: the estimated curve; dashed where it is extrapolated by a tail
// assumption or drawn from a historical prior rather than quotes.

const W = 640;
const H = 300;
const M = { l: 44, r: 16, t: 12, b: 36 };
const PW = W - M.l - M.r;
const PH = H - M.t - M.b;

export function niceTicks(lo: number, hi: number, n = 6): number[] {
  const span = hi - lo || 1;
  const raw = span / n;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => span / s <= n) ?? raw;
  const out: number[] = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-9; v += step) out.push(Math.round(v * 1000) / 1000);
  return out;
}

export function ExceedanceChart({ data, label }: { data: LadderData; label: string }) {
  const shift = 0.5; // S(t) = P(X > t) = P(X >= t + 0.5) for integer stats
  const curve = data.curve.map((c) => ({ ...c, x: c.x + shift }));
  const points = data.ladder.points.map((p) => ({ ...p, x: p.threshold + shift }));
  const xs = [...curve.map((c) => c.x), ...points.map((p) => p.x)];
  const x0 = Math.max(0, Math.min(...xs));
  const x1 = Math.max(...xs);
  const sx = (x: number) => M.l + ((x - x0) / (x1 - x0 || 1)) * PW;
  const sy = (p: number) => M.t + (1 - p) * PH;
  const [hover, setHover] = useState<number | null>(null);
  const svgRef = useRef<SVGSVGElement>(null);

  const segments = useMemo(() => {
    const segs: { d: string; dashed: boolean }[] = [];
    for (let i = 0; i < curve.length - 1; i++) {
      const a = curve[i];
      const b = curve[i + 1];
      const dashed = a.region === "extrapolated" || b.region === "extrapolated" || a.region === "historical";
      const to = `L${sx(b.x).toFixed(1)},${sy(b.p).toFixed(1)}`;
      const last = segs[segs.length - 1];
      if (last && last.dashed === dashed) last.d += to;
      else segs.push({ d: `M${sx(a.x).toFixed(1)},${sy(a.p).toFixed(1)}${to}`, dashed });
    }
    return segs;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data]);

  const xticks = niceTicks(x0, x1);
  const onMove = (e: React.PointerEvent) => {
    const svg = svgRef.current;
    if (!svg) return;
    const rect = svg.getBoundingClientRect();
    const x = ((e.clientX - rect.left) / rect.width) * W;
    let best = 0;
    for (let i = 1; i < curve.length; i++) if (Math.abs(sx(curve[i].x) - x) < Math.abs(sx(curve[best].x) - x)) best = i;
    setHover(best);
  };
  const h = hover !== null ? curve[hover] : null;
  const hq: (LadderPoint & { x: number }) | undefined = h ? points.find((p) => Math.abs(p.x - h.x) < 1e-6) : undefined;

  return (
    <figure className="viz-root chart">
      <figcaption className="chart-title">
        {label}: probability of reaching each threshold
      </figcaption>
      <ul className="legend" aria-label="Legend">
        <li><span className="key bar" />Bid–ask quote</li>
        <li><span className="key line" />Estimated curve</li>
        <li><span className="key dash" />Extrapolated / historical</li>
        <li><span className="key dot" />Anchor (quote mid or interpolated)</li>
      </ul>
      <div className="chart-box">
        <svg
          ref={svgRef}
          viewBox={`0 0 ${W} ${H}`}
          role="img"
          aria-label={`${label} exceedance curve; see the table below for every value`}
          onPointerMove={onMove}
          onPointerLeave={() => setHover(null)}
        >
          {[0, 0.25, 0.5, 0.75, 1].map((p) => (
            <g key={p}>
              <line x1={M.l} x2={W - M.r} y1={sy(p)} y2={sy(p)} className="grid" />
              <text x={M.l - 6} y={sy(p) + 4} className="tick" textAnchor="end">
                {p * 100}%
              </text>
            </g>
          ))}
          {xticks.map((t) => (
            <text key={t} x={sx(t)} y={H - M.b + 16} className="tick" textAnchor="middle">
              {t}
            </text>
          ))}
          <text x={M.l + PW / 2} y={H - 4} className="axis-label" textAnchor="middle">
            Threshold (at least)
          </text>
          {points.map((p) => {
            const lo = p.bid ?? 0;
            const hi = p.ask ?? 1;
            return (
              <g key={p.threshold} className="quote">
                <line x1={sx(p.x)} x2={sx(p.x)} y1={sy(p.bid ?? lo)} y2={sy(p.ask ?? hi)} className="qbar" />
                {p.bid === null && <line x1={sx(p.x)} x2={sx(p.x)} y1={sy(0)} y2={sy(p.ask ?? 1)} className="qbar open" />}
                {p.ask === null && <line x1={sx(p.x)} x2={sx(p.x)} y1={sy(p.bid ?? 0)} y2={sy(1)} className="qbar open" />}
                {p.bid !== null && <line x1={sx(p.x) - 4} x2={sx(p.x) + 4} y1={sy(p.bid)} y2={sy(p.bid)} className="qbar" />}
                {p.ask !== null && <line x1={sx(p.x) - 4} x2={sx(p.x) + 4} y1={sy(p.ask)} y2={sy(p.ask)} className="qbar" />}
              </g>
            );
          })}
          {segments.map((s, i) => (
            <path key={i} d={s.d} className={s.dashed ? "curve dashed" : "curve"} />
          ))}
          {points
            .filter((p) => p.anchor && p.estimate !== null)
            .map((p) => (
              <circle
                key={`a${p.threshold}`}
                cx={sx(p.x)}
                cy={sy(p.estimate as number)}
                r={4}
                className={p.label === "quote_mid" ? "anchor" : "anchor hollow"}
              />
            ))}
          {h && (
            <g>
              <line x1={sx(h.x)} x2={sx(h.x)} y1={M.t} y2={M.t + PH} className="crosshair" />
              <circle cx={sx(h.x)} cy={sy(h.p)} r={4} className="anchor" />
            </g>
          )}
        </svg>
        {h && (
          <div className="tooltip" style={{ left: `${(sx(h.x) / W) * 100}%` }} role="status">
            <strong>{fmtPct(h.p, 1)}</strong> reach {Math.round(h.x * 10) / 10}+
            <div className="muted">{h.region === "extrapolated" ? "tail assumption" : h.region}</div>
            {hq && (
              <div>
                quote {fmtCents(hq.bid)}–{fmtCents(hq.ask)} · {hq.label.replace(/_/g, " ")}
              </div>
            )}
          </div>
        )}
      </div>
    </figure>
  );
}
