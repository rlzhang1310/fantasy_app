import { api } from "../api";
import type { TeamEntry } from "../api";
import { ProjectionsTable } from "../components/ProjectionsTable";
import { FREEZE_LABEL, fmtTime, matchesPosition } from "../logic";
import type { AppState } from "../state";
import { useFetch } from "../state";

interface Props {
  state: AppState;
  update: (p: Partial<AppState>) => void;
}

function TeamPage({ team, state, update }: { team: TeamEntry; state: AppState; update: Props["update"] }) {
  const g = team.game;
  const key = g ? `team|${team.team_id}|${g.game_id}|${state.platform}|${state.reception}` : null;
  const { data, error } = useFetch(key, () =>
    api.projections({
      season: state.season,
      week: state.week,
      platform: state.platform,
      reception: state.reception,
      position: "All",
      team: team.team_id,
    }),
  );
  const rows = (data?.rows ?? []).filter((r) => r.team === team.team_id && matchesPosition(r.position, state.position));
  return (
    <section className="team-page" aria-label={team.name}>
      <div className="matchup-head">
        <div>
          <h2>{team.name}</h2>
          {g ? (
            <p className="muted">
              {g.home_away === "home" ? "vs" : "@"} {g.opponent} · {g.kickoff_utc ? fmtTime(g.kickoff_utc) : ""} ·{" "}
              {FREEZE_LABEL[g.freeze_status]}
            </p>
          ) : (
            <p className="muted">Bye week</p>
          )}
        </div>
        {g && (
          <button type="button" onClick={() => update({ view: "games", game: g.game_id, subject: undefined })}>
            View matchup
          </button>
        )}
      </div>
      {!g && <p className="empty">Bye week: {team.nickname} do not play this week.</p>}
      {g && team.status === "unavailable" && (
        <p className="empty">
          Market data is not available for this game yet. Projections appear once Kalshi lists player props and a refresh
          publishes a snapshot.
        </p>
      )}
      {error && <p className="error">Could not load projections: {error}</p>}
      {g && team.status === "available" && data && (
        <ProjectionsTable
          rows={rows}
          showGame
          selected={state.subject}
          onSelect={(r) => update({ subject: `${r.game_id}|${r.subject_id}` })}
        />
      )}
    </section>
  );
}

export function TeamsView({ state, update }: Props) {
  const { data, error } = useFetch(`teams|${state.season}|${state.week}`, () => api.teams(state.season, state.week));
  const all = data?.conferences.flatMap((c) => c.divisions.flatMap((d) => d.teams)) ?? [];
  const team = all.find((t) => t.team_id === state.team);
  return (
    <div className="teams-layout">
      <nav className="team-index" aria-label="Teams by division">
        {error && <p className="error">Could not load teams: {error}</p>}
        {data?.conferences.map((c) => (
          <section key={c.conference}>
            <h3>{c.conference}</h3>
            {c.divisions.map((d) => (
              <div key={d.division} className="division">
                <h4>{d.division}</h4>
                <ul>
                  {d.teams.map((t) => (
                    <li key={t.team_id}>
                      <button
                        type="button"
                        className={`team-link ${t.team_id === state.team ? "on" : ""}`}
                        aria-current={t.team_id === state.team ? "true" : undefined}
                        onClick={() => update({ team: t.team_id, subject: undefined })}
                      >
                        <span>{t.name}</span>
                        <span className="muted small">
                          {t.status === "bye"
                            ? "Bye week"
                            : t.status === "unavailable"
                              ? "No data yet"
                              : `${t.game?.home_away === "home" ? "vs" : "@"} ${t.game?.opponent}`}
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </section>
        ))}
      </nav>
      <div className="team-main">
        {team ? <TeamPage team={team} state={state} update={update} /> : <p className="empty">Choose a team.</p>}
      </div>
    </div>
  );
}
