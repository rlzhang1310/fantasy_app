import { useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";
import { api } from "../api";
import type {
  BenchPlayer, Coverage, ImportResult, LeagueListItem, LiveStatus, Matchup, MatchupResponse, MatchupStarter, Provider,
  RowStatus, ScoreboardResponse, ScoreboardRow, ScoreboardSide, TeamBlock,
} from "../api";
import { HistogramChart } from "../components/HistogramChart";
import type { Marker } from "../components/HistogramChart";
import { ResultCell, rangeDomain } from "../components/ResultCell";
import type { Domain } from "../components/ResultCell";
import type { ResultLike } from "../logic";
import { fmtClockTime, fmtKickoff, fmtPct, fmtPts, fmtSigned, fmtTime } from "../logic";

// My League: import a league once, then browse its weekly scoreboard: every pairing
// the host has published for a week (my matchup pinned first), one opened at a time.
// The league's own scoring rules are used here only; the general Games / Teams /
// Rankings scoring controls are independent.

const PROVIDERS: { key: Provider; label: string; placeholder: string; help: string }[] = [
  { key: "espn", label: "ESPN", placeholder: "https://fantasy.espn.com/football/league?leagueId=…",
    help: "Paste your league URL (or the league ID). Public leagues connect directly; private leagues use a snapshot file — no password or cookies needed." },
  { key: "sleeper", label: "Sleeper", placeholder: "Sleeper username, league URL or league ID",
    help: "A username finds this season's leagues and your team automatically. Read-only public API; nothing to sign in to." },
  { key: "yahoo", label: "Yahoo", placeholder: "Optional: Yahoo league URL or key",
    help: "Connect your Yahoo account (read-only). We find your NFL leagues and the team you manage." },
];
const KEY_STORE = "myleague.key";

export function detectProvider(text: string): Provider | null {
  const t = text.trim().toLowerCase();
  if (t.includes("sleeper.com") || t.includes("sleeper.app")) return "sleeper";
  if (t.includes("espn.com") || t.includes("leagueid=")) return "espn";
  if (t.includes("yahoo.com")) return "yahoo";
  return null;
}

function stored(): string | null {
  try {
    return localStorage.getItem(KEY_STORE);
  } catch {
    return null;
  }
}
function remember(key: string | null) {
  try {
    if (key) localStorage.setItem(KEY_STORE, key);
    else localStorage.removeItem(KEY_STORE);
  } catch {
    /* private mode */
  }
}

// ---- import ---------------------------------------------------------------------------------------

function SnapshotImport({ info, onDone }: { info?: ImportResult["snapshot"]; onDone: (r: ImportResult) => void }) {
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const onFile = async (f: File | undefined) => {
    if (!f) return;
    setBusy(true);
    setErr(null);
    try {
      const body = JSON.parse(await f.text());
      const r = await api.importSnapshot(body);
      if (r.status === "error") setErr(r.message ?? "Import failed");
      else onDone(r);
    } catch (e) {
      setErr(e instanceof SyntaxError ? "That file is not valid JSON." : (e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="snapshot" aria-label="Import a league snapshot">
      <h3>Import a private ESPN league as a snapshot</h3>
      <p className="small">
        Private ESPN leagues can only be read while signed in to ESPN, and we never ask for your password or cookies.
        Instead, save the league data from your own browser and upload the file. The result is labeled{" "}
        <strong>Imported snapshot</strong>: it does not refresh by itself, so re-import to update it.
      </p>
      <ol className="small">
        <li>Sign in at fantasy.espn.com in this browser.</li>
        <li>
          Open{" "}
          {info?.api_url ? (
            <a href={info.api_url} target="_blank" rel="noreferrer">
              your league's data page
            </a>
          ) : (
            "your league's data URL (shown after you paste the league URL)"
          )}{" "}
          in a new tab. Add <code>&amp;scoringPeriodId=WEEK</code> for another week.
        </li>
        <li>Save the page (Ctrl+S / ⌘S) as a .json file.</li>
        <li>Upload it below. Import each week you want; weeks merge into the same league.</li>
      </ol>
      <p className="small">
        Or fill in the documented format (any provider):{" "}
        <a href="/api/leagues/snapshot-example" download>
          download the example snapshot
        </a>
        .
      </p>
      <label className="file">
        <span>Snapshot file</span>
        <input type="file" accept="application/json,.json" disabled={busy} onChange={(e) => onFile(e.target.files?.[0])} />
      </label>
      {err && <p className="error">{err}</p>}
    </section>
  );
}

function ImportPanel({ onImported, yahoo }: {
  onImported: (key: string, week?: number) => void;
  yahoo?: { configured: boolean; connected: boolean; oob: boolean };
}) {
  const [provider, setProvider] = useState<Provider>("sleeper");
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState<ImportResult | null>(null);
  const [code, setCode] = useState("");
  const [userId, setUserId] = useState<string | undefined>();
  const detected = detectProvider(input);
  const p = PROVIDERS.find((x) => x.key === (detected ?? provider))!;

  const handle = (r: ImportResult) => {
    setRes(r);
    if (r.user_id) setUserId(r.user_id);
    if (r.status === "imported" && r.league_key) onImported(r.league_key, r.week);
  };
  const run = async (override?: { input: string; provider?: Provider }) => {
    setBusy(true);
    try {
      handle(await api.importLeague({ provider: override?.provider ?? detected ?? provider, input: override?.input ?? input, user_id: userId }));
    } catch (e) {
      setRes({ status: "error", message: (e as Error).message });
    } finally {
      setBusy(false);
    }
  };
  // Back from Yahoo consent: continue the import straight away.
  useEffect(() => {
    if (new URLSearchParams(window.location.search).get("yahoo") === "connected") {
      setProvider("yahoo");
      void run({ input: "", provider: "yahoo" });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <section className="import" aria-label="Import league">
      <h2>Import league</h2>
      <div className="segmented" role="radiogroup" aria-label="Provider">
        {PROVIDERS.map((x) => (
          <button key={x.key} type="button" role="radio" aria-checked={p.key === x.key}
            className={p.key === x.key ? "on" : ""} onClick={() => { setProvider(x.key); setRes(null); }}>
            {x.label}
          </button>
        ))}
      </div>
      <form className="import-form" onSubmit={(e) => { e.preventDefault(); void run(); }}>
        <label>
          <span className="sr-only">League URL, ID or username</span>
          <input type="text" value={input} onChange={(e) => setInput(e.target.value)} placeholder={p.placeholder}
            autoComplete="off" spellCheck={false} />
        </label>
        <button type="submit" className="primary" disabled={busy || (p.key !== "yahoo" && !input.trim())}>
          {busy ? "Importing…" : p.key === "yahoo" && !yahoo?.connected ? "Connect Yahoo" : "Import"}
        </button>
      </form>
      {detected && detected !== provider && <p className="small muted">Detected a {p.label} URL.</p>}
      <p className="small muted">{p.help}</p>

      {res?.status === "error" && <p className="error" role="alert">{res.message}</p>}
      {res?.status === "choose_league" && (
        <div className="choices" aria-label="Choose a league">
          <h3>Which league?</h3>
          {res.leagues?.map((l) => (
            <button key={l.league_id} type="button" onClick={() => void run({ input: l.league_id, provider: res.provider })}>
              <strong>{l.name}</strong> <span className="muted small">{l.season} · {l.teams ?? "?"} teams</span>
            </button>
          ))}
        </div>
      )}
      {res?.status === "choose_team" && res.league_key && (
        <div className="choices" aria-label="Choose your team">
          <h3>Which team is yours?</h3>
          {res.teams?.map((t) => (
            <button key={t.team_id} type="button" onClick={async () => {
              await api.chooseTeam(res.league_key!, t.team_id);
              onImported(res.league_key!, res.week);
            }}>
              <strong>{t.name}</strong> {t.owner_name && <span className="muted small">{t.owner_name}</span>}
            </button>
          ))}
        </div>
      )}
      {res?.status === "auth_required" && (
        <div className="choices">
          <p>Connect your Yahoo account to read your leagues (read-only).</p>
          <a className="button primary" href={res.login_url ?? "/api/yahoo/login"} target={yahoo?.oob ? "_blank" : undefined}
            rel="noreferrer">Connect Yahoo</a>
          {yahoo?.oob && (
            <form className="import-form" onSubmit={async (e) => {
              e.preventDefault();
              try {
                await api.yahooCode(code);
                void run({ input: "", provider: "yahoo" });
              } catch (err) {
                setRes({ status: "error", message: (err as Error).message });
              }
            }}>
              <label>
                <span className="small">Paste the code Yahoo shows you</span>
                <input type="text" value={code} onChange={(e) => setCode(e.target.value)} />
              </label>
              <button type="submit" disabled={!code.trim()}>Continue</button>
            </form>
          )}
        </div>
      )}
      {(res?.status === "private" || (p.key === "espn" && res === null)) && (
        <>
          {res?.status === "private" && <p className="warn-text" role="alert">{res.message}</p>}
          {res?.status === "private" ? (
            <SnapshotImport info={res.snapshot} onDone={(r) => handle(r)} />
          ) : (
            <details className="small">
              <summary>Private ESPN league? Import a snapshot instead</summary>
              <SnapshotImport onDone={(r) => handle(r)} />
            </details>
          )}
        </>
      )}
    </section>
  );
}

// ---- one matchup ----------------------------------------------------------------------------------

export type Phase = "pregame" | "live" | "final";

/** Which numbers lead the matchup header: projections before kickoff, points so far once anyone has played,
 * final scores once every starter is final. */
export function matchupPhase(m: Matchup): Phase {
  if (m.complete) return "final";
  if (m.mine.started || m.opponent?.started) return "live";
  return "pregame";
}

function starterResult(s: MatchupStarter): ResultLike {
  return { result_status: s.state, projected: s.forecast ? s.forecast.mean : null, actual: s.actual,
    live: s.live_points, percentile: s.percentile, basis: s.projection_basis ?? "unavailable",
    projectedFinal: s.projected_final ?? null };
}

function coverageText(c: Coverage): string {
  return `${c.projected} of ${c.starters} starters projected`;
}

/** Starters still playing and yet to play in the selected week (from each starter's game state). */
export function starterCounts(t: TeamBlock): { playing: number; toPlay: number; done: number } {
  const c = { playing: 0, toPlay: 0, done: 0 };
  for (const s of t.starters) {
    if (s.state === "in_progress") c.playing += 1;
    else if (s.state === "upcoming") c.toPlay += 1;
    else if (s.state === "final" || s.state === "final_pending") c.done += 1;
  }
  return c;
}

function countsText(t: TeamBlock): string {
  const c = starterCounts(t);
  if (!c.playing && !c.toPlay) return c.done ? "All starters finished" : "";
  return `${c.playing} playing · ${c.toPlay} yet to play`;
}

/** Sum of the selected week's frozen pregame forecasts (null if any occupied starter had none). */
export function pregameTotal(t: TeamBlock): number | null {
  if (t.lineup_pending) return null;
  let sum = 0;
  for (const s of t.starters) {
    if (s.state === "empty" || s.state === "bye") continue;
    if (!s.forecast) return null;
    sum += s.forecast.mean;
  }
  return sum;
}

/** "Team C by 3.2" (or "Even") for a signed A-minus-B margin. */
export function marginText(margin: number, a: string, b: string, digits = 1): string {
  const r = Number(margin.toFixed(digits));
  if (r === 0) return "Even";
  return `${r > 0 ? a : b} by ${fmtPts(Math.abs(margin), digits)}`;
}

/** Pregame verdict: "Boston favored by 6.2 points". */
export function favoredText(margin: number, a: string, b: string): string {
  const r = Number(margin.toFixed(1));
  if (r === 0) return "Projected dead even";
  return `${r > 0 ? a : b} favored by ${fmtPts(Math.abs(margin), 1)} points`;
}

function teamMarkers(t: { mean: number; median: number }): Marker[] {
  return [{ x: t.median, label: "Median", kind: "median" }, { x: t.mean, label: "Mean", kind: "mean" }];
}

function YouTag() {
  return <span className="you-tag">You</span>;
}

function StatePill({ phase, live }: { phase: Phase | RowStatus; live?: boolean }) {
  const text: Record<string, string> = {
    pregame: "Pregame", upcoming: "Projected", live: "Live", final: "Final", lineup_pending: "Lineup pending",
    projections_pending: "Projections pending", bye: "Bye", tbd: "Opponent TBD",
  };
  const cls = phase === "live" ? (live === false ? "state in-progress" : "state live") : `state ${phase}`;
  return (
    <span className={cls}>
      {phase === "live" && live !== false && <span className="live-dot" aria-hidden="true" />}
      {phase === "live" && live === false ? "In progress" : text[phase] ?? phase}
    </span>
  );
}

/** One labelled horizontal bar: A's win probability, any tie, B's win probability. */
export function WinBar({ a, b, win, tie, loss, tiebreak, live = false }: {
  a: string; b: string; win: number; tie: number; loss: number; tiebreak: string | null; live?: boolean;
}) {
  const showTie = tie >= 0.0005;
  return (
    <div className="winbar">
      <div className="wb-title">Win probability{live && <span className="est-tag">live · pace-based estimate</span>}</div>
      <div className="wb-labels">
        <span className="wb-a"><span className="wb-team">{a}</span> <strong>{fmtPct(win, 0)}</strong></span>
        <span className="wb-b"><strong>{fmtPct(loss, 0)}</strong> <span className="wb-team">{b}</span></span>
      </div>
      <div className="wb-track" role="img"
        aria-label={`Win probability: ${a} ${fmtPct(win, 0)}${showTie ? `, tie ${fmtPct(tie, 1)}` : ""}, ${b} ${fmtPct(loss, 0)}`}>
        <span className="wb-seg wb-seg-a" style={{ flexGrow: win }} />
        {showTie && <span className="wb-seg wb-seg-tie" style={{ flexGrow: tie }} />}
        <span className="wb-seg wb-seg-b" style={{ flexGrow: loss }} />
      </div>
      {showTie && (
        <div className="wb-tie small">Tie {fmtPct(tie, 1)}{tiebreak ? ` (before the ${tiebreak} tiebreak)` : ""}</div>
      )}
    </div>
  );
}

function GapList({ gaps }: { gaps: string[] }) {
  if (!gaps.length) return null;
  if (gaps.length <= 3) return <ul className="gaps small">{gaps.map((g) => <li key={g}>{g}</li>)}</ul>;
  return (
    <details className="gaps small">
      <summary>{gaps.length} coverage gaps</summary>
      <ul>{gaps.map((g) => <li key={g}>{g}</li>)}</ul>
    </details>
  );
}

function TeamColumn({ t, name, side, phase, dist, prec, you, winner, loser }: {
  t: TeamBlock | null;
  name: string;
  side: "a" | "b";
  phase: Phase;
  dist?: { mean: number; p10: number; p90: number };
  prec: number;
  you: boolean;
  winner: boolean;
  loser: boolean;
}) {
  const pending = !t ? "No opponent" : t.lineup_pending ? "Lineup pending" : `Projections pending · ${coverageText(t.coverage)}`;
  let big = "–";
  let unit = "";
  let second: ReactNode = null;
  let third: ReactNode = null;
  if (t && phase === "pregame") {
    big = dist ? fmtPts(dist.mean) : "–";
    unit = dist ? "projected points" : pending;
    second = dist ? <>10th–90th percentile {fmtPts(dist.p10)}–{fmtPts(dist.p90)}</> : null;
  } else if (t && phase === "live") {
    big = fmtPts(t.current_points, prec);
    unit = "scored so far";
    const pre = pregameTotal(t);
    second = dist
      ? <>Projected final <strong className="num">{fmtPts(dist.mean)}</strong>{(t.live_pace?.length ?? 0) > 0 && <span className="est-tag">pace-based estimate</span>}</>
      : <>Projected final – <span className="warn-text">· {pending}</span></>;
    third = <>{countsText(t)}{pre !== null && <span className="tc-pre"> · pregame <span className="num">{fmtPts(pre)}</span></span>}</>;
  } else if (t) {
    big = fmtPts(t.current_points, prec);
    unit = "final points";
    const pre = pregameTotal(t);
    second = pre === null ? "Pregame projection unavailable" : (
      <>Pregame projection <span className="num">{fmtPts(pre)}</span> <span className="muted">({fmtSigned(t.current_points - pre)})</span></>
    );
  }
  return (
    <div className={`tcol side-${side}${winner ? " winner" : ""}${loser ? " loser" : ""}`}>
      <div className="tc-name">
        <span className="tc-team">{name}</span>
        {you && <YouTag />}
        {winner && <span className="win-tag">Winner</span>}
      </div>
      <div className={`tc-big${phase === "pregame" ? " projected" : ""}`}>{big}</div>
      <div className="tc-unit">{unit}</div>
      <div className="tc-second">{second}</div>
      <div className="tc-third">{third}</div>
    </div>
  );
}

function Summary({ m, a, b, youA, youB, isMine }: {
  m: Matchup;
  a: string;
  b: string;
  youA: boolean;
  youB: boolean;
  isMine: boolean;
}) {
  const [showDists, setShowDists] = useState(false);
  const sim = m.simulation;
  const phase = matchupPhase(m);
  // A total or margin is shown only when every starter has a forecast or a final score; a sum over
  // the projected starters alone would be biased low.
  const ready = (t: TeamBlock | null) => !!t && !t.lineup_pending && t.expected_points !== null;
  const ta = ready(m.mine) ? sim.team : undefined;
  const tb = ready(m.opponent) ? sim.opponent : undefined;
  const mg = ta && tb ? sim.margin : undefined;
  const multi = m.legs.length > 1;
  const prec = m.precision ?? 2;
  const anyPlaying = [...m.mine.starters, ...(m.opponent?.starters ?? [])].some((s) => s.state === "in_progress");
  const winnerA = !!m.result && m.result.margin > 0;
  const winnerB = !!m.result && m.result.margin < 0;
  const probs = mg && !m.probability_withheld && mg.win !== null && mg.loss !== null
    ? { win: mg.win, tie: mg.tie ?? 0, loss: mg.loss } : null;
  const liveNames = [...m.mine.live_using_pregame, ...(m.opponent?.live_using_pregame ?? [])];

  // Verdicts in plain language.
  let verdict: ReactNode = null;
  if (phase === "pregame" && mg) {
    verdict = <p className="verdict-line">{favoredText(mg.mean, a, b)}</p>;
  } else if (phase === "live" && m.opponent) {
    const lead = Number((m.mine.current_points - m.opponent.current_points).toFixed(prec));
    const leadNow = lead === 0 ? `Tied at ${fmtPts(m.mine.current_points, prec)}` : `${lead > 0 ? a : b} by ${fmtPts(Math.abs(lead), prec)}`;
    const proj = mg ? Number(mg.mean.toFixed(1)) : null;
    const projWinner = proj === null || proj === 0 ? null : proj > 0 ? a : b;
    const projText = proj === null ? "Not available yet" : proj === 0 ? "Too close to call (even)"
      : `${projWinner}, ${fmtPts(proj > 0 ? ta!.mean : tb!.mean)}–${fmtPts(proj > 0 ? tb!.mean : ta!.mean)}`;
    const flip = projWinner !== null && lead !== 0 && (lead > 0 ? a : b) !== projWinner;
    verdict = (
      <>
        <dl className="verdict">
          <div><dt>Leads now</dt><dd>{leadNow}</dd></div>
          <div><dt>Projected to win</dt><dd>{projText}</dd></div>
        </dl>
        {flip && (
          <p className="flip" role="note">
            <span aria-hidden="true">⇄ </span>{projWinner} trails now but is projected to finish ahead.
          </p>
        )}
      </>
    );
  } else if (phase === "final" && m.result && m.opponent) {
    const r = m.result;
    const pa = pregameTotal(m.mine);
    const pb = pregameTotal(m.opponent);
    verdict = (
      <>
        <p className={`verdict-line final${isMine ? ` ${r.outcome.toLowerCase()}` : ""}`} role="status">
          {r.margin === 0 ? `Tie at ${fmtPts(r.mine, prec)}` : `${r.margin > 0 ? a : b} won by ${fmtPts(Math.abs(r.margin), prec)}`}
          {isMine && <span className={`outcome ${r.outcome.toLowerCase()}`}>{r.outcome === "Tie" ? "You tied" : r.outcome === "Win" ? "You won" : "You lost"}</span>}
        </p>
        {r.margin === 0 && m.tiebreak && <p className="small muted">League tiebreak: {m.tiebreak}.</p>}
        {pa !== null && pb !== null && (
          <p className="small muted">
            {multi ? `Week ${m.week} pregame` : "Pregame"} projection {fmtPts(pa)}–{fmtPts(pb)} ·{" "}
            {Number((pa - pb).toFixed(1)) === 0 ? "projected even" : `${pa > pb ? a : b} was favored by ${fmtPts(Math.abs(pa - pb))}`}
          </p>
        )}
      </>
    );
  }

  return (
    <section className={`mhead ${phase}`} aria-label="Matchup summary">
      <div className="duel">
        <TeamColumn t={m.mine} name={a} side="a" phase={phase} dist={ta} prec={prec} you={youA} winner={winnerA} loser={winnerB} />
        <TeamColumn t={m.opponent} name={b} side="b" phase={phase} dist={tb} prec={prec} you={youB} winner={winnerB} loser={winnerA} />
      </div>
      <div className="mhead-verdict">{verdict}</div>

      {phase !== "final" && m.opponent && (
        <div className="mhead-prob">
          {probs ? (
            <WinBar a={a} b={b} win={probs.win} tie={probs.tie} loss={probs.loss} tiebreak={m.tiebreak} live={phase === "live" && !!m.live_estimate} />
          ) : m.probability_withheld && mg ? (
            <div className="prob-off" role="note">
              <strong>Win probability withheld</strong> until every starter has a forecast or a final score. Scores and
              projections above still count every available starter.
              <GapList gaps={m.coverage_gaps} />
            </div>
          ) : (
            <div className="prob-off" role="note">
              <strong>No win probability yet.</strong> It appears once every starter has a forecast or a final score.
              <GapList gaps={m.coverage_gaps} />
            </div>
          )}
        </div>
      )}

      {multi && (
        <table className="legs small" aria-label="Score by week">
          <thead>
            <tr><th scope="col">Week</th><th scope="col" className="num">{a}</th><th scope="col" className="num">{b}</th><th scope="col" /></tr>
          </thead>
          <tbody>
            {m.legs.map((w, i) => {
              const la = m.mine.legs[i];
              const lb = m.opponent?.legs[i];
              return (
                <tr key={w} className={i === m.leg_index ? "on" : ""} aria-current={i === m.leg_index ? "true" : undefined}>
                  <th scope="row">Week {w}{i === m.leg_index ? " (this week)" : ""}</th>
                  <td className="num">{la.lineup ? fmtPts(la.points, prec) : "Lineup pending"}</td>
                  <td className="num">{lb ? (lb.lineup ? fmtPts(lb.points, prec) : "Lineup pending") : "–"}</td>
                  <td className="muted">{la.all_final && (lb?.all_final ?? true) ? "final" : la.started || lb?.started ? "in progress" : "upcoming"}</td>
                </tr>
              );
            })}
            <tr className="strong">
              <th scope="row">Total</th>
              <td className="num">{fmtPts(m.mine.current_points, prec)}</td>
              <td className="num">{m.opponent ? fmtPts(m.opponent.current_points, prec) : "–"}</td>
              <td />
            </tr>
          </tbody>
        </table>
      )}

      <div className="mhead-notes small">
        {m.incomplete && (
          <p className="warn-text">Awaiting official score: {m.awaiting_scores.join(", ")}. Their frozen pregame forecast stands in until it posts.</p>
        )}
        {phase === "live" && m.live_estimate && (
          <p className="muted">
            Projected finals for players in progress are a <strong>pace-based estimate</strong>: points scored so far plus
            their pregame projection × the share of regulation left on the game clock (none in overtime). The win
            probability keeps every point already scored and simulates only the production still to come.
          </p>
        )}
        {phase === "live" && liveNames.length > 0 && (
          <p className="warn-text">
            Live projection unavailable for {liveNames.join(", ")} (no game clock or live score yet): their points so far
            count in the score, and their full-game pregame forecast stands in for the projection.
          </p>
        )}
        {phase === "live" && !anyPlaying && <p className="muted">No starter is on the field right now.</p>}
        {multi && <p className="muted">Scores are cumulative over both weeks of this matchup.</p>}
      </div>

      <div className="mhead-more">
        {((mg && !mg.collapsed) || (ta && !ta.collapsed) || (tb && !tb.collapsed)) && (
          <button type="button" className="link" aria-expanded={showDists} onClick={() => setShowDists(!showDists)}>
            {showDists ? "Hide" : "Show"} distributions
          </button>
        )}
        <details className="small help">
          <summary>How this is calculated</summary>
          <p>
            Each draw samples one full-game score for every starter yet to play from its pregame distribution (the same
            one behind the player histogram, under your league's scoring), adds finished starters' actual scores, and
            compares the two totals at your league's scoring precision. A starter in progress keeps the points already
            scored and adds only the rest of the game: the pregame distribution scaled to the share of regulation left
            (mean × f, spread × √f, an approximation). {sim.draws.toLocaleString()} seeded draws, so the
            numbers don't move on refresh unless an input changes. Projected final = the mean of those draws; the player
            range bars shade each starter's pregame 10th–90th percentile.
            {multi ? " For a multi-week matchup, finished weeks count at their final score and later weeks are drawn too." : ""}
          </p>
          <p>{m.assumption}</p>
          {m.scoring_notes.length > 0 && <ul>{m.scoring_notes.map((n) => <li key={n}>{n}</li>)}</ul>}
        </details>
      </div>
      {showDists && (
        <div className="dists">
          {mg && !mg.collapsed && (
            <HistogramChart
              title={`Final margin: ${a} minus ${b} (right of zero = ${a} wins)`}
              bins={mg.histogram.bins}
              band={[mg.p10, mg.p90]}
              markers={[{ x: 0, label: "0", kind: "zero" }, { x: mg.mean, label: "Expected", kind: "mean" }, { x: mg.median, label: "Median", kind: "median" }]}
              xLabel={`Points (${a} minus ${b})`}
              signed
              ariaLabel={`Margin distribution: expected ${marginText(mg.mean, a, b)}, 10th–90th percentile ${fmtPts(mg.p10)} to ${fmtPts(mg.p90)}${probs ? `, ${a} win probability ${fmtPct(probs.win)}` : ""}`}
            />
          )}
          <div className="team-dists">
            {ta && !ta.collapsed && (
              <HistogramChart title={`${a}: projected final total`} bins={ta.histogram.bins} band={[ta.p10, ta.p90]}
                markers={teamMarkers(ta)} xLabel="Team points" height={200}
                ariaLabel={`${a} total: mean ${fmtPts(ta.mean)}, 10th–90th ${fmtPts(ta.p10)}–${fmtPts(ta.p90)}`} />
            )}
            {tb && !tb.collapsed && (
              <HistogramChart title={`${b}: projected final total`} bins={tb.histogram.bins} band={[tb.p10, tb.p90]}
                markers={teamMarkers(tb)} xLabel="Team points" height={200}
                ariaLabel={`${b} total: mean ${fmtPts(tb.mean)}, 10th–90th ${fmtPts(tb.p10)}–${fmtPts(tb.p90)}`} />
            )}
          </div>
        </div>
      )}
    </section>
  );
}

// ---- lineups ---------------------------------------------------------------------------------------

function statusText(s: MatchupStarter): ReactNode {
  switch (s.state) {
    case "in_progress":
      return (
        <span className="state-text live" title={s.clock ? `Game clock as of ${fmtClockTime(s.clock.fetched_at)}` : "No game clock yet"}>
          <span className="live-dot" aria-hidden="true" />Live{s.clock?.display ? ` · ${s.clock.display}` : ""}
        </span>
      );
    case "final":
      return <span className="state-text final">Final</span>;
    case "final_pending":
      return <span className="state-text warn-text">Final · awaiting score</span>;
    case "upcoming":
      return <span className="state-text">{s.kickoff_utc ? fmtKickoff(s.kickoff_utc) : "Not started"}</span>;
    case "bye":
      return <span className="state-text">Bye week</span>;
    case "empty":
      return <span className="state-text">Empty slot</span>;
    default:
      return <span className="state-text warn-text">Not matched</span>;
  }
}

function PlayerRow({ s, domain, onPlayer, bench = false }: {
  s: MatchupStarter;
  domain: Domain;
  onPlayer: (s: MatchupStarter) => void;
  bench?: boolean;
}) {
  const open = s.game_id && s.subject_id ? () => onPlayer(s) : undefined;
  const pos = s.slot_label;
  const team = s.nfl_team ? `${s.nfl_team}${s.opponent ? ` vs ${s.opponent}` : ""}` : "";
  return (
    <li className={`prow st-${s.state}${open ? " clickable" : ""}${!bench && s.gaps.length ? " gap" : ""}`} onClick={open}>
      <span className="p-pos">
        {pos}
        {s.position && s.position !== pos && s.state !== "empty" && <span className="p-pos2">{s.position}</span>}
      </span>
      <span className="p-name">
        {open ? (
          <button type="button" className="pname" title="Open the player's pregame distribution"
            onClick={(e) => { e.stopPropagation(); open(); }}>
            {s.name}
          </button>
        ) : (
          <span className="pname">{s.name}</span>
        )}
      </span>
      <span className="p-meta">
        {team && <span>{team}</span>}
        {team && <span aria-hidden="true"> · </span>}
        {statusText(s)}
      </span>
      <span className="p-pts">
        <ResultCell r={starterResult(s)} outcome={s.forecast} domain={domain} />
      </span>
      {!bench && s.gaps.length > 0 && (
        <span className="p-gaps">{s.gaps.map((g) => <span key={g} className="warn-text small">⚑ {g}</span>)}</span>
      )}
    </li>
  );
}

function Lineup({ team, title, side, week, prec, you, bench, domain, onPlayer }: {
  team: TeamBlock | null;
  title: string;
  side: "a" | "b";
  week: number;
  prec: number;
  you: boolean;
  bench?: BenchPlayer[];
  domain: Domain;
  onPlayer: (s: MatchupStarter) => void;
}) {
  const head = (score?: ReactNode, sub?: ReactNode) => (
    <header className="lineup-head">
      <h3><span className="lh-name">{title}</span>{you && <YouTag />}</h3>
      {score}
      {sub && <div className="lh-sub small">{sub}</div>}
    </header>
  );
  if (!team || team.lineup_pending) {
    return (
      <section className={`lineup side-${side}`} aria-label={`${title} starting lineup`}>
        {head()}
        <p className="empty">{team ? `Lineup pending: the host hasn't published ${title}'s week ${week} lineup yet.` : "No opponent this week."}</p>
      </section>
    );
  }
  const leg = team.legs.find((l) => l.week === week);
  const partial = team.coverage.projected < team.coverage.starters;
  return (
    <section className={`lineup side-${side}`} aria-label={`${title} starting lineup`}>
      {head(
        <div className="lh-score"><span className="num">{fmtPts(leg?.points ?? 0, prec)}</span> <span className="unit">pts{team.legs.length > 1 ? ` · week ${week}` : ""}</span></div>,
        <>{countsText(team)}{partial && countsText(team) ? " · " : ""}{partial && <span className="warn-text">{coverageText(team.coverage)}</span>}</>,
      )}
      <div className="prow phead" aria-hidden="true">
        <span className="p-pos">Pos</span>
        <span className="p-name">Starter</span>
        <span className="p-pts">Fantasy points · pregame range</span>
      </div>
      <ol className="players" aria-label={`${title} starters`}>
        {team.starters.map((s, i) => <PlayerRow key={`${s.slot}${i}`} s={s} domain={domain} onPlayer={onPlayer} />)}
      </ol>
      <div className="lineup-total">
        <span>Week {week} total</span>
        <span className="num strong">{fmtPts(leg?.points ?? 0, prec)}</span>
      </div>
      {team.adjustment !== null && (
        <div className="lineup-total small">
          <span>Team adjustment (host)</span>
          <span className="num">{fmtSigned(team.adjustment, prec)}</span>
        </div>
      )}
      {bench && bench.length > 0 && (
        <details className="bench">
          <summary>Bench and IR · {bench.length} · not counted</summary>
          <ol className="players" aria-label={`${title} bench`}>
            {bench.map((s, i) => <PlayerRow key={`${s.slot}${i}`} s={s} domain={domain} onPlayer={onPlayer} bench />)}
          </ol>
        </details>
      )}
    </section>
  );
}

function MatchupDetail({ data, userTeam, onPlayer }: {
  data: MatchupResponse;
  userTeam: string | null;
  onPlayer: (gameId: string, subjectId: string) => void;
}) {
  const [tab, setTab] = useState<"a" | "b">("a");
  const p = data.pairing;
  const m = data.matchup;
  const teamName = (id: string | null | undefined) => data.league.teams.find((t) => t.team_id === id)?.name ?? "Team";
  const all = m ? [...m.mine.starters, ...(m.opponent?.starters ?? []), ...(data.bench ?? []), ...(data.opponent_bench ?? [])] : [];
  const domain = useMemo(() => rangeDomain(all.map((s) => ({ range: s.forecast, actual: s.state === "final" ? s.actual : null }))),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [data]);
  if (!p) return <p className="empty">{data.message ?? "No matchup selected."}</p>;
  const context = [`Week ${data.week}`, p.label, p.legs_total > 1 ? `leg ${p.leg} of ${p.legs_total} (weeks ${p.weeks[0]}–${p.weeks[p.weeks.length - 1]})` : null]
    .filter(Boolean).join(" · ");
  if (!m) {
    return (
      <section className="matchup-detail" aria-label="Selected matchup">
        <p className="small muted">{context}</p>
        <p className="big-names">
          {p.teams.map((t, i) => (t ? teamName(t) : p.placeholders[i] ?? "Opponent TBD")).join(" vs ")}
        </p>
        <p className="empty">{data.message ?? "Teams still to be decided."}</p>
      </section>
    );
  }
  const a = m.mine.name ?? teamName(m.mine.team_id);
  const b = m.opponent ? m.opponent.name ?? teamName(m.opponent.team_id) : data.opponent_placeholder ?? (p.kind === "bye" ? "Bye" : "Opponent TBD");
  const youA = !!userTeam && m.mine.team_id === userTeam;
  const youB = !!userTeam && m.opponent?.team_id === userTeam;
  const phase = matchupPhase(m);
  const prec = m.precision ?? 2;
  const anyPlaying = [...m.mine.starters, ...(m.opponent?.starters ?? [])].some((s) => s.state === "in_progress");
  const open = (s: MatchupStarter) => onPlayer(s.game_id!, s.subject_id!);
  return (
    <section className="matchup-detail" aria-label="Selected matchup">
      <div className="detail-top">
        <StatePill phase={phase} live={phase === "live" ? anyPlaying : undefined} />
        <h3 className="detail-title">{a} vs {b}</h3>
        <span className="small muted">{context}</span>
      </div>
      {p.kind === "bye" && <p className="small">Confirmed bye: {a} has no opponent this week.</p>}
      <Summary m={m} a={a} b={b} youA={youA} youB={youB} isMine={!!data.is_mine} />
      {m.opponent && (
        <div className="segmented lineup-tabs" role="tablist" aria-label="Lineup">
          <button type="button" role="tab" aria-selected={tab === "a"} className={tab === "a" ? "on" : ""} onClick={() => setTab("a")}>{a}</button>
          <button type="button" role="tab" aria-selected={tab === "b"} className={tab === "b" ? "on" : ""} onClick={() => setTab("b")}>{b}</button>
        </div>
      )}
      <div className={`lineups show-${tab}`}>
        <Lineup team={m.mine} title={a} side="a" week={data.week} prec={prec} you={youA} bench={data.bench} domain={domain} onPlayer={open} />
        {m.opponent && (
          <Lineup team={m.opponent} title={b} side="b" week={data.week} prec={prec} you={youB} bench={data.opponent_bench} domain={domain} onPlayer={open} />
        )}
      </div>
      <p className="small muted">
        Click a player for the full pregame distribution under this league's scoring. Range bars share one scale: the
        shaded band is the pregame 10th–90th percentile, the tick the median, the dot the final score. Bench players
        are shown but never count.
        {data.lineup_locked ? " This week's lineup is locked: later trades or roster moves can't change it." : ""}
      </p>
    </section>
  );
}

// ---- the week's scoreboard -------------------------------------------------------------------------

function sideName(s: ScoreboardSide): string {
  return s.name ?? s.placeholder ?? "Opponent TBD";
}

/** The one-line summary for a scoreboard row (also its accessible description). */
export function rowSummary(r: ScoreboardRow): string {
  const [a, b] = r.sides;
  const pts = (s: ScoreboardSide, d = 1) => fmtPts(s.current_points ?? 0, d);
  const proj = (s: ScoreboardSide) => (s.expected_points === null || s.expected_points === undefined ? "–" : fmtPts(s.expected_points));
  switch (r.status) {
    case "bye":
      return "Bye week";
    case "tbd":
      return "Opponent to be decided";
    case "final":
      return `Final ${pts(a, 2)}–${pts(b, 2)}`;
    case "live":
      return `${pts(a)}–${pts(b)}${a.expected_points != null && b.expected_points != null ? ` · projected ${proj(a)}–${proj(b)}` : ""}`;
    case "lineup_pending":
      return `Lineup pending (${[a, b].filter((s) => s.lineup_pending).map(sideName).join(", ")})`;
    case "projections_pending": {
      const c = [a, b].map((s) => s.coverage).filter((x): x is Coverage => !!x);
      const n = c.reduce((t, x) => t + x.projected, 0);
      const d = c.reduce((t, x) => t + x.starters, 0);
      return `Projections pending${d ? ` (${n} of ${d} starters)` : ""}`;
    }
    default:
      return `Projected ${proj(a)}–${proj(b)}`;
  }
}

/** The number a scoreboard row shows for one side in its state, and whether it's an actual score. */
function rowValue(r: ScoreboardRow, s: ScoreboardSide): { text: string; actual: boolean } {
  if (!s.team_id) return { text: "", actual: false };
  if (r.status === "live" || r.status === "final") return { text: fmtPts(s.current_points ?? 0, 2), actual: true };
  if (r.status === "upcoming") return { text: fmtPts(s.expected_points), actual: false };
  return { text: "–", actual: false };
}

function MatchupRow({ r, on, userTeam, onPick }: { r: ScoreboardRow; on: boolean; userTeam: string | null; onPick: () => void }) {
  const ref = useRef<HTMLButtonElement>(null);
  // Keep the selected matchup in view (the mobile strip scrolls sideways).
  useEffect(() => {
    if (on) ref.current?.scrollIntoView?.({ block: "nearest", inline: "center" });
  }, [on]);
  const [a, b] = r.sides;
  const sides = r.kind === "bye" ? [a] : [a, b];
  const vals = sides.map((s) => rowValue(r, s));
  const lead = r.status === "final" || r.status === "live"
    ? (Number(vals[0]?.text) > Number(vals[1]?.text) ? 0 : Number(vals[1]?.text) > Number(vals[0]?.text) ? 1 : -1) : -1;
  let sub: string | null = null;
  if (r.status === "live" && a.expected_points != null && b.expected_points != null) {
    sub = `Proj. final ${fmtPts(a.expected_points)}–${fmtPts(b.expected_points)}${a.live_estimate || b.live_estimate ? " · pace-based" : ""}`;
  } else if (r.status === "lineup_pending" || r.status === "projections_pending" || r.status === "tbd") {
    sub = rowSummary(r);
  }
  return (
    <li>
      <button ref={ref} type="button" className={`mrow ${r.status}${on ? " on" : ""}`} aria-pressed={on} onClick={onPick}>
        <span className="mrow-head">
          <StatePill phase={r.status} />
          {r.label ? <span>{r.label}</span> : null}
          {r.legs_total > 1 ? <span>leg {r.leg} of {r.legs_total}</span> : null}
        </span>
        {sides.map((s, i) => (
          <span key={i} className={`mrow-team${lead === i ? (r.status === "final" ? " won" : " ahead") : ""}${lead >= 0 && lead !== i && r.status === "final" ? " lost" : ""}`}>
            <span className="mrow-who">
              <span className={`mrow-name${s.team_id ? "" : " muted"}`}>{sideName(s)}</span>
              {!!userTeam && s.team_id === userTeam && <YouTag />}
            </span>
            <span className={`mrow-num${vals[i].actual ? "" : " projected"}`}>{vals[i].text}</span>
          </span>
        ))}
        {sub && <span className="mrow-sub">{sub}</span>}
      </button>
    </li>
  );
}

function pickRow(rows: ScoreboardRow[], follow: string | null, mine: string | null, key: string | null): ScoreboardRow | null {
  return (key ? rows.find((r) => r.key === key) : undefined)
    ?? (follow ? rows.find((r) => r.sides.some((s) => s.team_id === follow)) : undefined)
    ?? (mine ? rows.find((r) => r.key === mine) : undefined)
    ?? rows[0] ?? null;
}

function scheduleNote(sb: ScoreboardResponse): { text: string; kind: "error" | "warn" | "muted" } | null {
  const s = sb.schedule;
  if (sb.matchups.length === 0) {
    if (s.error) return { text: `Sync failed: ${s.error}. No schedule for week ${sb.week} has been loaded yet.`, kind: "error" };
    if (s.status === "not_published") return { text: `Schedule not published: the host hasn't released week ${sb.week}'s pairings yet.`, kind: "muted" };
    return { text: `No pairings for week ${sb.week}.`, kind: "muted" };
  }
  if (s.error) return { text: `Last refresh failed (${s.error}); showing the schedule fetched ${fmtTime(s.fetched_at)}.`, kind: "warn" };
  return null;
}

/** "Scores updated 3:42:10 PM ET · updates every 60 s", plus what failed (the last good numbers stay). */
export function liveStatusText(lv: LiveStatus | undefined, pollError: string | null): { text: string; warn: string | null } | null {
  if (!lv || (!lv.active && !lv.scores_error && !pollError)) return null;
  const parts = [`Scores updated ${fmtClockTime(lv.scores_updated_at)}`];
  if (lv.active) parts.push(`updates every ${lv.poll_seconds} s`);
  const warns: string[] = [];
  if (pollError) warns.push(`Live update failed (${pollError}); showing the last scores`);
  const failedLater = lv.scores_error && lv.scores_error_at && (!lv.scores_updated_at || lv.scores_error_at > lv.scores_updated_at);
  if (failedLater) warns.push(`Score update failed at ${fmtClockTime(lv.scores_error_at)} (${lv.scores_error}); showing scores from ${fmtClockTime(lv.scores_updated_at)}`);
  if (lv.active && lv.clock_error) {
    warns.push(lv.clock_fetched_at
      ? `Game clock unavailable (${lv.clock_error}); live projections use the clock from ${fmtClockTime(lv.clock_fetched_at)}`
      : `Game clock unavailable (${lv.clock_error}); live projections unavailable`);
  }
  return { text: parts.join(" · "), warn: warns.length ? warns.join(". ") + "." : null };
}

function LeagueScoreboard({ leagueKey, leagues, onSwitch, onImportNew, onPlayer }: {
  leagueKey: string;
  leagues: LeagueListItem[];
  onSwitch: (key: string) => void;
  onImportNew: () => void;
  onPlayer: (gameId: string, subjectId: string, ctx?: { league: string; week: number }) => void;
}) {
  const [week, setWeek] = useState<number | undefined>();
  const [sb, setSb] = useState<ScoreboardResponse | null>(null);
  const [sel, setSel] = useState<{ key: string | null; follow: string | null }>({ key: null, follow: null });
  const [detail, setDetail] = useState<MatchupResponse | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [updating, setUpdating] = useState(false);
  const [tick, setTick] = useState(0);
  const [pollError, setPollError] = useState<string | null>(null);

  // Scoreboard: cached rows first, then a refetch if the host's schedule may have moved on.
  useEffect(() => {
    let live = true;
    setErr(null);
    api.scoreboard(leagueKey, week).then(
      (d) => {
        if (!live) return;
        setSb(d);
        if (d.schedule.freshness === "stale") {
          setUpdating(true);
          api.refreshWeek(leagueKey, d.week).then(
            (r) => live && setSb(r),
            () => undefined,
          ).finally(() => live && setUpdating(false));
        }
      },
      (e: Error) => live && setErr(e.message),
    );
    return () => {
      live = false;
    };
  }, [leagueKey, week, tick]);

  // While a game of the week may be on, poll: the host's scores and the game clock refresh server-side (shared and
  // rate-limited), and the scoreboard and open matchup re-render. A failed poll keeps the last numbers.
  const liveActive = !!sb?.live?.active;
  const pollSeconds = sb?.live?.poll_seconds ?? 60;
  const sbWeek = sb?.week;
  const connection = sb?.league.connection;
  useEffect(() => {
    if (!liveActive || sbWeek === undefined) return;
    let live = true;
    const poll = () => {
      if (typeof document !== "undefined" && document.hidden) return;
      const req = connection === "live" ? api.refreshWeek(leagueKey, sbWeek) : api.scoreboard(leagueKey, sbWeek);
      req.then(
        (r) => {
          if (!live) return;
          setSb(r);
          setPollError(null);
        },
        (e: Error) => live && setPollError(e.message),
      );
    };
    const id = window.setInterval(poll, Math.max(10, pollSeconds) * 1000);
    const onVisible = () => {
      if (!document.hidden) poll();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      live = false;
      window.clearInterval(id);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [leagueKey, sbWeek, liveActive, pollSeconds, connection]);

  const row = sb ? pickRow(sb.matchups, sel.follow, sb.my_matchup, sel.key) : null;
  const rowKey = row?.key ?? null;
  const follow = row && !row.is_mine ? sel.follow : null;
  useEffect(() => {
    if (!sb || !rowKey) {
      setDetail(null);
      return;
    }
    let live = true;
    api.matchup(leagueKey, sb.week, { matchup: rowKey, team_id: follow ?? undefined }).then(
      (d) => live && setDetail(d),
      (e: Error) => live && setErr(e.message),
    );
    return () => {
      live = false;
    };
  }, [leagueKey, sb, rowKey, follow]);

  const lg = sb?.league;
  const weeks = useMemo(() => {
    const w = new Set([...(lg?.season_weeks ?? []), ...(lg?.weeks ?? [])]);
    if (sb) w.add(sb.week);
    return [...w].sort((x, y) => x - y);
  }, [lg, sb]);

  if (err && !sb) return <p className="error">Could not load the league: {err}</p>;
  if (!sb || !lg) return <p className="muted">Loading scoreboard…</p>;
  const idx = weeks.indexOf(sb.week);
  const goWeek = (w: number) => {
    setSel((s) => ({ key: null, follow: s.follow })); // follow the same team into the new week
    setDetail(null);
    setWeek(w);
  };
  const pick = (r: ScoreboardRow) => {
    setSel({ key: r.key, follow: r.is_mine ? null : r.sides[0].team_id });
  };
  const refresh = async () => {
    setBusy(true);
    try {
      const r = await api.refreshLeague(leagueKey);
      if (r.status === "error") setErr(`Sync failed: ${r.message}`);
      setTick((t) => t + 1);
    } finally {
      setBusy(false);
    }
  };
  const note = scheduleNote(sb);
  const liveLine = liveStatusText(sb.live, pollError);
  const userTeam = lg.user_team_id ?? null;
  const myTeam = lg.teams.find((t) => t.team_id === userTeam)?.name;
  const shown = detail && detail.pairing?.key === rowKey ? detail : null;
  const stale = !shown && detail && detail.week === sb.week ? detail : null;

  return (
    <section className="my-league">
      <div className="league-head">
        <div className="lh-left">
          {leagues.length > 1 ? (
            <label className="league-pick">
              <span className="sr-only">League</span>
              <select value={leagueKey} onChange={(e) => onSwitch(e.target.value)} aria-label="League">
                {leagues.map((l) => <option key={l.league_key} value={l.league_key}>{l.name}</option>)}
              </select>
            </label>
          ) : (
            <h2>{lg.name}</h2>
          )}
          <div className="week-nav" role="group" aria-label="Week">
            <button type="button" onClick={() => goWeek(weeks[idx - 1])} disabled={idx <= 0} aria-label="Previous week">‹</button>
            <label>
              <span className="sr-only">Week</span>
              <select value={sb.week} onChange={(e) => goWeek(Number(e.target.value))} aria-label="Week">
                {weeks.map((w) => <option key={w} value={w}>Week {w}</option>)}
              </select>
            </label>
            <button type="button" onClick={() => goWeek(weeks[idx + 1])} disabled={idx < 0 || idx >= weeks.length - 1} aria-label="Next week">›</button>
          </div>
        </div>
        <div className="league-actions">
          {sb.my_matchup && (
            <button type="button" onClick={() => setSel({ key: sb.my_matchup, follow: null })} disabled={row?.is_mine}>
              My matchup
            </button>
          )}
          {lg.connection === "live" ? (
            <button type="button" onClick={refresh} disabled={busy}>{busy ? "Refreshing…" : "Refresh"}</button>
          ) : (
            <button type="button" onClick={onImportNew}>Re-import to update</button>
          )}
          <button type="button" className="link" onClick={onImportNew}>Import another league</button>
        </div>
        <p className="lh-meta small muted">
          {lg.provider.toUpperCase()} · {lg.season}{myTeam ? ` · You: ${myTeam}` : ""} ·{" "}
          {lg.connection === "snapshot" ? (
            <><span className="pill snapshot">Imported snapshot</span> imported {fmtTime(lg.last_sync_at ?? lg.imported_at)}</>
          ) : lg.last_sync_ok ? (
            <>synced {fmtTime(lg.last_sync_at)}</>
          ) : (
            <span className="error">Sync failed{lg.sync_message ? `: ${lg.sync_message}` : ""} · last good sync {fmtTime(lg.last_sync_at)}</span>
          )}
          {updating && " · checking the host for changes…"}
        </p>
        {liveLine && (
          <p className="lh-live small" role="status">
            {sb.live?.active && <span className="live-dot" aria-hidden="true" />}
            <span>{liveLine.text}</span>
            {liveLine.warn && <span className="warn-text"> · {liveLine.warn}</span>}
          </p>
        )}
      </div>
      {err && <p className="error">{err}</p>}
      {note && <p className={note.kind === "error" ? "error" : note.kind === "warn" ? "warn-text" : "empty"} role={note.kind === "error" ? "alert" : undefined}>{note.text}</p>}

      {sb.matchups.length > 0 && (
        <div className="board">
          <nav className="week-list" aria-label={`Week ${sb.week} matchups`}>
            <h2 className="wl-title">Week {sb.week} scoreboard</h2>
            <ul>
              {sb.matchups.map((r) => <MatchupRow key={r.key} r={r} on={r.key === rowKey} userTeam={userTeam} onPick={() => pick(r)} />)}
            </ul>
          </nav>
          <div className="board-detail" aria-busy={!shown}>
            {shown ? (
              <MatchupDetail key={shown.pairing?.key} data={shown} userTeam={userTeam}
                onPlayer={(g, s) => onPlayer(g, s, { league: leagueKey, week: shown.week })} />
            ) : stale ? (
              <div className="stale">
                <MatchupDetail data={stale} userTeam={userTeam} onPlayer={() => undefined} />
              </div>
            ) : (
              <p className="muted">Loading matchup…</p>
            )}
          </div>
        </div>
      )}
    </section>
  );
}

export function MyLeagueView({ onPlayer }: {
  onPlayer: (gameId: string, subjectId: string, ctx?: { league: string; week: number }) => void;
}) {
  const [list, setList] = useState<Awaited<ReturnType<typeof api.leagues>> | null>(null);
  const [key, setKey] = useState<string | null>(stored());
  const [importing, setImporting] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const load = () => api.leagues().then(setList, (e: Error) => setErr(e.message));
  useEffect(() => {
    void load();
  }, []);
  if (err) return <p className="error">Could not load your leagues: {err}</p>;
  if (!list) return <p className="muted">Loading…</p>;
  const leagues = list.leagues;
  const current = key && leagues.some((l) => l.league_key === key) ? key : leagues[0]?.league_key ?? null;
  if (!current || importing) {
    return (
      <>
        <ImportPanel yahoo={list.yahoo} onImported={(k) => { remember(k); setKey(k); setImporting(false); void load(); }} />
        {importing && current && <button type="button" className="link" onClick={() => setImporting(false)}>Back to the scoreboard</button>}
      </>
    );
  }
  return (
    <LeagueScoreboard
      key={current}
      leagueKey={current}
      leagues={leagues}
      onSwitch={(k) => { remember(k); setKey(k); }}
      onImportNew={() => setImporting(true)}
      onPlayer={onPlayer}
    />
  );
}
