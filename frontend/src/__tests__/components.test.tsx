import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { LadderData, Row } from "../api";
import { PositionFilter, ScoringControls } from "../components/Controls";
import { ExceedanceChart } from "../components/ExceedanceChart";
import { ProjectionsTable } from "../components/ProjectionsTable";

const row = (over: Partial<Row>): Row => ({
  subject_id: "x", game_id: "g", name: "X", team: "BUF", opponent: "NE", home_away: "away", position: "QB",
  points: 20, low: 19, high: 21, complete: true, missing_required: [], coverage: { market: 4 }, flags: [],
  kickoff_utc: "2026-12-06T18:00:00Z", et_day: "Sunday", et_time: "1:00 PM ET", quote_time: "2026-12-04T22:00:00Z",
  snapshot_time: "2026-12-04T22:00:00Z", source: "kalshi-live", freeze_status: "pregame", rank: 1,
  direct_market_mean: null, has_direct: false, kicker_confidence: null,
  result_status: "upcoming", actual: null, actual_note: null, percentile: null, outcome: null, forecast_available: true, actual_revision: null, ...over,
});

describe("controls", () => {
  it("uses the exact platform and reception labels", () => {
    render(<ScoringControls platform="espn" reception="ppr" onChange={() => {}} />);
    for (const l of ["ESPN", "Sleeper", "Yahoo", "Standard", "Half-PPR", "PPR"]) expect(screen.getByRole("radio", { name: l })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: "ESPN" })).toHaveAttribute("aria-checked", "true");
  });
  it("position filter has all options", () => {
    const fn = vi.fn();
    render(<PositionFilter value="All" onChange={fn} />);
    fireEvent.click(screen.getByRole("radio", { name: "FLEX" }));
    expect(fn).toHaveBeenCalledWith("FLEX");
    expect(screen.getAllByRole("radio").map((b) => b.textContent)).toEqual(["All", "QB", "RB", "WR", "TE", "FLEX", "K", "D/ST"]);
  });
});

describe("ProjectionsTable", () => {
  it("ranks complete rows and keeps incomplete ones out of the ranking", () => {
    const onSelect = vi.fn();
    render(
      <ProjectionsTable
        rows={[row({ subject_id: "a", name: "Alpha", points: 12.34 }), row({ subject_id: "b", name: "Beta", points: 18.06 }),
          row({ subject_id: "c", name: "Gamma", points: 40, complete: false, missing_required: ["pass_yds"] })]}
        onSelect={onSelect}
      />,
    );
    const ranked = screen.getAllByRole("row").filter((r) => r.getAttribute("aria-label"));
    expect(ranked[0]).toHaveAccessibleName(/Beta, 18.1/);
    expect(screen.getByText(/1 with incomplete market coverage/)).toBeInTheDocument();
    fireEvent.click(screen.getByText("Alpha"));
    expect(onSelect).toHaveBeenCalledWith(expect.objectContaining({ subject_id: "a" }));
  });
});

describe("ExceedanceChart", () => {
  it("renders quote bars and a dashed extrapolated section", () => {
    const data: LadderData = {
      stat: "pass_yds", series: ["KXNFLPASSYDS"], settlement: "", mean: 230, low: 226, high: 233, parts: {},
      quantiles: { p10: 150, p50: 230, p90: 300 }, flags: [], family: "normal", tail_params: {}, tail_sensitivity: 1,
      ladder: { flags: [], points: [
        { threshold: 199.5, bid: 0.7, ask: 0.72, lower: 0.7, upper: 0.72, estimate: 0.71, label: "quote_mid", informative: true, anchor: true, tickers: [], notes: [], conflict: false, stale: false, fallback_age_s: null },
        { threshold: 249.5, bid: null, ask: 0.4, lower: 0, upper: 0.4, estimate: 0.3, label: "interpolated", informative: false, anchor: true, tickers: [], notes: [], conflict: false, stale: false, fallback_age_s: null },
      ] },
      curve: [ { x: 150, p: 0.9, region: "extrapolated" }, { x: 199.5, p: 0.71, region: "quoted" }, { x: 249.5, p: 0.3, region: "quoted" }, { x: 300, p: 0.1, region: "extrapolated" } ],
    };
    const { container } = render(<ExceedanceChart data={data} label="Passing yards" />);
    expect(container.querySelectorAll(".qbar.open").length).toBe(1);
    expect(container.querySelectorAll(".curve.dashed").length).toBe(2);
    expect(container.querySelectorAll(".anchor.hollow").length).toBe(1);
  });
});
