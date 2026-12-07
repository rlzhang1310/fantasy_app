import { describe, expect, it } from "vitest";
import type { Game, Row } from "../api";
import { fmtCents, fmtPts, groupSchedule, matchesPosition, sortRows } from "../logic";
import { parseState, toSearch } from "../state";

const game = (id: string, utc: string, time: string, date = "2026-12-06", day = "Sunday, Dec 6"): Game => ({
  game_id: id, season: 2026, week: 13, kickoff_utc: utc, away_team: "A", home_team: "B", away_name: "A", home_name: "B",
  away_score: null, home_score: null, et_date: date, et_day: day, et_time: time, freeze_status: "pregame",
  quote_time: null, snapshot_time: null, source: null,
});

describe("groupSchedule", () => {
  it("keeps 4:05 and 4:25 kickoffs in separate slots and every matchup its own row", () => {
    const days = groupSchedule([
      game("g3", "2026-12-06T21:25:00+00:00", "4:25 PM ET"),
      game("g1", "2026-12-06T18:00:00+00:00", "1:00 PM ET"),
      game("g2", "2026-12-06T21:05:00+00:00", "4:05 PM ET"),
      game("g4", "2026-12-06T21:25:00+00:00", "4:25 PM ET"),
      game("g0", "2026-12-04T01:15:00+00:00", "8:15 PM ET", "2026-12-03", "Thursday, Dec 3"),
    ]);
    expect(days.map((d) => d.day)).toEqual(["Thursday, Dec 3", "Sunday, Dec 6"]);
    expect(days[1].slots.map((s) => s.time)).toEqual(["1:00 PM ET", "4:05 PM ET", "4:25 PM ET"]);
    expect(days[1].slots[2].games.map((g) => g.game_id)).toEqual(["g3", "g4"]);
  });
});

describe("position filter", () => {
  it("FLEX is RB/WR/TE only", () => {
    expect(["QB", "RB", "WR", "TE", "K", "D/ST"].filter((p) => matchesPosition(p, "FLEX"))).toEqual(["RB", "WR", "TE"]);
    expect(matchesPosition("D/ST", "D/ST")).toBe(true);
    expect(matchesPosition("K", "All")).toBe(true);
  });
});

describe("formatting and ordering", () => {
  it("rounds only for display and ranks on full precision", () => {
    const r = (name: string, points: number, complete = true) => ({ name, points, complete }) as Row;
    const out = sortRows([r("a", 10.04), r("b", 10.049), r("c", 30, false)], "desc");
    expect(out.map((x) => x.name)).toEqual(["b", "a", "c"]);
    expect(fmtPts(10.049)).toBe("10.0");
  });
  it("formats sub-cent prices", () => {
    expect(fmtCents(0.72)).toBe("72¢");
    expect(fmtCents(0.725)).toBe("72.5¢");
    expect(fmtCents(null)).toBe("–");
  });
});

describe("URL state", () => {
  it("round-trips shared settings", () => {
    const s = parseState("?view=rankings&platform=yahoo&reception=half&pos=FLEX&week=13&season=2026");
    expect(s).toMatchObject({ view: "rankings", platform: "yahoo", reception: "half", position: "FLEX", week: 13 });
    expect(parseState(toSearch(s))).toEqual(s);
  });
  it("defaults to ESPN and All", () => {
    globalThis.localStorage?.clear?.();
    const s = parseState("");
    expect(s.platform).toBe("espn");
    expect(s.position).toBe("All");
    expect(s.view).toBe("games");
  });
});
