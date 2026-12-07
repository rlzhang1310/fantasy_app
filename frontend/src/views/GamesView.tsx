import { useState } from "react";
import { api } from "../api";
import type { Game, Schedule } from "../api";
import { ProjectionsTable } from "../components/ProjectionsTable";
import { FREEZE_LABEL, groupSchedule, matchesPosition } from "../logic";
import type { AppState } from "../state";
import { useFetch } from "../state";

interface Props {
  state: AppState;
  update: (p: Partial<AppState>) => void;
  schedule?: Schedule;
}

function ScheduleList({ games, selected, onPick }: { games: Game[]; selected?: string; onPick: (g: Game) => void }) {
  const days = groupSchedule(games);
  if (!games.length) return <p className="empty">No games this week.</p>;
  return (
    <nav aria-label="Schedule">
      {days.map((d) => (
        <section key={d.date} className="day">
          <h3>{d.day}</h3>
          {d.slots.map((s) => (
            <div key={s.kickoff_utc} className="slot">
              <div className="slot-time">{s.time}</div>
              <ul>
                {s.games.map((g) => (
                  <li key={g.game_id}>
                    <button
                      type="button"
                      className={`game-row ${g.game_id === selected ? "on" : ""}`}
                      aria-current={g.game_id === selected ? "true" : undefined}
                      onClick={() => onPick(g)}
                    >
                      <span>
                        {g.away_team} @ {g.home_team}
                      </span>
                      <span className={`status-dot ${g.freeze_status}`} title={FREEZE_LABEL[g.freeze_status]} />
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </section>
      ))}
    </nav>
  );
}

export function GamesView({ state, update, schedule }: Props) {
  const [collapsed, setCollapsed] = useState(false);
  const [picker, setPicker] = useState(false);
  const games = schedule?.games ?? [];
  // Default to the earliest game that has not kicked off; fall back to the first game of the week.
  const upcoming = [...games]
    .sort((a, b) => a.kickoff_utc.localeCompare(b.kickoff_utc))
    .find((g) => g.freeze_status === "pregame" || g.freeze_status === "awaiting_data");
  const game = games.find((g) => g.game_id === state.game) ?? upcoming ?? games[0];
  const key = game ? `${game.game_id}|${state.platform}|${state.reception}` : null;
  const { data, error, loading } = useFetch(key, () =>
    api.projections({
      season: game!.season,
      week: game!.week,
      platform: state.platform,
      reception: state.reception,
      position: "All",
      game_id: game!.game_id,
    }),
  );
  const rows = (data?.rows ?? []).filter(
    (r) =>
      r.game_id === game?.game_id &&
      matchesPosition(r.position, state.position) &&
      (state.side === "both" || r.home_away === state.side),
  );
  const pick = (g: Game) => {
    update({ game: g.game_id, subject: undefined });
    setPicker(false);
  };
  const selectedSubject = state.subject;

  return (
    <div className={`games-layout ${collapsed ? "collapsed" : ""}`}>
      <aside className="schedule-panel" aria-label="Week schedule">
        <button
          type="button"
          className="collapse"
          onClick={() => setCollapsed(!collapsed)}
          aria-expanded={!collapsed}
          aria-label={collapsed ? "Show schedule" : "Hide schedule"}
        >
          {collapsed ? "»" : "«"}
        </button>
        {!collapsed && <ScheduleList games={games} selected={game?.game_id} onPick={pick} />}
      </aside>
      <section className="games-main">
        {game ? (
          <>
            <div className="matchup-head">
              <div>
                <h2>
                  {game.away_name ?? game.away_team} @ {game.home_name ?? game.home_team}
                </h2>
                <p className="muted">
                  {game.et_day} · {game.et_time} · {FREEZE_LABEL[game.freeze_status]}
                </p>
              </div>
              <button type="button" className="change-game" onClick={() => setPicker(true)}>
                Change game
              </button>
            </div>
            <div className="segmented" role="radiogroup" aria-label="Team filter">
              {(
                [
                  ["both", "Both teams"],
                  ["away", game.away_team],
                  ["home", game.home_team],
                ] as const
              ).map(([k, label]) => (
                <button
                  key={k}
                  type="button"
                  role="radio"
                  aria-checked={state.side === k}
                  className={state.side === k ? "on" : ""}
                  onClick={() => update({ side: k })}
                >
                  {label}
                </button>
              ))}
            </div>
            {error && <p className="error">Could not load projections: {error}</p>}
            {loading && !data && <p className="muted">Loading…</p>}
            {data && (
              <ProjectionsTable
                rows={rows}
                showGame={false}
                selected={selectedSubject}
                onSelect={(r) => update({ subject: `${r.game_id}|${r.subject_id}` })}
                emptyText={
                  game.freeze_status === "awaiting_data" || game.freeze_status === "no_pregame_snapshot"
                    ? "No market data has been published for this game yet."
                    : "No projections match these filters."
                }
              />
            )}
          </>
        ) : (
          <p className="empty">No games scheduled for this week.</p>
        )}
      </section>
      {picker && (
        <div className="sheet" role="dialog" aria-modal="true" aria-label="Change game">
          <div className="sheet-head">
            <strong>Change game</strong>
            <button type="button" className="close" onClick={() => setPicker(false)} aria-label="Close">
              ×
            </button>
          </div>
          <ScheduleList games={games} selected={game?.game_id} onPick={pick} />
        </div>
      )}
    </div>
  );
}
