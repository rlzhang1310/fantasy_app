import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { MatchupResponse, ScoreboardResponse, ScoreboardRow, ScoreboardSide } from "../api";
import { api } from "../api";
import { HistogramChart } from "../components/HistogramChart";
import { ResultCell } from "../components/ResultCell";
import { fmtPct, ordinal, pointsValues, rangeText, resultParts } from "../logic";
import { detectProvider, favoredText, liveStatusText, marginText, MyLeagueView, rowSummary } from "../views/MyLeagueView";
// Real API responses written by the backend contract tests:
//   tests/test_league.py::test_frontend_matchup_fixture_matches_api (Thursday game final, 2-team league)
//   tests/test_scoreboard.py (12-team league, week 13, every starter projected)
import thuFinalJson from "./fixtures/matchup_thu_final.json";
import thuBoardJson from "./fixtures/scoreboard_thu_final.json";
import board13Json from "./fixtures/scoreboard_week13.json";
import mineJson from "./fixtures/matchup_mine_week13.json";
import otherJson from "./fixtures/matchup_other_week13.json";
import pendingJson from "./fixtures/matchup_pending_week13.json";

const thuFinal = thuFinalJson as unknown as MatchupResponse;
const thuBoard = thuBoardJson as unknown as ScoreboardResponse;
const board13 = board13Json as unknown as ScoreboardResponse;
const mineDetail = mineJson as unknown as MatchupResponse;
const otherDetail = otherJson as unknown as MatchupResponse;
const pendingDetail = pendingJson as unknown as MatchupResponse;

describe("shared result rendering", () => {
  it("uses the exact result sentence", () => {
    expect(resultParts({ result_status: "final", projected: 14, actual: 22, percentile: 86 }).join(" · ")).toBe(
      "Final · Projected 14.0 · Actual 22.0 · 86th percentile",
    );
    expect(resultParts({ result_status: "final", projected: null, actual: 9, percentile: null }).join(" · ")).toBe(
      "Final · Actual 9.0 · Pregame forecast unavailable",
    );
    expect(resultParts({ result_status: "in_progress", projected: 14, actual: null, live: 6, percentile: null })).toEqual([
      "In progress", "Live 6.0", "Projected 14.0 (pregame forecast)",
    ]);
  });
  it("ordinals", () => {
    expect([1, 2, 3, 4, 11, 12, 13, 21, 86, 99.6].map(ordinal)).toEqual(["1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "86th", "100th"]);
  });
  it("ResultCell labels every number and pairs the range bar with a text equivalent", () => {
    const { container } = render(
      <ResultCell r={{ result_status: "final", projected: 14, actual: 22, percentile: 86 }} outcome={{ p10: 6, p50: 13, p90: 24 }} />,
    );
    expect(container.querySelector(".pp-nums")!.textContent).toBe("22.0 actual · 14.0 projected · +8.0 vs projection");
    expect(container.querySelector(".pp-note")!.textContent).toBe("86th percentile");
    expect(screen.getByRole("img", { name: "Pregame 10th–90th percentile 6.0–24.0, final 22.0" })).toBeInTheDocument();
    expect(container.querySelector(".rb-actual")).not.toBeNull();
  });
  it("tells an unplayed game apart from a genuine zero, and keeps an outside-range result visible", () => {
    const outcome = { p10: 3, p50: 8, p90: 15 };
    const { container: unplayed } = render(
      <ResultCell r={{ result_status: "upcoming", projected: 8.5, actual: null, percentile: null }} outcome={outcome} kickoff="Sun 1:00 PM ET" />,
    );
    expect(unplayed.querySelector(".pp-nums")!.textContent).toBe("– actual · 8.5 projected · Sun 1:00 PM ET");
    expect(unplayed.querySelector(".rb-actual")).toBeNull();
    const { container: zero } = render(
      <ResultCell r={{ result_status: "final", projected: 8.5, actual: 0, percentile: 4 }} outcome={outcome} />,
    );
    expect(zero.querySelector(".pp-nums")!.textContent).toBe("0.0 actual · 8.5 projected · −8.5 vs projection");
    expect(within(zero).getByRole("img").getAttribute("aria-label")).toMatch(/final 0\.0 \(outside the range\)/);
    const dot = Number(zero.querySelector(".rb-actual")!.getAttribute("cx"));
    expect(dot).toBeGreaterThanOrEqual(0);
    expect(dot).toBeLessThanOrEqual(120);
    // No frozen pregame forecast: no comparison, no bar.
    const { container: noFc } = render(<ResultCell r={{ result_status: "final", projected: null, actual: 9, percentile: null }} outcome={null} />);
    expect(noFc.textContent).toBe("9.0 actualno pregame forecast");
    expect(noFc.querySelector(".rangebar")).toBeNull();
  });
  it("marks a score so far apart from a final actual on the histogram", () => {
    const { container } = render(
      <HistogramChart title="t" xLabel="x" ariaLabel="a" bins={[{ x0: 0, x1: 10, p: 0.5 }, { x0: 10, x1: 20, p: 0.5 }]}
        markers={[{ x: 9.4, label: "Scored so far 9.4", kind: "live" }]} />,
    );
    expect(container.querySelector(".live-dot-mark")).not.toBeNull();
    expect(container.querySelector(".actual-dot")).toBeNull();
    expect(screen.getByText("Scored so far (game in progress)")).toBeInTheDocument();
  });
  it("keeps an extreme actual visible on the histogram", () => {
    const { container } = render(
      <HistogramChart title="t" xLabel="x" ariaLabel="a" bins={[{ x0: 0, x1: 10, p: 0.5 }, { x0: 10, x1: 20, p: 0.5 }]}
        markers={[{ x: 55, label: "Actual 55.0", kind: "actual" }]} />,
    );
    const dot = container.querySelector(".actual-dot")!;
    const cx = Number(dot.getAttribute("cx"));
    expect(cx).toBeGreaterThan(0);
    expect(cx).toBeLessThanOrEqual(640);
    expect(screen.getByText(/outside the forecast's plotted range/)).toBeInTheDocument();
  });
});

describe("My League", () => {
  beforeEach(() => localStorage.clear());
  afterEach(() => vi.restoreAllMocks());

  it("detects the provider from a pasted URL", () => {
    expect(detectProvider("https://sleeper.com/leagues/1234567890/team")).toBe("sleeper");
    expect(detectProvider("https://fantasy.espn.com/football/team?leagueId=123&seasonId=2026&teamId=4")).toBe("espn");
    expect(detectProvider("https://football.fantasysports.yahoo.com/f1/12345")).toBe("yahoo");
    expect(detectProvider("someusername")).toBeNull();
  });

  it("imports by username, asks for the team only when needed, then opens the scoreboard on my matchup", async () => {
    const yahoo = { configured: false, connected: false, oob: true };
    let imported = false;
    const key = thuBoard.league.league_key;
    vi.spyOn(api, "leagues").mockImplementation(async () =>
      imported ? { leagues: [{ league_key: key, name: thuBoard.league.name } as never], yahoo } : { leagues: [], yahoo },
    );
    const importLeague = vi.spyOn(api, "importLeague").mockResolvedValue({
      status: "choose_team", provider: "sleeper", league_key: key, week: 13,
      teams: [{ team_id: "1", name: "Thursday Heroes", owner_name: "me" }, { team_id: "2", name: "Sunday Scaries", owner_name: "rival" }],
    } as never);
    const chooseTeam = vi.spyOn(api, "chooseTeam").mockImplementation(async () => {
      imported = true;
      return {} as never;
    });
    vi.spyOn(api, "scoreboard").mockResolvedValue(thuBoard);
    const matchup = vi.spyOn(api, "matchup").mockResolvedValue(thuFinal);
    const onPlayer = vi.fn();

    render(<MyLeagueView onPlayer={onPlayer} />);
    const box = await screen.findByPlaceholderText(/./);
    expect(screen.getByRole("button", { name: "Import" })).toBeDisabled();
    fireEvent.change(box, { target: { value: "fixture_me" } });
    fireEvent.click(screen.getByRole("button", { name: "Import" }));
    await waitFor(() => expect(importLeague).toHaveBeenCalledWith({ provider: "sleeper", input: "fixture_me", user_id: undefined }));
    fireEvent.click(await screen.findByRole("button", { name: /Thursday Heroes/ }));
    await waitFor(() => expect(chooseTeam).toHaveBeenCalledWith(key, "1"));

    // The scoreboard opens on my matchup, from real API responses.
    const summary = await screen.findByRole("region", { name: "Matchup summary" });
    expect(matchup).toHaveBeenCalledWith(key, 13, { matchup: "m1", team_id: undefined });
    expect(within(summary).getByRole("img", { name: /^Win probability: Thursday Heroes 91%/ })).toBeInTheDocument();
    expect(within(summary).getByText("Leads now")).toBeInTheDocument();
    expect(within(summary).getByText("Projected to win")).toBeInTheDocument();
    expect(within(summary).getAllByText("scored so far")).toHaveLength(2);
    // Distributions are one click away, not competing with the scores.
    expect(screen.queryByText(/^Final margin:/)).toBeNull();
    fireEvent.click(within(summary).getByRole("button", { name: "Show distributions" }));
    expect(screen.getByText(/^Final margin: Thursday Heroes minus Sunday Scaries/)).toBeInTheDocument();
    expect(localStorage.getItem("myleague.key")).toBe(key);

    // Finished starters carry actual, projection, difference and percentile; clicking one opens the player
    // under the league's scoring.
    const kyren = screen.getAllByRole("button", { name: /Kyren Williams/ })[0].closest("li")!;
    expect(kyren.textContent).toMatch(/22\.0 actual · \d+\.\d projected · [+−]\d+\.\d/);
    expect(kyren.textContent).toMatch(/91st percentile/);
    fireEvent.click(within(kyren).getByRole("button", { name: /Kyren Williams/ }));
    expect(onPlayer).toHaveBeenCalledWith(expect.any(String), expect.any(String), { league: key, week: 13 });
  });
});

describe("weekly scoreboard", () => {
  beforeEach(() => localStorage.clear());
  afterEach(() => vi.restoreAllMocks());
  const key = board13.league.league_key;
  const setup = (boards: Record<number, ScoreboardResponse>) => {
    vi.spyOn(api, "leagues").mockResolvedValue({
      leagues: [{ league_key: key, name: board13.league.name } as never], yahoo: { configured: false, connected: false, oob: true },
    });
    const scoreboard = vi.spyOn(api, "scoreboard").mockImplementation(async (_k, w) => boards[w ?? 13]);
    const matchup = vi.spyOn(api, "matchup").mockImplementation(async (_k, _w, o) =>
      o?.matchup === "m3" || o?.team_id === "6" ? otherDetail : mineDetail);
    render(<MyLeagueView onPlayer={() => {}} />);
    return { scoreboard, matchup };
  };

  it("lists all six matchups with mine pinned first, then opens another in one click", async () => {
    const { matchup } = setup({ 13: board13 });
    const list = await screen.findByRole("navigation", { name: "Week 13 matchups" });
    const rows = within(list).getAllByRole("button");
    expect(rows).toHaveLength(6);
    expect(rows[0]).toHaveTextContent(/Projected.*Team A.*You.*Team J/);
    expect(rows[0]).toHaveAttribute("aria-pressed", "true");
    expect(rows[3]).toHaveTextContent(/Team F.*Team G/);
    expect(within(rows[3]).queryByText("You")).toBeNull();
    await screen.findByRole("img", { name: /^Win probability: Team A/ });

    fireEvent.click(rows[3]);
    await waitFor(() => expect(matchup).toHaveBeenLastCalledWith(key, 13, { matchup: "m3", team_id: "6" }));
    await screen.findByRole("img", { name: /^Win probability: Team F \d+%.*Team G \d+%$/ });
    // The verdict names the favourite, so its direction is unambiguous; the scoreboard stays in place.
    expect(screen.getByText("Team G favored by 20.7 points")).toBeInTheDocument();
    expect(within(list).getAllByRole("button")).toHaveLength(6);
    expect(screen.getByRole("region", { name: "Team F starting lineup" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Team G starting lineup" })).toBeInTheDocument();
    expect(within(list).getAllByRole("button")[3]).toHaveAttribute("aria-pressed", "true");

    // "My matchup" goes straight back.
    fireEvent.click(screen.getByRole("button", { name: "My matchup" }));
    await waitFor(() => expect(matchup).toHaveBeenLastCalledWith(key, 13, { matchup: "m5", team_id: undefined }));
  });

  it("follows the team I'm browsing into another week", async () => {
    // Week 14: Team F plays a different opponent under a different key.
    const week14: ScoreboardResponse = {
      ...board13, week: 14,
      matchups: board13.matchups.map((r) => ({ ...r, weeks: [14], key: `w14-${r.key}` })),
      my_matchup: `w14-${board13.my_matchup}`,
    };
    const { scoreboard, matchup } = setup({ 13: board13, 14: week14 });
    const list = await screen.findByRole("navigation", { name: "Week 13 matchups" });
    fireEvent.click(within(list).getAllByRole("button")[3]);
    await waitFor(() => expect(matchup).toHaveBeenLastCalledWith(key, 13, { matchup: "m3", team_id: "6" }));
    fireEvent.click(screen.getByRole("button", { name: "Next week" }));
    await waitFor(() => expect(scoreboard).toHaveBeenLastCalledWith(key, 14));
    await waitFor(() => expect(matchup).toHaveBeenLastCalledWith(key, 14, { matchup: "w14-m3", team_id: "6" }));
  });

  it("shows the scores each row's state calls for", async () => {
    const rows = board13.matchups.map((r) => ({ ...r, sides: r.sides.map((x) => ({ ...x })) }));
    rows[1].status = "final";
    rows[1].sides[0].current_points = 121.36;
    rows[1].sides[1].current_points = 98.04;
    rows[2].status = "live";
    rows[2].sides[0].current_points = 61.4;
    rows[2].sides[1].current_points = 70.12;
    rows[3].status = "lineup_pending";
    rows[3].sides[1].lineup_pending = true;
    setup({ 13: { ...board13, matchups: rows } });
    const list = await screen.findByRole("navigation", { name: "Week 13 matchups" });
    const b = within(list).getAllByRole("button");
    expect(b[0]).toHaveTextContent(/^Projected.*Team A.*\d+\.\d.*Team J.*\d+\.\d$/);
    expect(b[1]).toHaveTextContent(/^Final.*121\.36.*98\.04$/);
    expect(b[2]).toHaveTextContent(/^Live.*61\.40.*70\.12.*Proj\. final \d+\.\d–\d+\.\d$/);
    expect(b[3]).toHaveTextContent(/^Lineup pending.*–.*–.*Lineup pending \(/);
  });

  it("refreshes a stale week after showing the cached pairings", async () => {
    const stale = { ...board13, schedule: { ...board13.schedule, freshness: "stale" as const } };
    setup({ 13: stale });
    const refresh = vi.spyOn(api, "refreshWeek").mockResolvedValue(board13);
    await screen.findByRole("navigation", { name: "Week 13 matchups" });
    await waitFor(() => expect(refresh).toHaveBeenCalledWith(key, 13));
  });

  it("tells 'schedule not published' apart from 'sync failed'", async () => {
    const empty = { ...board13, matchups: [], my_matchup: null };
    setup({ 13: { ...empty, schedule: { ...board13.schedule, status: "not_published" } } });
    expect(await screen.findByText(/Schedule not published/)).toBeInTheDocument();
    cleanup();
    vi.restoreAllMocks();
    setup({ 13: { ...empty, schedule: { ...board13.schedule, status: "never_fetched", error: "HTTP 503" } } });
    expect(await screen.findByRole("alert")).toHaveTextContent(/Sync failed: HTTP 503/);
  });

  it("shows 'projections pending' instead of a total or margin built from missing forecasts", async () => {
    vi.spyOn(api, "leagues").mockResolvedValue({
      leagues: [{ league_key: key, name: board13.league.name } as never], yahoo: { configured: false, connected: false, oob: true },
    });
    vi.spyOn(api, "scoreboard").mockResolvedValue(board13);
    vi.spyOn(api, "matchup").mockResolvedValue(pendingDetail);
    render(<MyLeagueView onPlayer={() => {}} />);
    const summary = await screen.findByRole("region", { name: "Matchup summary" });
    expect(within(summary).getAllByText("Projections pending · 0 of 9 starters projected")).toHaveLength(2);
    expect(within(summary).queryByText(/^10th–90th percentile \d/)).toBeNull();
    expect(within(summary).queryByRole("img", { name: /^Win probability/ })).toBeNull();
    expect(within(summary).queryByText(/^Final margin/)).toBeNull();
    expect(within(summary).getByText(/once every starter has a forecast/)).toBeInTheDocument();
    expect(screen.getAllByText("0 of 9 starters projected").length).toBe(2); // one per lineup
  });

  it("summarizes every row state", () => {
    const base = board13.matchups[0];
    const side = (o: Partial<ScoreboardSide>) => ({ ...base.sides[0], ...o });
    const r = (status: ScoreboardRow["status"], sides = base.sides): ScoreboardRow => ({ ...base, status, sides });
    expect(rowSummary(r("projections_pending", [side({ coverage: { projected: 7, starters: 9 } }),
      side({ coverage: { projected: 0, starters: 9 } })]))).toBe("Projections pending (7 of 18 starters)");
    expect(rowSummary(r("lineup_pending", [side({}), side({ name: "Team J", lineup_pending: true })]))).toBe("Lineup pending (Team J)");
    expect(rowSummary(r("live", [side({ current_points: 52.3, expected_points: 110.2 }), side({ current_points: 48.1, expected_points: 101.4 })])))
      .toBe("52.3–48.1 · projected 110.2–101.4");
    expect(rowSummary(r("final", [side({ current_points: 110.42 }), side({ current_points: 119.38 })]))).toBe("Final 110.42–119.38");
    expect(rowSummary(r("tbd"))).toBe("Opponent to be decided");
    expect(marginText(3.24, "Team C", "Team D")).toBe("Team C by 3.2");
    expect(marginText(-3.24, "Team C", "Team D")).toBe("Team D by 3.2");
    expect(marginText(0.01, "Team C", "Team D")).toBe("Even");
    expect(favoredText(-6.24, "Boston", "Cambridge")).toBe("Cambridge favored by 6.2 points");
    expect(favoredText(0.04, "Boston", "Cambridge")).toBe("Projected dead even");
  });
});

describe("live scoring", () => {
  beforeEach(() => localStorage.clear());
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("separates scored, pregame and projected final: 16.0 pregame, 9.4 scored, 5.1 remaining -> 14.5", () => {
    const r = { result_status: "in_progress" as const, projected: 16, actual: null, live: 9.4, percentile: null,
      basis: "pace" as const, projectedFinal: 14.5 };
    expect(pointsValues(r).map((v) => `${v.value} ${v.unit}`).join(" · ")).toBe("9.4 scored · 16.0 pregame · 14.5 proj. final");
    expect(rangeText(r, { p10: 6, p90: 26 })).toBe("pace-based estimate");
    // No clock or no live score: the score shows, the live projection is marked unavailable.
    const off = { ...r, basis: "unavailable" as const, projectedFinal: null };
    expect(pointsValues(off).map((v) => `${v.value} ${v.unit}`).join(" · ")).toBe("9.4 scored · 16.0 pregame · – proj. final");
    expect(rangeText(off, { p10: 6, p90: 26 })).toBe("live projection unavailable");
    // In progress without a score, unstarted, and a confirmed zero all read differently.
    expect(pointsValues({ ...off, live: null })[0]).toMatchObject({ value: "–", unit: "scored" });
    expect(pointsValues({ result_status: "upcoming", projected: 16, actual: null, percentile: null })[0]).toMatchObject({ value: "–", unit: "actual" });
    expect(pointsValues({ ...r, live: 0 })[0]).toMatchObject({ value: "0.0", unit: "scored" });
    expect(pointsValues({ result_status: "final", projected: 16, actual: 0, percentile: 2 })[0]).toMatchObject({ value: "0.0", unit: "actual" });
  });

  it("says when scores were last updated, and keeps the last scores when an update fails", () => {
    const lv = { active: true, poll_seconds: 60, clock_fetched_at: "2026-12-06T19:30:00+00:00", clock_error: null,
      scores_updated_at: "2026-12-06T19:30:05+00:00", scores_error: null, scores_error_at: null, estimate: "pace" as const,
      now: "2026-12-06T19:30:05+00:00" };
    expect(liveStatusText(lv, null)).toEqual({ text: "Scores updated 2:30:05 PM ET · updates every 60 s", warn: null });
    const failed = liveStatusText({ ...lv, scores_error: "503 Service Unavailable", scores_error_at: "2026-12-06T19:31:10+00:00",
      clock_error: "timeout" }, null)!;
    expect(failed.warn).toBe("Score update failed at 2:31:10 PM ET (503 Service Unavailable); showing scores from 2:30:05 PM ET. "
      + "Game clock unavailable (timeout); live projections use the clock from 2:30:00 PM ET.");
    expect(liveStatusText({ ...lv, active: false }, null)).toBeNull();
  });

  it("an open page polls while games are live and picks up the new scores", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const key = board13.league.league_key;
    const lv = { active: true, poll_seconds: 60, clock_fetched_at: "2026-12-06T19:30:00+00:00", clock_error: null,
      scores_updated_at: "2026-12-06T19:30:00+00:00", scores_error: null, scores_error_at: null, estimate: "pace" as const,
      now: "2026-12-06T19:30:00+00:00" };
    const live = (pts: number, at: string): ScoreboardResponse => {
      const b = JSON.parse(JSON.stringify(board13)) as ScoreboardResponse;
      b.league.connection = "live";
      b.matchups[0].status = "live";
      b.matchups[0].sides[0].current_points = pts;
      b.matchups[0].sides[1].current_points = 3;
      b.live = { ...lv, scores_updated_at: at };
      return b;
    };
    vi.spyOn(api, "leagues").mockResolvedValue({
      leagues: [{ league_key: key, name: board13.league.name } as never], yahoo: { configured: false, connected: false, oob: true },
    });
    vi.spyOn(api, "scoreboard").mockResolvedValue(live(10, "2026-12-06T19:30:00+00:00"));
    vi.spyOn(api, "matchup").mockResolvedValue(mineDetail);
    const refresh = vi.spyOn(api, "refreshWeek")
      .mockResolvedValueOnce(live(17.5, "2026-12-06T19:31:00+00:00"))
      .mockRejectedValueOnce(new Error("network down"));
    render(<MyLeagueView onPlayer={() => {}} />);
    const first = await screen.findByText("Scores updated 2:30:00 PM ET · updates every 60 s");
    expect(first).toBeInTheDocument();
    expect(document.querySelector(".mrow.on .mrow-num")!.textContent).toBe("10.00");
    await vi.advanceTimersByTimeAsync(60_000);
    await waitFor(() => expect(document.querySelector(".mrow.on .mrow-num")!.textContent).toBe("17.50"));
    expect(refresh).toHaveBeenCalledWith(key, 13);
    expect(screen.getByText("Scores updated 2:31:00 PM ET · updates every 60 s")).toBeInTheDocument();
    // A failed poll keeps the last scores and says so.
    await vi.advanceTimersByTimeAsync(60_000);
    await waitFor(() => expect(screen.getByText(/Live update failed \(network down\); showing the last scores/)).toBeInTheDocument());
    expect(document.querySelector(".mrow.on .mrow-num")!.textContent).toBe("17.50");
  });
});

describe("matchup header by state", () => {
  beforeEach(() => localStorage.clear());
  afterEach(() => vi.restoreAllMocks());
  const key = board13.league.league_key;
  const show = async (detail: MatchupResponse) => {
    vi.spyOn(api, "leagues").mockResolvedValue({
      leagues: [{ league_key: key, name: board13.league.name } as never], yahoo: { configured: false, connected: false, oob: true },
    });
    vi.spyOn(api, "scoreboard").mockResolvedValue(board13);
    vi.spyOn(api, "matchup").mockResolvedValue(detail);
    render(<MyLeagueView onPlayer={() => {}} />);
    return screen.findByRole("region", { name: "Matchup summary" });
  };
  const copy = (): MatchupResponse => JSON.parse(JSON.stringify(mineDetail));
  const big = (summary: HTMLElement) => [...summary.querySelectorAll(".tc-big")].map((e) => e.textContent);

  it("pregame: projected finals lead, then the favourite in plain language and one win-probability bar", async () => {
    const d = copy();
    const m = d.matchup!;
    const summary = await show(d);
    expect(big(summary)).toEqual([m.simulation.team!.mean.toFixed(1), m.simulation.opponent!.mean.toFixed(1)]);
    expect(within(summary).getAllByText("projected points")).toHaveLength(2);
    expect(within(summary).getByText(favoredText(m.simulation.margin!.mean, "Team A", "Team J"))).toBeInTheDocument();
    const bar = within(summary).getByRole("img", { name: /^Win probability/ });
    const { win, tie, loss } = m.simulation.margin!;
    expect(bar).toHaveAccessibleName(
      `Win probability: Team A ${fmtPct(win, 0)}${tie! >= 0.0005 ? `, tie ${fmtPct(tie, 1)}` : ""}, Team J ${fmtPct(loss, 0)}`);
  });

  it("live: who leads now and who is projected to win read without a click (Boston vs Cambridge)", async () => {
    const d = copy();
    const m = d.matchup!;
    m.mine.name = "Boston";
    m.opponent!.name = "Cambridge";
    for (const [t, pts] of [[m.mine, 84.2], [m.opponent!, 78.0]] as const) {
      t.current_points = pts;
      t.started = true;
      t.starters[0].state = "in_progress";
      t.starters[0].live_points = 6;
      t.starters[1].state = "final";
      t.starters[1].actual = 12;
      t.starters[1].percentile = 60;
    }
    Object.assign(m.simulation.team!, { mean: 112.4 });
    Object.assign(m.simulation.opponent!, { mean: 118.6 });
    Object.assign(m.simulation.margin!, { mean: -6.2, win: 0.31, tie: 0.012, loss: 0.678 });
    const summary = await show(d);
    expect(big(summary)).toEqual(["84.20", "78.00"]);
    expect(within(summary).getAllByText("scored so far")).toHaveLength(2);
    expect(within(summary).getAllByText(/^Projected final/).map((e) => e.textContent)).toEqual(["Projected final 112.4", "Projected final 118.6"]);
    const thirds = [...summary.querySelectorAll(".tc-third")].map((e) => e.textContent);
    expect(thirds).toHaveLength(2);
    for (const t of thirds) expect(t).toMatch(/^1 playing · 7 yet to play · pregame \d+\.\d$/);
    const leads = within(summary).getByText("Leads now").nextSibling as HTMLElement;
    const proj = within(summary).getByText("Projected to win").nextSibling as HTMLElement;
    expect(leads).toHaveTextContent("Boston by 6.20");
    expect(proj).toHaveTextContent("Cambridge, 118.6–112.4");
    expect(within(summary).getByRole("note")).toHaveTextContent("Cambridge trails now but is projected to finish ahead.");
    expect(within(summary).getByRole("img", { name: "Win probability: Boston 31%, tie 1.2%, Cambridge 68%" })).toBeInTheDocument();
    expect(within(summary).getByText("Tie 1.2%")).toBeInTheDocument();
    expect(document.querySelector(".detail-top .state")).toHaveTextContent("Live");
  });

  it("live with a game clock: pace-based projected finals, labelled, and the clock on the player row", async () => {
    const d = copy();
    const m = d.matchup!;
    for (const t of [m.mine, m.opponent!]) {
      t.started = true;
      const s = t.starters[0];
      Object.assign(s, { state: "in_progress", live_points: 9.4, projection_basis: "pace", projected_final: 14.5, remaining: 5.1,
        fraction_remaining: 0.31875, forecast: { ...s.forecast!, mean: 16 },
        clock: { game_id: s.game_id, state: "in", status: "STATUS_IN_PROGRESS", period: 3, clock_seconds: 247.5,
          display: "Q3 4:07", home_score: 17, away_score: 10, fetched_at: "2026-12-06T19:30:00+00:00", source: "espn_scoreboard" } });
      t.live_pace = [s.name];
    }
    m.live_estimate = true;
    const summary = await show(d);
    expect([...summary.querySelectorAll(".tc-second .est-tag")].map((e) => e.textContent)).toEqual(["pace-based estimate", "pace-based estimate"]);
    expect(within(summary).getByText("live · pace-based estimate")).toBeInTheDocument();
    expect(within(summary).getByText(/keeps every point already scored and simulates only the production still to come/)).toBeInTheDocument();
    const row = document.querySelector(".lineup.side-a .players .prow")!;
    expect(row.querySelector(".state-text")!.textContent).toBe("Live · Q3 4:07");
    expect(row.querySelector(".pp-nums")!.textContent).toBe("9.4 scored · 16.0 pregame · 14.5 proj. final");
    expect(row.querySelector(".pp-note")!.textContent).toBe("pace-based estimate");
  });

  it("final: a tie leads with the scores, keeps a genuine zero, and shows the frozen pregame projection second", async () => {
    const d = copy();
    const m = d.matchup!;
    const total = 101.5;
    for (const t of [m.mine, m.opponent!]) {
      for (const s of t.starters) {
        s.state = "final";
        s.actual = s.forecast!.mean;
        s.percentile = 50;
      }
      Object.assign(t, { current_points: total, all_final: true, started: true });
      t.legs[0].points = total;
    }
    const k = m.mine.starters.find((s) => s.position === "K")!;
    k.actual = 0;
    k.percentile = 3;
    m.complete = true;
    m.result = { mine: total, theirs: total, margin: 0, outcome: "Tie", winner: null };
    const summary = await show(d);
    expect(big(summary)).toEqual(["101.50", "101.50"]);
    expect(within(summary).getAllByText("final points")).toHaveLength(2);
    expect(within(summary).getByRole("status")).toHaveTextContent("Tie at 101.50You tied");
    expect(within(summary).queryByText("Winner")).toBeNull();
    expect(within(summary).queryByRole("img", { name: /^Win probability/ })).toBeNull();
    expect([...summary.querySelectorAll(".tc-second")].map((e) => e.textContent)).toEqual([
      expect.stringMatching(/^Pregame projection \d+\.\d \([+−]?\d+\.\d\)$/), expect.stringMatching(/^Pregame projection \d+\.\d/)]);
    expect(within(summary).getByText(/^Pregame projection \d+\.\d–\d+\.\d · Team A was favored by/)).toBeInTheDocument();
    const row = screen.getAllByRole("button", { name: k.name })[0].closest("li")!;
    expect(row.textContent).toContain(`0.0 actual · ${k.forecast!.mean.toFixed(1)} projected · −${k.forecast!.mean.toFixed(1)}`);
    expect(row.textContent).toContain("3rd percentile");
  });

  it("withheld: the reason sits where the probability would be, and the scores stay", async () => {
    const d = copy();
    const m = d.matchup!;
    m.probability_withheld = true;
    m.coverage_gaps = ["Travis Kelce: TE reception bonus is not modelled"];
    Object.assign(m.simulation.margin!, { win: null, tie: null, loss: null });
    const summary = await show(d);
    expect(within(summary).queryByRole("img", { name: /^Win probability/ })).toBeNull();
    const note = within(summary).getByText("Win probability withheld").closest("[role=note]")!;
    expect(note).toHaveTextContent("Travis Kelce: TE reception bonus is not modelled");
    expect(big(summary)).toEqual([m.simulation.team!.mean.toFixed(1), m.simulation.opponent!.mean.toFixed(1)]);
  });
});
