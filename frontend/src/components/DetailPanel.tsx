import { useEffect, useState } from "react";
import { api } from "../api";
import type { Contribution, LadderData, LadderPoint, Platform, PointsDistribution, Reception, SubjectDetail } from "../api";

function StatLine({ stats }: { stats: Record<string, number | number[]> }) {
  const labels: Record<string, string> = {
    pass_yds: "pass yds", pass_td: "pass TD", pass_int: "INT", rush_yds: "rush yds", rec: "rec", rec_yds: "rec yds",
    td: "TD", two_pt: "2-pt", fumbles_lost: "fum lost", fg_made: "FG", fg_missed: "FG miss", pat_made: "XP",
    pat_missed: "XP miss", sacks: "sacks", def_int: "INT", fumble_recoveries: "fum rec", dst_td: "TD",
    safeties: "safety", blocked_kicks: "blocks", points_allowed_scoreboard: "pts allowed", yards_allowed: "yds allowed",
  };
  const parts = Object.entries(stats)
    .filter(([k, v]) => labels[k] && typeof v === "number" && v !== 0)
    .map(([k, v]) => `${Math.round((v as number) * 10) / 10} ${labels[k]}`);
  return <p className="small">Stat line: {parts.length ? parts.join(", ") : "no recorded stats"}</p>;
}
import { FLAG_TEXT, FREEZE_LABEL, fmtCents, fmtPct, fmtPts, fmtTime, ordinal } from "../logic";
import { ResultCell } from "./ResultCell";
import { useFetch } from "../state";
import { ExceedanceChart } from "./ExceedanceChart";
import { PointsDistributionChart } from "./PointsDistributionChart";

const STATUS_TEXT: Record<string, string> = {
  market: "Market",
  derived: "Derived",
  historical: "Historical",
  unavailable: "Missing",
  zero: "Zero by rule",
};

const LABEL_TEXT: Record<string, string> = {
  quote_mid: "quote midpoint",
  interpolated: "interpolated (wide quote)",
  recent_observation: "recent pregame quote",
  bound_constrained: "clipped to quote bounds",
  curve_within_bounds: "curve within bounds",
  bounds_midpoint: "midpoint of bounds",
  historical_prior_within_bounds: "historical prior within bounds",
  insufficient: "insufficient",
};

function fmtStat(v: number | null | undefined): string {
  if (v === null || v === undefined) return "–";
  return Math.abs(v) >= 20 ? v.toFixed(1) : v.toFixed(2);
}

const VENUE_NAME: Record<string, string> = { kalshi: "Kalshi", polymarket: "Polymarket", prophetx: "ProphetX" };
const PX_TEXT: Record<string, string> = {
  tightened: "tightened the interval",
  added: "added this threshold",
  unchanged: "no effect (inside the existing interval)",
  not_used: "not used",
  unresolved_cross: "conflicted with the baseline; baseline kept (no decision recorded)",
};

/** One line on what ProphetX did at this threshold, including who won a conflict and why. */
function ProphetXLine({ p }: { p: LadderPoint }) {
  const x = p.combine?.prophetx;
  if (!x) return null;
  const r = x.cross?.resolution;
  const other = VENUE_NAME[x.cross?.base_venue ?? "kalshi"] ?? x.cross?.base_venue;
  const why = r
    ? r.basis === "depth"
      ? `depth ${r.kalshi_depth ?? "?"} on ${other} vs ${r.other_depth ?? "?"} on ProphetX`
      : r.basis === "fallback"
        ? `depth not comparable, fresh ${other} quote kept`
        : `depth not comparable and the ${other} quote is stale`
    : "";
  const text =
    x.outcome === "won_conflict"
      ? `won a conflict with ${other} (${why})`
      : x.outcome === "lost_conflict"
        ? `lost a conflict to ${other} (${why})`
        : x.outcome === "dropped"
          ? `conflict left this threshold without a quote (${why})`
          : PX_TEXT[x.outcome] ?? x.outcome;
  return <div>→ ProphetX {text}</div>;
}
const OUTCOME_TEXT: Record<string, string> = {
  tightened: "tightened by the second venue",
  filled: "threshold filled by the second venue",
  unchanged: "Kalshi already best",
  resolved: "crossed venues: settled by depth",
  unresolved_cross: "crossed venues: Kalshi kept",
};

/** Each venue's own bid/ask at one threshold, what was used, and how a conflict was settled. */
export function VenueCell({ p }: { p: LadderPoint }) {
  if (!p.venues || p.venues.length === 0) return null;
  const res = p.combine?.cross?.resolution;
  return (
    <div className="venues small">
      {p.venues.map((v) => (
        <div key={v.ticker} className={v.used === "none" ? "muted" : ""}>
          {VENUE_NAME[v.venue] ?? v.venue} {fmtCents(v.bid)}–{fmtCents(v.ask)}
          {v.used !== "none" ? ` (${v.used.replace("+", " and ")} used)` : " (not used)"}
          {v.observed_at && <span className="muted"> · {fmtTime(v.observed_at)}</span>}
          {v.reason && v.venue !== "kalshi" && <span className="muted"> · {v.reason}</span>}
        </div>
      ))}
      {p.combine && p.combine.outcome !== "kalshi_only" && (
        <div>
          → {OUTCOME_TEXT[p.combine.outcome] ?? p.combine.outcome}
          {res && (
            <>
              : {VENUE_NAME[res.winner] ?? res.winner} won
              {res.basis === "depth"
                ? ` (depth ${res.kalshi_depth ?? "?"} on Kalshi vs ${res.other_depth ?? "?"} on Polymarket)`
                : ` (fallback: ${res.reason.split(": fallback to ")[1] ?? res.reason})`}
            </>
          )}
        </div>
      )}
      <ProphetXLine p={p} />
    </div>
  );
}

function LadderTable({ data }: { data: LadderData }) {
  const multi = data.ladder.points.some((p) => p.venues && p.venues.length > 0);
  return (
    <table className="ladder">
      <caption>Quotes and estimates by threshold{multi && " (Kalshi with Polymarket and ProphetX where comparable)"}</caption>
      <thead>
        <tr>
          <th scope="col">At least</th>
          <th scope="col" className="num">{multi ? "Bid used" : "YES bid"}</th>
          <th scope="col" className="num">{multi ? "Ask used" : "YES ask"}</th>
          <th scope="col" className="num">Bounds</th>
          <th scope="col" className="num">Estimate</th>
          <th scope="col">Basis</th>
          {multi && <th scope="col">Venues</th>}
        </tr>
      </thead>
      <tbody>
        {data.ladder.points.map((p) => (
          <tr key={p.threshold} className={p.conflict ? "conflict" : ""}>
            <td>{Math.round((p.threshold + 0.5) * 10) / 10}+</td>
            <td className="num">{fmtCents(p.bid)}</td>
            <td className="num">{fmtCents(p.ask)}</td>
            <td className="num muted">
              {fmtPct(p.lower)}–{fmtPct(p.upper)}
            </td>
            <td className="num strong">{fmtPct(p.estimate, 1)}</td>
            <td className="small">
              {LABEL_TEXT[p.label] ?? p.label}
              {p.stale && " · stale"}
              {p.conflict && " · conflicting"}
              {p.fallback_age_s !== null && ` · ${Math.round(p.fallback_age_s / 60)} min old`}
              {p.notes.length > 0 && <span className="muted"> · {p.notes.join("; ")}</span>}
            </td>
            {multi && (
              <td>
                <VenueCell p={p} />
              </td>
            )}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function StatPanel({ c, data }: { c: Contribution; data: LadderData }) {
  const parts = Object.entries(data.parts).filter(([, v]) => Math.abs(v) >= 0.005);
  return (
    <section className="stat-panel" aria-label={`${c.label} market detail`}>
      <ExceedanceChart data={data} label={c.label} />
      <div className="uncertainty">
        <p>
          <strong>Expected {c.label.toLowerCase()}: {fmtStat(data.mean)}</strong>{" "}
          <span className="muted">
            (range from quotes {fmtStat(data.low)}–{fmtStat(data.high)}: how far the mean moves if every threshold sits at
            its bid or its ask)
          </span>
        </p>
        <p className="muted">
          Outcome spread, not uncertainty in the mean: 10th–90th percentile of the estimated distribution is{" "}
          {fmtStat(data.quantiles.p10)}–{fmtStat(data.quantiles.p90)} (median {fmtStat(data.quantiles.p50)}).
        </p>
        {parts.length > 0 && (
          <p className="small">
            Mean built from:{" "}
            {parts.map(([k, v], i) => (
              <span key={k}>
                {i > 0 && " + "}
                {k} {fmtStat(v)}
              </span>
            ))}
            . Tail assumption sensitivity: ±{fmtStat(data.tail_sensitivity)}.
          </p>
        )}
        <p className="small muted">
          {data.series.join(", ")} · {data.family} tail · settlement: {data.settlement}
        </p>
        {data.flags.length > 0 && (
          <ul className="flags">
            {data.flags.map((f) => (
              <li key={f}>⚑ {FLAG_TEXT[f] ?? f}</li>
            ))}
          </ul>
        )}
      </div>
      <div className="table-wrap">
        <LadderTable data={data} />
      </div>
    </section>
  );
}

function Brackets({ c }: { c: Contribution }) {
  if (!c.brackets?.length) return null;
  return (
    <div className="table-wrap">
    <table className="brackets">
      <caption>{c.label}: bracket probabilities</caption>
      <thead>
        <tr>
          <th scope="col">Range</th>
          <th scope="col" className="num">Fantasy pts</th>
          <th scope="col" className="num">Probability</th>
        </tr>
      </thead>
      <tbody>
        {c.brackets.map((b) => (
          <tr key={b.range}>
            <td>{b.range}</td>
            <td className="num">{b.points}</td>
            <td className="num">{fmtPct(b.probability, 1)}</td>
          </tr>
        ))}
      </tbody>
    </table>
    </div>
  );
}

function Distribution({ dist, label, actual }: { dist: PointsDistribution; label: string; actual?: SubjectDetail["actual"] }) {
  const q = dist.quantiles;
  const final = actual?.result_status === "final" && actual.actual !== null;
  const live = actual?.result_status === "in_progress" && actual.live !== null && actual.live !== undefined ? actual.live : null;
  return (
    <section className="stat-panel" aria-label="Fantasy points distribution">
      <h3>Fantasy points distribution (naive{final || live !== null ? ", frozen pregame" : ""})</h3>
      <PointsDistributionChart
        dist={dist}
        label={label}
        actual={final ? actual?.actual : null}
        percentile={final ? actual?.percentile : null}
        live={live}
      />
      {live !== null && (
        <p>
          <strong>Scored so far {fmtPts(live)}</strong>{" "}
          <span className="small muted">
            Game in progress: this is a partial score, so it gets no finish percentile until the game is final.
            {actual?.projection_basis === "pace" && actual.projected_final !== null && actual.projected_final !== undefined
              ? ` Projected final ${fmtPts(actual.projected_final)} (pace-based estimate: ${fmtPts(live)} scored + ${fmtPts(actual.remaining ?? 0)} expected in the ${fmtPct(actual.fraction_remaining ?? 0, 0)} of regulation left${actual.clock?.display ? `, ${actual.clock.display}` : ""}).`
              : actual?.projection_basis !== undefined ? " Live projection unavailable (no game clock or live score yet)." : ""}
          </span>
        </p>
      )}
      {final && actual?.percentile !== null && actual?.percentile !== undefined && (
        <p>
          <strong>
            Actual {fmtPts(actual.actual)}: {ordinal(actual.percentile)} percentile
          </strong>{" "}
          <span className="small muted">
            of this pregame forecast (100 × [P(forecast &lt; actual) + ½ P(forecast = actual)], 0.1-point grid)
          </span>
        </p>
      )}
      <p>
        Median <strong>{fmtPts(q.p50)}</strong> · 10th–90th percentile{" "}
        <strong>
          {fmtPts(q.p10)}–{fmtPts(q.p90)}
        </strong>{" "}
        · 25th–75th {fmtPts(q.p25)}–{fmtPts(q.p75)} · sd {fmtPts(dist.sd)}
        {dist.prob_below_zero >= 0.005 && <> · {fmtPct(dist.prob_below_zero, 1)} chance of negative points</>}
      </p>
      <p className="small muted">
        {dist.note} Built from {dist.components.length} components
        {!dist.complete && "; required components are missing, so this covers a partial stat line only"}.
      </p>
    </section>
  );
}

function Direct({ d }: { d: NonNullable<SubjectDetail["subject"]["direct"]> }) {
  return (
    <section className="direct" aria-label="Direct Kalshi fantasy-points markets">
      <h3>Direct fantasy-points markets (comparison only, weight 0)</h3>
      <p className="small muted">
        Contract rules: {d.rules}. {d.participation_note}
      </p>
      <table>
        <thead>
          <tr>
            <th scope="col">Contract</th>
            <th scope="col" className="num">Bid–ask</th>
            <th scope="col">Reading</th>
          </tr>
        </thead>
        <tbody>
          {d.contracts.map((k) => (
            <tr key={k.ticker}>
              <td>
                {k.display}
                <div className="muted small mono">{k.ticker}</div>
              </td>
              <td className="num">
                {fmtCents(k.bid)}–{fmtCents(k.ask)}
              </td>
              <td className="small">
                {k.type === "scalar" && k.market_mean != null ? `Implied mean ${fmtPts(k.market_mean)} pts` : k.note}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {d.market_mean && (
        <p>
          Direct market mean: <strong>{fmtPts(d.market_mean.mean)}</strong>
          {d.market_mean.low != null && d.market_mean.high != null && (
            <span className="muted"> ({fmtPts(d.market_mean.low)}–{fmtPts(d.market_mean.high)})</span>
          )}{" "}
          <span className="small muted">{d.market_mean.note}</span>
        </p>
      )}
      <p>
        Our components rescored under the contract's rules:{" "}
        <strong>{fmtPts(d.ours_under_contract_rules.points)}</strong>{" "}
        <span className="muted">
          ({fmtPts(d.ours_under_contract_rules.low)}–{fmtPts(d.ours_under_contract_rules.high)})
          {!d.ours_under_contract_rules.complete && " · incomplete"}
        </span>
      </p>
    </section>
  );
}

export function DetailPanel(props: {
  gameId: string;
  subjectId: string;
  platform: Platform;
  reception: Reception;
  league?: { key: string; week: number }; // opened from My League: use the league's scoring
  onClose: () => void;
}) {
  const { gameId, subjectId, platform, reception, league } = props;
  const key = league ? `${gameId}|${subjectId}|league|${league.key}|${league.week}` : `${gameId}|${subjectId}|${platform}|${reception}`;
  const { data, error, loading } = useFetch(key, () =>
    league
      ? api.leagueSubject(league.key, league.week, gameId, subjectId)
      : api.subject({ game_id: gameId, subject_id: subjectId, platform, reception }),
  );
  const [stat, setStat] = useState<string | null>(null);
  useEffect(() => setStat(null), [subjectId, gameId]);

  const d = data && data.subject.subject_id === subjectId ? data : undefined;
  const withLadder = d?.scoring ? d.scoring.contributions.filter((c) => c.ladder && d.ladders[c.ladder]) : [];
  const chosen = withLadder.find((c) => c.key === stat) ?? withLadder[0];

  return (
    <aside className="detail" aria-label="Projection detail" aria-busy={loading}>
      <div className="detail-head">
        <div>
          <h2>{d ? d.subject.name : "Loading…"}</h2>
          {d && (
            <p className="muted">
              {d.subject.position} · {d.subject.team} {d.game.home_team === d.subject.team ? "vs" : "@"}{" "}
              {d.subject.opponent} · {d.game.et_day} {d.game.et_time}
            </p>
          )}
        </div>
        <button type="button" className="close" onClick={props.onClose} aria-label="Close detail">
          ×
        </button>
      </div>
      {error && <p className="error">Could not load detail: {error}</p>}
      {d && !d.scoring && (
        <>
          <div className="headline">
            <div>
              <div className="big">{fmtPts(d.actual.actual, 2)}</div>
              <div className="muted small">actual {d.preset.label} points</div>
            </div>
          </div>
          <p>
            <ResultCell r={{ result_status: d.actual.result_status, projected: null, actual: d.actual.actual, percentile: null }} compact />
          </p>
          <p className="muted">
            Pregame forecast unavailable: no pregame Kalshi snapshot was saved for this player-game, so there is no
            distribution or finish percentile. We never build one from post-kickoff data.
          </p>
          {d.actual.stats && <StatLine stats={d.actual.stats} />}
          <p className="small muted">Source: {d.actual.source} · updated {fmtTime(d.actual.updated_at)}</p>
        </>
      )}
      {d && d.scoring && (
        <>
          <div className="headline">
            <div>
              <div className="big">{fmtPts(d.scoring.points, 2)}</div>
              <div className="muted small">
                {d.actual.result_status === "upcoming" ? "expected" : "pregame expected"} {d.preset.label} points
                {!d.scoring.complete && " (incomplete subtotal, not ranked)"}
              </div>
            </div>
            <div>
              <div className="mid">
                {fmtPts(d.scoring.low, 2)}–{fmtPts(d.scoring.high, 2)}
              </div>
              <div className="muted small">Range from quotes (mean)</div>
            </div>
            {d.actual.result_status !== "upcoming" && (
              <div>
                <div className="mid">
                  {d.actual.result_status === "in_progress" && d.actual.live !== undefined
                    ? (d.actual.live === null ? "–" : fmtPts(d.actual.live, 2))
                    : d.actual.actual === null ? "–" : fmtPts(d.actual.actual, 2)}
                </div>
                <div className="muted small">
                  {d.actual.result_status === "final"
                    ? `actual${d.actual.percentile !== null ? ` · ${ordinal(d.actual.percentile)} percentile` : ""}`
                    : d.actual.result_status === "in_progress"
                      ? d.actual.live !== undefined
                        ? `scored so far${d.actual.clock?.display ? ` · ${d.actual.clock.display}` : ""}`
                        : "in progress: forecast is pregame"
                      : "final · awaiting score"}
                </div>
              </div>
            )}
            {d.actual.result_status === "in_progress" && d.actual.projection_basis !== undefined && (
              <div>
                <div className="mid">{d.actual.projection_basis === "pace" ? fmtPts(d.actual.projected_final, 2) : "–"}</div>
                <div className="muted small">
                  {d.actual.projection_basis === "pace" ? "projected final · pace-based estimate" : "live projection unavailable"}
                </div>
              </div>
            )}
            <div className="small">
              <div>{FREEZE_LABEL[d.snapshot.freeze_status]}</div>
              <div className="muted">Quotes {fmtTime(d.snapshot.quote_time)}</div>
              <div className="muted">
                {d.snapshot.source}
                {d.snapshot.frozen_at && ` · frozen ${fmtTime(d.snapshot.frozen_at)}`}
              </div>
            </div>
          </div>
          <p className="small muted">
            The range shows how the mean moves across bid/ask quotes with tail assumptions and interpolation held fixed.
            It is not the range of possible game outcomes.
          </p>

          {d.subject.kicker && (
            <p className="small">
              Kicker assignment: <strong>{d.subject.kicker.confidence}</strong>
              {d.subject.kicker.evidence?.length ? ` (${d.subject.kicker.evidence.join("; ")})` : ""}
              {d.subject.kicker.reasons.length ? ` · ${d.subject.kicker.reasons.join("; ")}` : ""}
            </p>
          )}

          <h3>Contributions</h3>
          <div className="table-wrap">
            <table className="contrib">
              <thead>
                <tr>
                  <th scope="col">Stat</th>
                  <th scope="col" className="num">Expected</th>
                  <th scope="col" className="num">× pts</th>
                  <th scope="col" className="num">Fantasy pts</th>
                  <th scope="col">Source</th>
                </tr>
              </thead>
              <tbody>
                {d.scoring.contributions.map((c) => (
                  <tr key={c.key} className={c.status === "unavailable" ? "missing" : ""}>
                    <td>
                      {c.ladder && d.ladders[c.ladder] ? (
                        <button
                          type="button"
                          className={`link ${chosen?.key === c.key ? "on" : ""}`}
                          onClick={() => setStat(c.key)}
                          aria-pressed={chosen?.key === c.key}
                        >
                          {c.label}
                        </button>
                      ) : (
                        c.label
                      )}
                    </td>
                    <td className="num">{c.status === "unavailable" ? "missing" : fmtStat(c.stat_mean)}</td>
                    <td className="num muted">{c.weight === null ? (c.brackets ? "brackets" : "–") : fmtStat(c.weight)}</td>
                    <td className="num strong">{fmtPts(c.points, 2)}</td>
                    <td className="small">
                      <span className={`pill ${c.status}`}>{STATUS_TEXT[c.status] ?? c.status}</span> {c.source}
                      {c.note && <span className="muted"> · {c.note}</span>}
                      {c.flags.length > 0 && <span className="muted"> · {c.flags.map((f) => FLAG_TEXT[f] ?? f).join("; ")}</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
              <tfoot>
                <tr>
                  <th scope="row" colSpan={3}>
                    Total
                  </th>
                  <td className="num strong">{fmtPts(d.scoring.points, 2)}</td>
                  <td className="small muted">
                    {d.scoring.missing.length > 0 && `Not covered: ${d.scoring.missing.join(", ")}`}
                  </td>
                </tr>
              </tfoot>
            </table>
          </div>

          {d.scoring.contributions.map((c) => (
            <Brackets key={`b${c.key}`} c={c} />
          ))}

          {d.distribution && <Distribution dist={d.distribution} label={d.subject.name} actual={d.actual} />}
          {d.actual.stats && d.actual.result_status === "final" && <StatLine stats={d.actual.stats} />}

          {chosen && chosen.ladder && (
            <>
              <h3>Market ladder</h3>
              <div className="stat-tabs" role="tablist" aria-label="Stat">
                {withLadder.map((c) => (
                  <button
                    key={c.key}
                    type="button"
                    role="tab"
                    aria-selected={chosen.key === c.key}
                    className={chosen.key === c.key ? "on" : ""}
                    onClick={() => setStat(c.key)}
                  >
                    {c.label}
                  </button>
                ))}
              </div>
              <StatPanel c={chosen} data={d.ladders[chosen.ladder]} />
            </>
          )}

          {d.subject.direct && <Direct d={d.subject.direct} />}

          <details className="preset">
            <summary>
              Scoring preset {d.preset.label} · {d.preset.version} · verified {d.preset.verified_on}
            </summary>
            <ul>
              {d.preset.sources.map((s) => (
                <li key={s.url}>
                  <a href={s.url} target="_blank" rel="noreferrer">
                    {s.title}
                  </a>
                </li>
              ))}
            </ul>
            {d.preset.assumptions.length > 0 && (
              <ul className="small muted">
                {d.preset.assumptions.map((a) => (
                  <li key={a}>{a}</li>
                ))}
              </ul>
            )}
            <p className="small muted">
              {d.snapshot.model_version} · {d.snapshot.estimation_version} · {d.snapshot.historical_version}
            </p>
          </details>
        </>
      )}
    </aside>
  );
}
