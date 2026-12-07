import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { Game, Row } from "../api";
import { GamesView } from "../views/GamesView";
import { parseState } from "../state";

const g = (id: string, away: string, home: string, utc: string, time: string, status: Game["freeze_status"] = "pregame"): Game => ({
  game_id: id, season: 2026, week: 13, kickoff_utc: utc, away_team: away, home_team: home, away_name: away, home_name: home,
  away_score: null, home_score: null, et_date: "2026-12-06", et_day: "Sunday, Dec 6", et_time: time, freeze_status: status,
  quote_time: null, snapshot_time: null, source: null,
});
const games = [
  g("tnf", "KC", "LA", "2026-12-04T01:15:00Z", "8:15 PM ET", "frozen"),
  g("a", "CIN", "CLE", "2026-12-06T18:00:00Z", "1:00 PM ET"),
  g("b", "BUF", "NE", "2026-12-06T21:25:00Z", "4:25 PM ET"),
];
const row = (subject_id: string, game_id: string, team: string, home_away: "home" | "away", points: number) =>
  ({ subject_id, game_id, name: subject_id, team, opponent: "X", home_away, position: "WR", points, low: points, high: points,
     complete: true, missing_required: [], coverage: {}, flags: [], kickoff_utc: "", et_day: "", et_time: "", quote_time: null,
     snapshot_time: "", source: "", freeze_status: "pregame", rank: 1, direct_market_mean: null, has_direct: false,
     kicker_confidence: null, result_status: "upcoming", actual: null, actual_note: null, percentile: null, outcome: null, forecast_available: true, actual_revision: null }) as Row;

vi.mock("../api", () => ({
  api: {
    projections: vi.fn(async (p: { game_id: string }) => ({
      rows: p.game_id === "a" ? [row("Chase", "a", "CIN", "away", 17), row("Jeudy", "a", "CLE", "home", 6)]
        : [row("Allen", "b", "BUF", "away", 21)],
    })),
  },
}));

describe("GamesView", () => {
  it("defaults to the next pregame game, filters by side, and changes game from the picker", async () => {
    const update = vi.fn();
    const state = { ...parseState(""), season: 2026, week: 13 };
    const { rerender } = render(<GamesView state={state} update={update} schedule={{ season: 2026, week: 13, weeks: [13], games }} />);
    expect(screen.getByRole("heading", { level: 2 })).toHaveTextContent("CIN @ CLE");
    await waitFor(() => expect(screen.getByText("Jeudy")).toBeInTheDocument());

    rerender(<GamesView state={{ ...state, side: "away" }} update={update} schedule={{ season: 2026, week: 13, weeks: [13], games }} />);
    expect(screen.queryByText("Jeudy")).not.toBeInTheDocument();
    expect(screen.getByText("Chase")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Change game" }));
    const dialog = screen.getByRole("dialog", { name: "Change game" });
    // 4:25 slot listed separately with its own row.
    expect(within(dialog).getByText("4:25 PM ET")).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: /BUF @ NE/ }));
    expect(update).toHaveBeenCalledWith({ game: "b", subject: undefined });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});
