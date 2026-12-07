import { useState } from "react";
import { api } from "../api";
import { ProjectionsTable } from "../components/ProjectionsTable";
import { matchesPosition } from "../logic";
import type { AppState } from "../state";
import { useFetch } from "../state";

interface Props {
  state: AppState;
  update: (p: Partial<AppState>) => void;
}

export function RankingsView({ state, update }: Props) {
  const [q, setQ] = useState("");
  const key = `rank|${state.season}|${state.week}|${state.platform}|${state.reception}`;
  const { data, error, loading } = useFetch(key, () =>
    api.projections({
      season: state.season,
      week: state.week,
      platform: state.platform,
      reception: state.reception,
      position: "All",
    }),
  );
  const needle = q.trim().toLowerCase();
  const rows = (data?.rows ?? []).filter(
    (r) =>
      matchesPosition(r.position, state.position) &&
      (!needle || r.name.toLowerCase().includes(needle) || r.team.toLowerCase() === needle),
  );
  return (
    <section className="rankings">
      <div className="search">
        <label>
          <span className="sr-only">Search players</span>
          <input type="search" placeholder="Search player or team" value={q} onChange={(e) => setQ(e.target.value)} />
        </label>
        <span className="muted small">{rows.filter((r) => r.complete).length} ranked</span>
      </div>
      {error && <p className="error">Could not load rankings: {error}</p>}
      {loading && !data && <p className="muted">Loading…</p>}
      {data && (
        <ProjectionsTable
          rows={rows}
          sortable
          selected={state.subject}
          onSelect={(r) => update({ subject: `${r.game_id}|${r.subject_id}` })}
          emptyText={needle ? `No players match “${q}”.` : "No projections published for this week yet."}
        />
      )}
    </section>
  );
}
