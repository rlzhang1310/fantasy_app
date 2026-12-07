import type { PointsDistribution } from "../api";
import { fmtPts, ordinal } from "../logic";
import type { Marker } from "./HistogramChart";
import { HistogramChart } from "./HistogramChart";

// The frozen pregame histogram of a player's fantasy points (1-point buckets)
// from the naive independent-components convolution. Shaded: 10th–90th
// percentile. When the game is final, an Actual marker is added.

export function PointsDistributionChart({
  dist,
  label,
  actual,
  percentile,
  live,
}: {
  dist: PointsDistribution;
  label: string;
  actual?: number | null;
  percentile?: number | null;
  live?: number | null; // points so far in a game in progress: never given a percentile
}) {
  const q = dist.quantiles;
  const bins = dist.histogram.map((b) => ({ x0: b.x - 0.5, x1: b.x + 0.5, p: b.p }));
  const markers: Marker[] = [
    { x: q.p50, label: "Median", kind: "median" },
    { x: dist.mean, label: "Mean", kind: "mean" },
  ];
  if (actual !== null && actual !== undefined) {
    markers.push({
      x: actual,
      label: `Actual ${fmtPts(actual)}${percentile !== null && percentile !== undefined ? ` · ${ordinal(percentile)} pct` : ""}`,
      kind: "actual",
    });
  }
  if (live !== null && live !== undefined && (actual === null || actual === undefined)) {
    markers.push({ x: live, label: `Scored so far ${fmtPts(live)}`, kind: "live" });
  }
  return (
    <HistogramChart
      title={`${label}: distribution of fantasy points`}
      bins={bins}
      band={[q.p10, q.p90]}
      markers={markers}
      xLabel="Fantasy points"
      ariaLabel={`${label} fantasy points distribution: median ${fmtPts(q.p50)}, 10th–90th percentile ${fmtPts(q.p10)}–${fmtPts(q.p90)}${
        actual !== null && actual !== undefined ? `, actual ${fmtPts(actual)}`
          : live !== null && live !== undefined ? `, scored so far ${fmtPts(live)} (game in progress)` : ""
      }`}
    />
  );
}
