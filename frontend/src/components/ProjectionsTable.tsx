import { useState } from "react";
import type { Row } from "../api";
import { FLAG_TEXT, FREEZE_LABEL, coverageSummary, fmtPts, fmtTime, resultParts, sortRows } from "../logic";
import { ResultCell, rangeDomain } from "./ResultCell";

export function rowResult(r: Row) {
  return { result_status: r.result_status, projected: r.forecast_available ? r.points : null, actual: r.actual,
    percentile: r.percentile };
}

interface Props {
  rows: Row[];
  onSelect: (row: Row) => void;
  selected?: string;
  showGame?: boolean;
  sortable?: boolean;
  emptyText?: string;
}

/** One table for every view. Ranking is on full precision; display rounds. */
export function ProjectionsTable({ rows, onSelect, selected, showGame = true, sortable = false, emptyText }: Props) {
  const [dir, setDir] = useState<"desc" | "asc">("desc");
  const sorted = sortRows(rows, dir);
  const complete = sorted.filter((r) => r.complete);
  const incomplete = sorted.filter((r) => !r.complete && r.points !== null);
  const actualOnly = sorted.filter((r) => r.points === null);
  // Rank within the rows shown (e.g. positional rank under a QB filter), always best-first on full precision.
  const rankOf = new Map(sortRows(complete, "desc").map((r, i) => [`${r.game_id}|${r.subject_id}`, i + 1]));
  // One range scale for the whole table, so the bars are comparable down the column.
  const domain = rangeDomain(rows.map((r) => ({ range: r.outcome, actual: r.result_status === "final" ? r.actual : null })));
  if (!rows.length) return <p className="empty">{emptyText ?? "No projections for this selection."}</p>;
  const header = (
    <thead>
      <tr>
        <th scope="col" className="num">#</th>
        <th scope="col">Player / unit</th>
        <th scope="col">Team</th>
        <th scope="col">Pos</th>
        <th scope="col" className="num" aria-sort={sortable ? (dir === "desc" ? "descending" : "ascending") : undefined}>
          {sortable ? (
            <button type="button" className="sort" onClick={() => setDir(dir === "desc" ? "asc" : "desc")}>
              Proj {dir === "desc" ? "▼" : "▲"}
            </button>
          ) : (
            "Proj"
          )}
        </th>
        <th scope="col">Fantasy points</th>
        <th scope="col" className="num" title="How far the projected MEAN moves between bid and ask quotes (not an outcome range)">
          Range from quotes
        </th>
        <th scope="col">Coverage</th>
        <th scope="col">Quotes</th>
      </tr>
    </thead>
  );
  const body = (list: Row[], ranked: boolean) => (
    <tbody>
      {list.map((r) => {
        const key = `${r.game_id}|${r.subject_id}`;
        const flags = r.flags.map((f) => FLAG_TEXT[f] ?? f);
        return (
          <tr
            key={key}
            className={key === selected ? "selected" : ""}
            tabIndex={0}
            onClick={() => onSelect(r)}
            onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && (e.preventDefault(), onSelect(r))}
            aria-label={`${r.name}, ${r.points === null ? "no pregame forecast" : `${fmtPts(r.points)} projected points`}; ${resultParts(rowResult(r)).join(", ")}`}
          >
            <td className="num muted">{ranked ? rankOf.get(key) : "–"}</td>
            <td className="name">
              {r.name}
              {r.kicker_confidence === "uncertain" && <span className="badge warn" title="Kicker assignment uncertain">?</span>}
            </td>
            <td>
              {r.team} <span className="muted">{showGame ? `${r.home_away === "home" ? "vs" : "@"} ${r.opponent}` : ""}</span>
            </td>
            <td>{r.position}</td>
            <td className="num strong">
              {r.points === null ? "–" : ranked ? fmtPts(r.points) : <span title="Incomplete: partial subtotal">({fmtPts(r.points)})</span>}
            </td>
            <td className="result-cell">
              <ResultCell r={rowResult(r)} outcome={r.outcome} domain={domain} kickoff={showGame ? `${r.et_day.slice(0, 3)} ${r.et_time}` : null} />
              {r.actual_note && <span className="muted small"> ({r.actual_note})</span>}
            </td>
            <td className="num muted">
              {r.low === null ? "–" : `${fmtPts(r.low)}–${fmtPts(r.high)}`}
            </td>
            <td className="coverage">
              <span>{coverageSummary(r.coverage)}</span>
              {flags.length > 0 && (
                <span className="badge" title={flags.join("\n")} aria-label={flags.join("; ")}>
                  ⚑ {flags.length}
                </span>
              )}
              {!r.complete && <span className="muted small"> missing {r.missing_required.join(", ")}</span>}
            </td>
            <td className="small">
              <span className={`status-dot ${r.freeze_status}`} aria-hidden="true" />
              {r.quote_time ? (
                <span title={`${FREEZE_LABEL[r.freeze_status]}. Quotes observed ${fmtTime(r.quote_time)}`}>
                  {r.freeze_status === "frozen" ? "Frozen" : "Pregame"} · {fmtTime(r.quote_time)}
                </span>
              ) : (
                <span className="muted">No quotes</span>
              )}
            </td>
          </tr>
        );
      })}
    </tbody>
  );
  return (
    <div className="table-wrap">
      <table className="proj">
        <caption className="sr-only">Projected fantasy points</caption>
        {header}
        {body(complete, true)}
      </table>
      {actualOnly.length > 0 && (
        <details className="incomplete">
          <summary>{actualOnly.length} with actual results but no saved pregame forecast (not ranked, no percentile)</summary>
          <table className="proj">
            {header}
            {body(actualOnly, false)}
          </table>
        </details>
      )}
      {incomplete.length > 0 && (
        <details className="incomplete">
          <summary>
            {incomplete.length} with incomplete market coverage (not ranked; partial subtotals in parentheses)
          </summary>
          <table className="proj">
            {header}
            {body(incomplete, false)}
          </table>
        </details>
      )}
    </div>
  );
}
