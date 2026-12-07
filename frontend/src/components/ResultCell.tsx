import type { ResultLike } from "../logic";
import { fmtPts, pointsValues, rangeText } from "../logic";

// Shared player-points rendering for Games, Teams, Rankings and My League:
//   18.4 actual · 12.1 projected · +6.3      [──■■■■■■●──]  84th percentile
// The numbers carry their own labels, so they read without a click or a tooltip.
// The bar shades the pregame 10th–90th percentile OUTCOME range (not the quote-based
// range of the mean) and marks a final score with a dot. Its text equivalent sits beside it.

export type Domain = [number, number];

/** A shared x-domain for several range bars (a lineup, a table), so rows are comparable. Always includes 0. */
export function rangeDomain(items: { range?: { p10: number; p90: number } | null; actual?: number | null }[]): Domain {
  let lo = 0;
  let hi = 10;
  for (const it of items) {
    if (it.range) {
      lo = Math.min(lo, it.range.p10);
      hi = Math.max(hi, it.range.p90);
    }
    if (it.actual !== null && it.actual !== undefined) {
      lo = Math.min(lo, it.actual);
      hi = Math.max(hi, it.actual);
    }
  }
  return [lo, hi];
}

export function RangeBar({ range, actual, domain }: {
  range: { p10: number; p50: number; p90: number };
  actual: number | null;
  domain?: Domain;
}) {
  // The domain always includes the actual, so a result outside the range stays visible.
  const lo = Math.min(domain?.[0] ?? range.p10, range.p10, actual ?? range.p10);
  const hi = Math.max(domain?.[1] ?? range.p90, range.p90, actual ?? range.p90);
  const x = (v: number) => 5 + ((v - lo) / (hi - lo || 1)) * 110;
  const outside = actual !== null && (actual < range.p10 || actual > range.p90);
  return (
    <svg className="rangebar" viewBox="0 0 120 14" role="img"
      aria-label={`Pregame 10th–90th percentile ${fmtPts(range.p10)}–${fmtPts(range.p90)}${actual !== null ? `, final ${fmtPts(actual)}${outside ? " (outside the range)" : ""}` : ""}`}>
      <line className="rb-track" x1={5} x2={115} y1={7} y2={7} />
      <rect className="rb-band" x={x(range.p10)} width={Math.max(x(range.p90) - x(range.p10), 1.5)} y={3} height={8} rx={2} />
      <line className="rb-median" x1={x(range.p50)} x2={x(range.p50)} y1={2} y2={12} />
      {actual !== null && <circle className="rb-actual" cx={x(actual)} cy={7} r={3.6} />}
    </svg>
  );
}

export function ResultCell({
  r,
  outcome,
  compact = false,
  domain,
  kickoff,
}: {
  r: ResultLike;
  outcome?: { p10: number; p50: number; p90: number } | null;
  compact?: boolean;
  domain?: Domain;
  kickoff?: string | null; // shown for a game that hasn't started
}) {
  const values = pointsValues(r);
  const final = r.result_status === "final";
  const note = rangeText(r, outcome);
  const showBar = !compact && outcome && r.result_status !== "bye" && r.result_status !== "empty";
  return (
    <span className={`pp st-${r.result_status}`}>
      <span className="pp-nums">
        {values.map((v, i) => (
          <span key={v.key} className={`pp-v pp-${v.key}${v.key === "diff" ? (v.value.startsWith("+") ? " up" : v.value.startsWith("−") ? " down" : "") : ""}`}>
            {i > 0 && <span className="pp-sep" aria-hidden="true"> · </span>}
            <span className="pp-num">{v.value}</span>
            {v.key !== "diff" && <span className="pp-unit"> {v.unit}</span>}
            {v.key === "diff" && <span className="sr-only"> {v.unit}</span>}
          </span>
        ))}
        {kickoff && r.result_status === "upcoming" && <span className="pp-kick"> · {kickoff}</span>}
      </span>
      {!compact && (note || showBar) && (
        <span className="pp-range">
          {showBar && <RangeBar range={outcome} actual={final ? r.actual : null} domain={domain} />}
          {note && <span className={`pp-note${final && r.percentile !== null ? " pct" : ""}`}>{note}</span>}
        </span>
      )}
    </span>
  );
}
