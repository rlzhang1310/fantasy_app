import { api } from "./api";
import { DetailPanel } from "./components/DetailPanel";
import { PositionFilter, ScoringControls, WeekPicker } from "./components/Controls";
import { fmtTime } from "./logic";
import type { View } from "./state";
import { useAppState, useFetch } from "./state";
import { GamesView } from "./views/GamesView";
import { MyLeagueView } from "./views/MyLeagueView";
import { RankingsView } from "./views/RankingsView";
import { TeamsView } from "./views/TeamsView";

const TABS: { key: View; label: string }[] = [
  { key: "games", label: "Games" },
  { key: "teams", label: "Teams" },
  { key: "rankings", label: "Rankings" },
  { key: "league", label: "My League" },
];

export default function App() {
  const [state, update] = useAppState();
  const meta = useFetch("meta", api.meta);
  const sched = useFetch(`schedule|${state.season ?? ""}|${state.week ?? ""}`, () => api.schedule(state.season, state.week));
  const schedule = sched.data;
  // Resolve the current week once the server tells us, so every view shares it.
  const effective = { ...state, season: state.season ?? schedule?.season, week: state.week ?? schedule?.week };
  const m = meta.data;
  const failing = m?.sources.filter((s) => !s.ok) ?? [];
  const [subjGame, subjId] = state.subject?.split("|") ?? [];
  // A player opened from My League is scored with that league's rules (same actual and percentile as the lineup).
  const sl = state.view === "league" ? state.subjectLeague?.split("|") : undefined;
  const leagueCtx = sl && sl.length >= 2 ? { key: sl.slice(0, -1).join("|"), week: Number(sl[sl.length - 1]) } : undefined;

  return (
    <div className="app">
      <header className="top">
        <div className="brand">
          <h1>Kalshi Fantasy Projections</h1>
          <span className="muted small">Pregame expected fantasy points from public NFL prop markets</span>
        </div>
        <nav className="tabs" aria-label="Views">
          {TABS.map((t) => (
            <button
              key={t.key}
              type="button"
              className={state.view === t.key ? "on" : ""}
              aria-current={state.view === t.key ? "page" : undefined}
              onClick={() => update({ view: t.key, subject: undefined, subjectLeague: undefined })}
            >
              {t.label}
            </button>
          ))}
        </nav>
      </header>

      {m?.mode === "fixture" && (
        <div className="banner fixture" role="note">
          Recorded fixture replay — not live data. Public Kalshi quotes recorded {fmtTime(m.now)}.
        </div>
      )}
      {failing.length > 0 && (
        <div className="banner warn" role="alert">
          Source problems: {failing.map((s) => `${s.source} (${s.message})`).join("; ")}. Showing the last published
          snapshot.
        </div>
      )}
      {(meta.error || sched.error) && (
        <div className="banner warn" role="alert">
          Cannot reach the API: {meta.error ?? sched.error}
        </div>
      )}

      {state.view !== "league" && (
      <div className="controls">
        <WeekPicker
          seasons={m?.seasons ?? (effective.season ? [effective.season] : [])}
          season={effective.season}
          weeks={schedule?.weeks ?? []}
          week={effective.week}
          onChange={(p) => update({ ...p, game: undefined, subject: undefined, subjectLeague: undefined })}
        />
        <ScoringControls platform={state.platform} reception={state.reception} onChange={update} />
        <PositionFilter value={state.position} onChange={(position) => update({ position })} />
      </div>
      )}

      <main className={state.subject ? "with-detail" : ""}>
        <div className="view">
          {state.view === "games" && <GamesView state={effective} update={update} schedule={schedule} />}
          {state.view === "teams" && <TeamsView state={effective} update={update} />}
          {state.view === "rankings" && <RankingsView state={effective} update={update} />}
          {state.view === "league" && (
            <MyLeagueView onPlayer={(g, sid, ctx) => update({ subject: `${g}|${sid}`, subjectLeague: ctx ? `${ctx.league}|${ctx.week}` : undefined })} />
          )}
        </div>
        {subjGame && subjId && (
          <DetailPanel
            gameId={subjGame}
            subjectId={subjId}
            platform={state.platform}
            reception={state.reception}
            league={leagueCtx}
            onClose={() => update({ subject: undefined, subjectLeague: undefined })}
          />
        )}
      </main>

      <footer className="muted small">
        Times in America/New_York (ET). Last publish {fmtTime(m?.last_publish)}
        {m?.last_successful_refresh && ` · last successful refresh ${fmtTime(m.last_successful_refresh.finished_at)}`}.
        {m?.venue_summary && (
          <>
            {" "}Polymarket: {m.venue_summary.tightened} thresholds tightened, {m.venue_summary.filled} filled
            {m.venue_summary.crossed > 0 &&
              `, ${m.venue_summary.crossed} crossed (${m.venue_summary.cleared_on_recheck} cleared on recheck; ` +
                `resolved Kalshi ${m.venue_summary.resolved_kalshi}, Polymarket ${m.venue_summary.resolved_polymarket}, ` +
                `fallback ${m.venue_summary.resolved_fallback})`}
            {m.venue_summary.errors.length > 0 && " · Polymarket unavailable, Kalshi only"}.
          </>
        )}
        {m?.prophetx_summary && (
          <>
            {" "}ProphetX:{" "}
            {!m.prophetx_summary.enabled
              ? `off (${m.prophetx_summary.reason ?? "not configured"})`
              : m.prophetx_summary.errors.length > 0 && m.prophetx_summary.events === 0
                ? m.prophetx_summary.unauthorized ? "key rejected, not used" : "unavailable, not used"
                : `${m.prophetx_summary.tightened} thresholds tightened, ${m.prophetx_summary.added} added` +
                  (m.prophetx_summary.conflicts > 0
                    ? `, ${m.prophetx_summary.conflicts} conflicts (won ${m.prophetx_summary.won}, ` +
                      `lost ${m.prophetx_summary.lost}, unquoted ${m.prophetx_summary.dropped})`
                    : "")}
            .
          </>
        )}{" "}
        Read-only; public Kalshi, Polymarket and ProphetX market data; not betting advice.
      </footer>
    </div>
  );
}
