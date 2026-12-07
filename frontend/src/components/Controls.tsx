import type { Platform, Position, Reception } from "../api";

const PLATFORMS: { key: Platform; label: string }[] = [
  { key: "espn", label: "ESPN" },
  { key: "sleeper", label: "Sleeper" },
  { key: "yahoo", label: "Yahoo" },
];
const RECEPTIONS: { key: Reception; label: string }[] = [
  { key: "standard", label: "Standard" },
  { key: "half", label: "Half-PPR" },
  { key: "ppr", label: "PPR" },
];
export const POSITIONS: Position[] = ["All", "QB", "RB", "WR", "TE", "FLEX", "K", "D/ST"];

function Segmented<T extends string>(props: {
  label: string;
  options: { key: T; label: string }[];
  value: T;
  onChange: (v: T) => void;
}) {
  return (
    <div className="segmented" role="radiogroup" aria-label={props.label}>
      {props.options.map((o) => (
        <button
          key={o.key}
          type="button"
          role="radio"
          aria-checked={props.value === o.key}
          className={props.value === o.key ? "on" : ""}
          onClick={() => props.onChange(o.key)}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

export function ScoringControls(props: {
  platform: Platform;
  reception: Reception;
  onChange: (p: { platform?: Platform; reception?: Reception }) => void;
}) {
  return (
    <div className="controls-row">
      <Segmented label="Platform" options={PLATFORMS} value={props.platform} onChange={(platform) => props.onChange({ platform })} />
      <Segmented label="Reception scoring" options={RECEPTIONS} value={props.reception} onChange={(reception) => props.onChange({ reception })} />
    </div>
  );
}

export function PositionFilter(props: { value: Position; onChange: (p: Position) => void }) {
  return (
    <Segmented label="Position" options={POSITIONS.map((p) => ({ key: p, label: p }))} value={props.value} onChange={props.onChange} />
  );
}

export function WeekPicker(props: {
  seasons: number[];
  season?: number;
  weeks: number[];
  week?: number;
  onChange: (p: { season?: number; week?: number }) => void;
}) {
  return (
    <div className="week-picker">
      <label>
        Season{" "}
        <select value={props.season ?? ""} onChange={(e) => props.onChange({ season: Number(e.target.value), week: undefined })}>
          {props.seasons.map((s) => (
            <option key={s} value={s}>
              {s}
            </option>
          ))}
        </select>
      </label>
      <label>
        Week{" "}
        <select value={props.week ?? ""} onChange={(e) => props.onChange({ week: Number(e.target.value) })}>
          {props.weeks.map((w) => (
            <option key={w} value={w}>
              {w}
            </option>
          ))}
        </select>
      </label>
    </div>
  );
}
