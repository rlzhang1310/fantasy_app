// Pure helpers shared by views. Kept free of React so they are easy to test.
import type { Game, Position, ResultStatus, Row, ProjectionBasis } from "./api";

export const FLEX = new Set(["RB", "WR", "TE"]);

export function matchesPosition(position: string, filter: Position): boolean {
  if (filter === "All") return true;
  if (filter === "FLEX") return FLEX.has(position);
  return position === filter;
}

export interface TimeSlot {
  time: string; // "4:05 PM ET"
  kickoff_utc: string;
  games: Game[];
}
export interface DayGroup {
  day: string; // "Sunday, Dec 6"
  date: string;
  slots: TimeSlot[];
}

/** Season -> week -> day -> exact kickoff time -> matchup, in ET. */
export function groupSchedule(games: Game[]): DayGroup[] {
  const sorted = [...games].sort((a, b) => a.kickoff_utc.localeCompare(b.kickoff_utc) || a.game_id.localeCompare(b.game_id));
  const days: DayGroup[] = [];
  for (const g of sorted) {
    let day = days.find((d) => d.date === g.et_date);
    if (!day) {
      day = { day: g.et_day, date: g.et_date, slots: [] };
      days.push(day);
    }
    // Group by the exact kickoff instant, so 4:05 and 4:25 stay separate.
    let slot = day.slots.find((s) => s.kickoff_utc === g.kickoff_utc);
    if (!slot) {
      slot = { time: g.et_time, kickoff_utc: g.kickoff_utc, games: [] };
      day.slots.push(slot);
    }
    slot.games.push(g);
  }
  return days;
}

/** Rows are ranked on full precision by the API; this only formats. */
export function fmtPts(v: number | null | undefined, digits = 1): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  return v.toFixed(digits);
}

export function fmtPct(v: number | null | undefined, digits = 0): string {
  if (v === null || v === undefined) return "–";
  return `${(v * 100).toFixed(digits)}%`;
}

export function fmtCents(v: number | null | undefined): string {
  if (v === null || v === undefined) return "–";
  const c = v * 100;
  return `${Number.isInteger(Math.round(c * 100) / 100) ? c.toFixed(0) : c.toFixed(1)}¢`;
}

/** "3:42:10 PM ET": a time of day with seconds, for live update stamps. */
export function fmtClockTime(iso: string | null | undefined): string {
  if (!iso) return "–";
  return new Date(iso).toLocaleTimeString("en-US", { timeZone: "America/New_York", hour: "numeric", minute: "2-digit",
    second: "2-digit" }) + " ET";
}

export function fmtTime(iso: string | null | undefined): string {
  if (!iso) return "–";
  const d = new Date(iso);
  return (
    d.toLocaleString("en-US", {
      timeZone: "America/New_York",
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "2-digit",
    }) + " ET"
  );
}

export function coverageSummary(cov: Record<string, number>): string {
  const parts: string[] = [];
  const order: [string, string][] = [
    ["market", "mkt"],
    ["derived", "derived"],
    ["historical", "hist"],
    ["unavailable", "missing"],
  ];
  for (const [k, label] of order) if (cov[k]) parts.push(`${cov[k]} ${label}`);
  return parts.join(" · ");
}

export const FREEZE_LABEL: Record<string, string> = {
  pregame: "Pregame (updating)",
  frozen: "Frozen at final pregame snapshot",
  no_pregame_snapshot: "No pregame snapshot captured",
  awaiting_data: "Awaiting market data",
};

export const FLAG_TEXT: Record<string, string> = {
  tail_material: "Tail assumption moves the mean materially",
  conflicting_quotes: "Conflicting quotes across the ladder",
  stale_quotes: "Stale quotes",
  sparse: "Few informative thresholds",
  single_threshold: "Single threshold: mean relies on a tail assumption",
  uses_recent_observation: "Uses a recent (older) pregame quote",
  bounds_only: "Only wide quotes: midpoint of bounds",
  prior_within_bounds: "Quotes too wide: historical prior within quote bounds",
  insufficient: "Insufficient quotes",
  kicker_assignment_uncertain: "Kicker assignment uncertain",
  backup_passer_not_covered: "Backup passer INTs not covered",
  derived_from_yards: "Receptions derived from yards",
  no_team_yards_market: "No team-yards market",
};

export function sortRows(rows: Row[], dir: "desc" | "asc"): Row[] {
  const sign = dir === "desc" ? -1 : 1;
  return [...rows].sort((a, b) => {
    if (a.complete !== b.complete) return a.complete ? -1 : 1;
    // Actual-only rows (no saved forecast) sort after forecasts, by actual points.
    if ((a.points === null) !== (b.points === null)) return a.points === null ? 1 : -1;
    if (a.points === null || b.points === null) return (b.actual ?? 0) - (a.actual ?? 0) || a.name.localeCompare(b.name);
    return sign * (a.points - b.points) || a.name.localeCompare(b.name);
  });
}

/** 86 -> "86th", 1 -> "1st", 22 -> "22nd". */
export function ordinal(n: number): string {
  const k = Math.round(n);
  const tens = k % 100;
  const suf = tens >= 11 && tens <= 13 ? "th" : ({ 1: "st", 2: "nd", 3: "rd" } as Record<number, string>)[k % 10] ?? "th";
  return `${k}${suf}`;
}

export interface ResultLike {
  result_status: ResultStatus | "bye" | "empty" | "unavailable";
  projected: number | null; // pregame forecast mean (null: forecast unavailable)
  actual: number | null;
  live?: number | null;
  percentile: number | null;
  // My League only: how the projected final is formed while the game is on, and its value.
  basis?: ProjectionBasis;
  projectedFinal?: number | null;
}

/** Shared player-result sentence: "Final · Projected 14.0 · Actual 22.0 · 86th percentile". */
export function resultParts(r: ResultLike): string[] {
  const proj = r.projected === null ? null : `Projected ${fmtPts(r.projected)}`;
  switch (r.result_status) {
    case "final": {
      const out = ["Final"];
      if (proj) out.push(proj);
      out.push(`Actual ${fmtPts(r.actual)}`);
      out.push(r.percentile !== null ? `${ordinal(r.percentile)} percentile` : "Pregame forecast unavailable");
      return out;
    }
    case "final_pending":
      return ["Final", ...(proj ? [proj] : []), "Awaiting score"];
    case "in_progress":
      return [
        "In progress",
        ...(r.live !== null && r.live !== undefined ? [`Live ${fmtPts(r.live)}`] : []),
        proj ? `${proj} (pregame forecast)` : "Pregame forecast unavailable",
      ];
    case "bye":
      return ["Bye", "0.0"];
    case "empty":
      return ["Empty slot", "0.0"];
    case "unavailable":
      return ["No forecast"];
    default:
      return [proj ?? "Pregame forecast unavailable"];
  }
}

/** Signed difference for display: "+6.3", "−2.1" (true minus sign), "0.0". */
export function fmtSigned(v: number | null | undefined, digits = 1): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "–";
  const r = Number(v.toFixed(digits));
  if (r === 0) return (0).toFixed(digits);
  return `${r > 0 ? "+" : "−"}${Math.abs(r).toFixed(digits)}`;
}

export interface PointsValue {
  key: "actual" | "projected" | "diff" | "final";
  value: string; // formatted number, or "–"
  unit: string; // "actual", "live", "projected", "vs projection", ...
}

/**
 * The labelled numbers shown for one player everywhere (lineups, Games, Teams):
 * "18.4 actual · 12.1 projected · +6.3". An unplayed game shows "– actual" so it
 * never looks like a genuine zero; the difference appears only for a final score
 * with a pregame projection.
 */
export function pointsValues(r: ResultLike): PointsValue[] {
  const proj: PointsValue = { key: "projected", value: fmtPts(r.projected), unit: "projected" };
  const hasProj = r.projected !== null;
  switch (r.result_status) {
    case "final":
      return [
        { key: "actual", value: fmtPts(r.actual), unit: "actual" },
        ...(hasProj ? [proj, { key: "diff" as const, value: fmtSigned((r.actual ?? 0) - (r.projected ?? 0)), unit: "vs projection" }] : []),
      ];
    case "in_progress":
      if (r.basis !== undefined) {
        // "9.4 scored · 16.0 pregame · 14.5 proj. final": the frozen pregame value stays for comparison.
        const scored = r.live === null || r.live === undefined ? "–" : fmtPts(r.live);
        return [
          { key: "actual", value: scored, unit: "scored" },
          ...(hasProj ? [{ ...proj, unit: "pregame" }] : []),
          { key: "final", value: r.basis === "pace" ? fmtPts(r.projectedFinal) : "–", unit: "proj. final" },
        ];
      }
      return [{ key: "actual", value: fmtPts(r.live), unit: r.live === null || r.live === undefined ? "in progress" : "live" },
        ...(hasProj ? [proj] : [])];
    case "bye":
      return [{ key: "actual", value: fmtPts(0), unit: "bye" }];
    case "empty":
      return [{ key: "actual", value: fmtPts(0), unit: "empty slot" }];
    default:
      return [{ key: "actual", value: "–", unit: "actual" }, ...(hasProj ? [proj] : [])];
  }
}

/** Short text equivalent of the range indicator: "84th percentile", "range 6.0–24.0", or why there is none. */
export function rangeText(r: ResultLike, range: { p10: number; p90: number } | null | undefined): string | null {
  if (r.result_status === "bye" || r.result_status === "empty") return null;
  if (r.result_status === "final") {
    if (r.percentile !== null && range) return `${ordinal(r.percentile)} percentile`;
    return "no pregame forecast";
  }
  if (r.result_status === "final_pending") return "awaiting official score";
  if (r.result_status === "in_progress" && r.basis === "pace") return "pace-based estimate";
  if (r.result_status === "in_progress" && r.basis !== undefined && r.basis !== "pace") return "live projection unavailable";
  if (!range) return "no pregame forecast";
  return `range ${fmtPts(range.p10)}–${fmtPts(range.p90)}`;
}

/** "Sun 1:00 PM ET": a kickoff within the week, in ET. */
export function fmtKickoff(iso: string | null | undefined): string {
  if (!iso) return "–";
  const d = new Date(iso);
  const day = d.toLocaleString("en-US", { timeZone: "America/New_York", weekday: "short" });
  const time = d.toLocaleString("en-US", { timeZone: "America/New_York", hour: "numeric", minute: "2-digit" });
  return `${day} ${time} ET`;
}
