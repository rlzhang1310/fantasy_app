import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { VenueCell } from "../components/DetailPanel";
import type { LadderPoint } from "../api";

const base: LadderPoint = {
  threshold: 3.5, bid: 0.5, ask: null, lower: 0.5, upper: 1, estimate: 0.52, label: "interpolated",
  informative: false, anchor: true, tickers: ["K", "PM-103"], notes: [], conflict: false, stale: false,
  fallback_age_s: null,
};

describe("VenueCell", () => {
  it("shows each venue's own quote and the depth decision for a crossed threshold", () => {
    const p: LadderPoint = {
      ...base,
      venues: [
        { venue: "kalshi", ticker: "K", market_id: null, bid: 0.46, ask: 0.47, relation: "base", used: "none", reason: null, observed_at: null },
        { venue: "polymarket", ticker: "PM-103", market_id: "103", bid: 0.5, ask: 0.58, relation: "lower_bound", used: "bid",
          reason: "Polymarket resolves Under/No if the player is inactive or does not play (Kalshi: fair price); ask not usable as an upper bound",
          observed_at: null },
      ],
      combine: {
        outcome: "resolved", notes: [],
        cross: { side: "other_bid_over_kalshi_ask", resolution: { winner: "polymarket", basis: "depth", side: "other_bid_over_kalshi_ask",
          kalshi_depth: 327, other_depth: 500, reason: "persistent cross" } },
      },
    };
    render(<VenueCell p={p} />);
    expect(screen.getByText(/Kalshi 46¢–47¢ \(not used\)/)).toBeTruthy();
    expect(screen.getByText(/Polymarket 50¢–58¢ \(bid used\)/)).toBeTruthy();
    expect(screen.getByText(/ask not usable as an upper bound/)).toBeTruthy();
    expect(screen.getByText(/Polymarket won \(depth 327 on Kalshi vs 500 on Polymarket\)/)).toBeTruthy();
  });

  it("renders nothing for a Kalshi-only threshold", () => {
    const { container } = render(<VenueCell p={base} />);
    expect(container.textContent).toBe("");
  });

  it("names the venue behind each bound and what ProphetX did", () => {
    const p: LadderPoint = {
      ...base, threshold: 64.5, bid: 0.125, ask: 0.153847, tickers: ["PX-101-64.5"],
      venues: [
        { venue: "prophetx", ticker: "PX-101-64.5", market_id: "101", bid: 0.125, ask: 0.153847, relation: "equivalent",
          used: "bid+ask", reason: "ProphetX voids unless the player is active and takes at least one snap",
          observed_at: "2026-12-04T22:40:11Z" },
      ],
      combine: { outcome: "filled", cross: null, notes: [],
        prophetx: { outcome: "added", base: [null, null], quote: [0.125, 0.153847], cross: null, discarded: [] } },
    };
    render(<VenueCell p={p} />);
    expect(screen.getByText(/ProphetX 12.5¢–15.4¢ \(bid and ask used\)/)).toBeTruthy();
    expect(screen.getByText(/Dec 4, 5:40 PM ET/)).toBeTruthy();
    expect(screen.getByText(/ProphetX added this threshold/)).toBeTruthy();
  });

  it("explains a lost ProphetX conflict", () => {
    const p: LadderPoint = {
      ...base, threshold: 29.5, bid: 0.26, ask: 0.27,
      venues: [
        { venue: "kalshi", ticker: "K", market_id: null, bid: 0.26, ask: 0.27, relation: "base", used: "bid+ask", reason: null,
          observed_at: null },
        { venue: "prophetx", ticker: "PX-103-29.5", market_id: "103", bid: 0.285714, ask: 0.333334, relation: "equivalent",
          used: "none", reason: "bid discarded: persistent conflict", observed_at: null },
      ],
      combine: { outcome: "kalshi_only", cross: null, notes: [],
        prophetx: { outcome: "lost_conflict", base: [0.26, 0.27], quote: [0.285714, 0.333334], discarded: [],
          cross: { side: "prophetx_lower_over_base_upper", base_venue: "kalshi", base_price: 0.27, prophetx_price: 0.285714,
            resolution: { winner: "kalshi", basis: "fallback", side: "prophetx_lower_over_base_upper", kalshi_depth: 467,
              other_depth: null, reason: "persistent conflict", depth_unit: "unknown" } } } },
    };
    render(<VenueCell p={p} />);
    expect(screen.getByText(/ProphetX 28.6¢–33.3¢ \(not used\)/)).toBeTruthy();
    expect(screen.getByText(/ProphetX lost a conflict to Kalshi \(depth not comparable, fresh Kalshi quote kept\)/)).toBeTruthy();
  });
});
