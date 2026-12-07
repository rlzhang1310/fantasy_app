// Typed access to the read-only backend API. Every view reads the same
// /api/projections rows, so a player's number is identical everywhere.

export type Platform = "espn" | "sleeper" | "yahoo";
export type Reception = "standard" | "half" | "ppr";
export type Position = "All" | "QB" | "RB" | "WR" | "TE" | "FLEX" | "K" | "D/ST";
export type FreezeStatus = "pregame" | "frozen" | "no_pregame_snapshot" | "awaiting_data";

export interface Meta {
  mode: "live" | "fixture";
  fixture_note: string | null;
  now: string;
  seasons: number[];
  season: number | null;
  week: number | null;
  weeks: number[];
  platforms: { key: Platform; label: string }[];
  receptions: { key: Reception; label: string; points: number }[];
  positions: Position[];
  last_publish: string | null;
  last_successful_refresh: { finished_at: string; status: string } | null;
  recent_runs: { run_id: number; started_at: string; finished_at: string | null; status: string; message: string | null }[];
  sources: { source: string; ok: number; checked_at: string; message: string }[];
  timezone_note: string;
  venue_summary?: VenueSummary | null;
  prophetx_summary?: ProphetXSummary | null;
}

/** Third-venue (ProphetX) state and counts from the last successful refresh. */
export interface ProphetXSummary {
  enabled: boolean;
  reason: string | null; // why it is off (no key, turned off)
  unauthorized: boolean;
  errors: string[];
  events: number;
  usable_lines: number;
  tightened: number;
  added: number;
  unchanged: number;
  conflicts: number;
  won: number;
  lost: number;
  dropped: number;
}

/** Second-venue (Polymarket) counts from the last successful refresh. */
export interface VenueSummary {
  events: number;
  mapped_markets: number;
  errors: string[];
  tightened: number;
  filled: number;
  unchanged: number;
  crossed: number;
  cleared_on_recheck: number;
  resolved_kalshi: number;
  resolved_polymarket: number;
  resolved_fallback: number;
}

export interface VenueQuoteRow {
  venue: "kalshi" | "polymarket" | string;
  ticker: string;
  market_id: string | null;
  bid: number | null;
  ask: number | null;
  relation: "base" | "equivalent" | "lower_bound" | "separate" | string;
  used: string; // "bid", "ask", "bid+ask" or "none"
  reason: string | null;
  observed_at: string | null;
}

export interface CrossResolution {
  winner: string;
  basis: "depth" | "fallback" | "missing_coverage";
  side: string;
  kalshi_depth: number | null;
  other_depth: number | null;
  reason: string;
  base_venue?: string;
  other_venue?: string;
  depth_unit?: string | null;
}

/** The ProphetX layer at one threshold, on top of the Kalshi + Polymarket baseline. */
export interface ProphetXLayer {
  outcome: "unchanged" | "tightened" | "added" | "not_used" | "won_conflict" | "lost_conflict" | "dropped" |
    "unresolved_cross" | string;
  base: [number | null, number | null];
  quote: [number | null, number | null];
  cross: { side: string; base_venue: string; base_price: number | null; prophetx_price: number | null;
    resolution?: CrossResolution } | null;
  discarded: { venue: string; ticker: string; side: string; value: number; why: string }[];
}

export interface CombineInfo {
  outcome: "kalshi_only" | "unchanged" | "tightened" | "filled" | "resolved" | "unresolved_cross" | string;
  cross: {
    side?: string; kalshi_bid?: number | null; kalshi_ask?: number | null; other_bid?: number | null;
    other_ask?: number | null; other_venue?: string; resolution?: CrossResolution;
  } | null;
  notes: string[];
  prophetx?: ProphetXLayer;
}

export interface Game {
  game_id: string;
  season: number;
  week: number;
  kickoff_utc: string;
  away_team: string;
  home_team: string;
  away_name: string;
  home_name: string;
  away_score: number | null;
  home_score: number | null;
  et_date: string;
  et_day: string;
  et_time: string;
  freeze_status: FreezeStatus;
  quote_time: string | null;
  snapshot_time: string | null;
  source: string | null;
}

export interface Schedule {
  season: number;
  week: number;
  weeks: number[];
  games: Game[];
}

export interface TeamEntry {
  team_id: string;
  name: string;
  nickname: string;
  status: "bye" | "available" | "unavailable";
  game: (Partial<Game> & { game_id: string; opponent: string; home_away: "home" | "away"; freeze_status: FreezeStatus }) | null;
}

export interface TeamsResponse {
  season: number;
  week: number;
  conferences: { conference: string; divisions: { division: string; teams: TeamEntry[] }[] }[];
}

export interface Row {
  subject_id: string;
  game_id: string;
  name: string;
  team: string;
  opponent: string;
  home_away: "home" | "away";
  position: Exclude<Position, "All" | "FLEX">;
  points: number | null; // null: actual result with no saved pregame forecast
  low: number | null;
  high: number | null;
  complete: boolean;
  missing_required: string[];
  coverage: Record<string, number>;
  flags: string[];
  kickoff_utc: string;
  et_day: string;
  et_time: string;
  quote_time: string | null;
  snapshot_time: string;
  source: string;
  freeze_status: FreezeStatus;
  rank: number | null;
  direct_market_mean: number | null;
  has_direct: boolean;
  kicker_confidence: string | null;
  result_status: ResultStatus;
  actual: number | null;
  actual_note: string | null;
  percentile: number | null;
  outcome: { p10: number; p50: number; p90: number } | null;
  forecast_available: boolean;
  actual_revision: number | null;
}

export type ResultStatus = "upcoming" | "in_progress" | "final" | "final_pending";

export interface ProjectionsResponse {
  season: number;
  week: number;
  platform: Platform;
  reception: Reception;
  rows: Row[];
}

export interface Contribution {
  key: string;
  label: string;
  status: string;
  stat_mean: number | null;
  stat_low: number | null;
  stat_high: number | null;
  points: number | null;
  points_low: number | null;
  points_high: number | null;
  weight: number | null;
  source: string;
  flags: string[];
  parts: Record<string, number>;
  ladder: string | null;
  note?: string;
  brackets?: { range: string; points: number; probability: number }[];
}

export interface LadderPoint {
  threshold: number;
  bid: number | null;
  ask: number | null;
  lower: number;
  upper: number;
  estimate: number | null;
  label: string;
  informative: boolean;
  anchor: boolean;
  tickers: string[];
  notes: string[];
  conflict: boolean;
  stale: boolean;
  fallback_age_s: number | null;
  venues?: VenueQuoteRow[] | null;
  combine?: CombineInfo | null;
}

export interface LadderData {
  stat: string;
  series: string[];
  settlement: string;
  mean: number;
  low: number;
  high: number;
  parts: Record<string, number>;
  quantiles: { p10: number; p50: number; p90: number };
  flags: string[];
  family: string;
  tail_params: Record<string, number>;
  tail_sensitivity: number;
  ladder: { points: LadderPoint[]; flags: string[] };
  curve: { x: number; p: number; region: string }[];
}

export interface DirectContract {
  ticker: string;
  series: string;
  type: "binary" | "scalar";
  display: string;
  threshold: number | null;
  bid: number | null;
  ask: number | null;
  mid: number | null;
  informative: boolean;
  note: string;
  market_mean?: number | null;
}

export interface PointsDistribution {
  method: string;
  mean: number;
  sd: number;
  quantiles: { p05: number; p10: number; p25: number; p50: number; p75: number; p90: number; p95: number };
  prob_below_zero: number;
  histogram: { x: number; p: number }[];
  components: string[];
  complete: boolean;
  note: string;
}

export interface SubjectDetail {
  subject: {
    subject_id: string;
    name: string;
    kalshi_name: string | null;
    team: string;
    opponent: string;
    position: string;
    kind: string;
    roster_status: string | null;
    coverage: Record<string, number>;
    flags: string[];
    missing_required: string[];
    complete: boolean;
    notes?: string[];
    kicker?: { name: string | null; confidence: string; reasons: string[]; evidence?: string[] };
    direct: {
      rules: string;
      contracts: DirectContract[];
      market_mean: { mean: number; low: number | null; high: number | null; note: string } | null;
      ours_under_contract_rules: { points: number; low: number; high: number; complete: boolean };
      participation_note: string;
      weight_in_projection: number;
    } | null;
  };
  game: Game;
  scoring: null | {
    points: number;
    low: number;
    high: number;
    contributions: Contribution[];
    missing: string[];
    missing_required: string[];
    complete: boolean;
  };
  ladders: Record<string, LadderData>;
  distribution: PointsDistribution | null;
  forecast_available: boolean;
  actual: SubjectActual;
  snapshot: {
    snapshot_time: string;
    quote_time: string | null;
    source: string;
    model_version: string;
    estimation_version: string;
    historical_version: string;
    freeze_status: FreezeStatus;
    frozen_at: string | null;
  };
  preset: {
    key: string;
    label: string;
    version: string;
    verified_on: string;
    reception: number;
    sources: { title: string; url: string }[];
    assumptions: string[];
    league?: boolean; // scored with an imported league's rules
  };
}

export interface SubjectActual {
  result_status: ResultStatus;
  actual: number | null;
  actual_note: string | null;
  percentile: number | null;
  outcome: { p10: number; p50: number; p90: number } | null;
  forecast_available: boolean;
  stats: Record<string, number | number[]> | null;
  source: string | null;
  updated_at: string | null;
  // League player panel only: the lineup row's live numbers.
  live?: number | null;
  pregame?: number | null;
  projected_final?: number | null;
  remaining?: number | null;
  projection_basis?: ProjectionBasis;
  fraction_remaining?: number | null;
  clock?: GameClock | null;
}

// ---- My League -------------------------------------------------------------------------------

export type Provider = "espn" | "sleeper" | "yahoo";

export interface LeagueListItem {
  league_key: string;
  provider: Provider;
  league_id: string;
  season: number;
  name: string;
  connection: "live" | "snapshot";
  user_team_id: string | null;
  imported_at: string;
  last_sync_at: string | null;
  last_sync_ok: number | null;
  sync_message: string | null;
  current_week: number | null;
}

export interface LeagueSummary {
  league_key: string;
  provider: Provider;
  league_id: string;
  season: number;
  name: string;
  connection: "live" | "snapshot";
  user_team_id: string | null;
  current_week: number | null;
  imported_at: string;
  last_sync_at: string | null;
  last_sync_ok: boolean;
  sync_message: string | null;
  weeks: number[];
  season_weeks: number[];
  roster_slots: string[];
  scoring_notes: string[];
  scoring_gaps: { rule: string; positions: string[]; impact: number; text: string }[];
  tiebreak: string | null;
  teams: { team_id: string; name: string; owner_name: string }[];
}

export interface ImportResult {
  status: "imported" | "choose_league" | "choose_team" | "auth_required" | "private" | "error";
  league_key?: string;
  team_id?: string | null;
  week?: number;
  connection?: string;
  message?: string;
  provider?: Provider;
  user_id?: string;
  leagues?: { league_id: string; name: string; season: number; teams: number | null; status: string }[];
  teams?: { team_id: string; name: string; owner_name: string }[];
  login_url?: string;
  snapshot?: { league_id?: string; season?: number; api_url?: string };
}

export type StarterState = "upcoming" | "in_progress" | "final" | "final_pending" | "bye" | "empty" | "unavailable";

/** The NFL game clock as last fetched (shared ESPN scoreboard feed). */
export interface GameClock {
  game_id: string;
  state: "pre" | "in" | "post";
  status: string;
  period: number | null;
  clock_seconds: number | null;
  display: string | null; // "Q3 4:07", "Halftime", "End of Q2", "OT 2:11", "Final"
  home_score: number | null;
  away_score: number | null;
  fetched_at: string;
  source: string;
}

/** How a starter's projected final is formed: pregame mean (not started), scored + pace-based remaining (live),
 * the actual (final), zero (bye/empty), unavailable (live without clock or score), missing (no forecast). */
export type ProjectionBasis = "pregame" | "pace" | "final" | "zero" | "unavailable" | "missing";

export interface MatchupStarter {
  slot: string;
  slot_label: string;
  name: string;
  position: string;
  nfl_team: string | null;
  subject_id: string | null;
  mapping: string;
  state: StarterState;
  contribution: "forecast" | "actual" | "zero" | "missing";
  game_id: string | null;
  kickoff_utc: string | null;
  opponent: string | null;
  forecast: { mean: number; p10: number; p50: number; p90: number; complete: boolean; basis: string } | null;
  live_points: number | null;
  actual: number | null;
  actual_source: string | null;
  percentile: number | null;
  gaps: string[];
  notes: string[];
  projected_final?: number | null;
  projection_basis?: ProjectionBasis;
  remaining?: number | null;
  fraction_remaining?: number | null;
  clock?: GameClock | null;
}

export interface BenchPlayer extends MatchupStarter {
  points: number | null;
}

export interface Bins {
  width: number;
  bins: { x0: number; x1: number; p: number }[];
}

export interface TeamDist {
  mean: number;
  median: number;
  p05: number;
  p10: number;
  p90: number;
  p95: number;
  collapsed: boolean;
  histogram: Bins;
}

export interface Coverage {
  projected: number;
  starters: number;
}

export interface LegBlock {
  week: number;
  lineup: boolean;
  points: number;
  official: number | null;
  adjustment: number | null;
  all_final: boolean;
  started: boolean;
  starters_remaining: number;
  expected: number | null;
  coverage: Coverage;
}

/** One side of a matchup (A or B). Points are cumulative over every leg of the matchup. */
export interface TeamBlock {
  team_id: string;
  name: string | null;
  owner_name: string | null;
  current_points: number;
  provider_total: number | null;
  adjustment: number | null;
  all_final: boolean;
  started: boolean;
  starters_remaining: number;
  expected_points: number | null;
  live_using_pregame: string[]; // in progress without a live projection (no clock or live score)
  live_pace?: string[]; // in progress with a pace-based projected final
  lineup_pending: boolean;
  coverage: Coverage;
  legs: LegBlock[];
  starters: MatchupStarter[]; // the selected week's lineup
}

export interface Matchup {
  key: string;
  week: number;
  legs: number[];
  leg_index: number;
  simulation: {
    draws: number;
    team?: TeamDist;
    opponent?: TeamDist;
    margin?: {
      mean: number;
      median: number;
      p05: number;
      p10: number;
      p90: number;
      p95: number;
      win: number | null;
      tie: number | null;
      loss: number | null;
      collapsed: boolean;
      histogram: Bins;
    };
  };
  mine: TeamBlock;
  opponent: TeamBlock | null;
  coverage_gaps: string[];
  probability_withheld: boolean;
  incomplete: boolean;
  awaiting_scores: string[];
  complete: boolean;
  // "mine"/"theirs" are side A/B; outcome is from A's point of view.
  result: { mine: number; theirs: number; margin: number; outcome: "Win" | "Loss" | "Tie"; winner: string | null } | null;
  scoring_notes: string[];
  precision: number;
  tiebreak: string | null;
  assumption: string;
  starters_remaining: number;
  live_estimate?: boolean; // projections and win probability include pace-based live estimates
}

export type PairingKind = "regular" | "playoff" | "consolation" | "bye";

export interface Pairing {
  key: string;
  kind: PairingKind;
  label: string | null;
  weeks: number[];
  leg: number;
  legs_total: number;
  teams: (string | null)[];
  placeholders: (string | null)[];
}

export interface MatchupResponse {
  league: LeagueSummary;
  week: number;
  team_id: string | null; // side A
  pairing: Pairing | null;
  matchup: Matchup | null;
  is_mine?: boolean;
  opponent_placeholder?: string | null;
  message?: string;
  // Bench and IR (never counted): the same fields as starters, plus the host-reported points.
  bench?: BenchPlayer[];
  opponent_bench?: BenchPlayer[];
  lineup_locked?: boolean;
  lineup_updated_at?: string | null;
  live?: LiveStatus;
}

export type RowStatus = "upcoming" | "live" | "final" | "lineup_pending" | "projections_pending" | "bye" | "tbd";

export interface ScoreboardSide {
  team_id: string | null;
  name: string | null;
  placeholder: string | null; // "Winner of Quarterfinal 2", "Opponent TBD", "Bye"
  owner_name?: string | null;
  current_points?: number;
  expected_points?: number | null;
  lineup_pending?: boolean;
  coverage?: Coverage;
  all_final?: boolean;
  started?: boolean;
  provider_total?: number | null;
  live_estimate?: boolean;
  legs?: { week: number; lineup: boolean; points: number; all_final: boolean }[];
}

export interface ScoreboardRow extends Pairing {
  is_mine: boolean;
  status: RowStatus;
  sides: ScoreboardSide[];
}

export interface WeekSchedule {
  status: "published" | "not_published" | "never_fetched" | "snapshot";
  fetched_at: string | null;
  error: string | null;
  error_at: string | null;
  freshness: "fresh" | "stale" | "missing" | "snapshot";
}

export interface ScoreboardResponse {
  league: LeagueSummary;
  week: number;
  matchups: ScoreboardRow[];
  my_matchup: string | null;
  schedule: WeekSchedule;
  refresh?: { status: string; message?: string };
  live?: LiveStatus;
}

/** Freshness of the live numbers: the page polls every ``poll_seconds`` while ``active``. */
export interface LiveStatus {
  active: boolean;
  poll_seconds: number;
  clock_fetched_at: string | null;
  clock_error: string | null;
  scores_updated_at: string | null; // last successful fetch of the league's scores
  scores_error: string | null;
  scores_error_at: string | null;
  estimate: "pace";
  now: string;
}

async function send<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(path, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
    credentials: "same-origin",
  });
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const b = await res.json();
      if (b?.detail) detail = String(b.detail);
    } catch {
      /* keep status text */
    }
    throw new Error(detail);
  }
  return (await res.json()) as T;
}

async function get<T>(path: string, params: Record<string, string | number | undefined | null> = {}): Promise<T> {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") qs.set(k, String(v));
  const url = qs.toString() ? `${path}?${qs}` : path;
  const res = await fetch(url);
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (body?.detail) detail = String(body.detail);
    } catch {
      /* keep status text */
    }
    throw new Error(detail);
  }
  return (await res.json()) as T;
}

export const api = {
  meta: () => get<Meta>("/api/meta"),
  schedule: (season?: number, week?: number) => get<Schedule>("/api/schedule", { season, week }),
  teams: (season?: number, week?: number) => get<TeamsResponse>("/api/teams", { season, week }),
  projections: (p: { season?: number; week?: number; platform: Platform; reception: Reception; position: Position; game_id?: string; team?: string; q?: string }) =>
    get<ProjectionsResponse>("/api/projections", p),
  subject: (p: { game_id: string; subject_id: string; platform: Platform; reception: Reception }) =>
    get<SubjectDetail>("/api/subject", p),
  leagues: () => send<{ leagues: LeagueListItem[]; yahoo: { configured: boolean; connected: boolean; oob: boolean } }>("GET", "/api/leagues"),
  importLeague: (body: { provider?: Provider; input: string; user_id?: string }) =>
    send<ImportResult>("POST", "/api/leagues/import", body),
  importSnapshot: (body: unknown) => send<ImportResult>("POST", "/api/leagues/snapshot", body),
  league: (key: string) => send<LeagueSummary>("GET", `/api/leagues/${encodeURIComponent(key)}`),
  chooseTeam: (key: string, team_id: string) =>
    send<LeagueSummary>("POST", `/api/leagues/${encodeURIComponent(key)}/team`, { team_id }),
  refreshLeague: (key: string) =>
    send<{ status: string; message?: string; league: LeagueSummary }>("POST", `/api/leagues/${encodeURIComponent(key)}/refresh`),
  deleteLeague: (key: string) => send<{ ok: boolean }>("DELETE", `/api/leagues/${encodeURIComponent(key)}`),
  matchup: (key: string, week?: number, opts: { matchup?: string; team_id?: string } = {}) => {
    const q = new URLSearchParams();
    if (week) q.set("week", String(week));
    if (opts.matchup) q.set("matchup", opts.matchup);
    if (opts.team_id) q.set("team_id", opts.team_id);
    const qs = q.toString();
    return send<MatchupResponse>("GET", `/api/leagues/${encodeURIComponent(key)}/matchup${qs ? `?${qs}` : ""}`);
  },
  scoreboard: (key: string, week?: number) =>
    send<ScoreboardResponse>("GET", `/api/leagues/${encodeURIComponent(key)}/scoreboard${week ? `?week=${week}` : ""}`),
  refreshWeek: (key: string, week: number) =>
    send<ScoreboardResponse>("POST", `/api/leagues/${encodeURIComponent(key)}/weeks/${week}/refresh`),
  /** Player detail under a league's scoring, with the lineup's own actual and percentile. */
  leagueSubject: (key: string, week: number, game_id: string, subject_id: string) =>
    send<SubjectDetail>("GET", `/api/leagues/${encodeURIComponent(key)}/subject?${new URLSearchParams({ week: String(week), game_id, subject_id })}`),
  yahooCode: (code: string) => send<{ connected: boolean }>("POST", "/api/yahoo/code", { code }),
};
