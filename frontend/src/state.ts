// Shared settings live in the URL (so views, reloads and links agree) and
// platform/reception are also remembered in localStorage.
import { useCallback, useEffect, useState } from "react";
import type { Platform, Position, Reception } from "./api";

export type View = "games" | "teams" | "rankings" | "league";

export interface AppState {
  view: View;
  season?: number;
  week?: number;
  platform: Platform;
  reception: Reception;
  position: Position;
  game?: string;
  team?: string;
  side: "both" | "away" | "home";
  subject?: string; // "game_id|subject_id"
  subjectLeague?: string; // "league_key|week": the open player is scored with that league's rules
}

const PLATFORMS: Platform[] = ["espn", "sleeper", "yahoo"];
const RECEPTIONS: Reception[] = ["standard", "half", "ppr"];
const POSITIONS: Position[] = ["All", "QB", "RB", "WR", "TE", "FLEX", "K", "D/ST"];

function stored<T extends string>(key: string, allowed: T[], fallback: T): T {
  try {
    const v = localStorage.getItem(key) as T | null;
    return v && allowed.includes(v) ? v : fallback;
  } catch {
    return fallback;
  }
}

export function parseState(search: string): AppState {
  const q = new URLSearchParams(search);
  const pick = <T extends string>(k: string, allowed: T[], fb: T) => {
    const v = q.get(k) as T | null;
    return v && allowed.includes(v) ? v : fb;
  };
  const num = (k: string) => (q.get(k) ? Number(q.get(k)) : undefined);
  return {
    view: pick<View>("view", ["games", "teams", "rankings", "league"], "games"),
    season: num("season"),
    week: num("week"),
    platform: pick("platform", PLATFORMS, stored("platform", PLATFORMS, "espn")),
    reception: pick("reception", RECEPTIONS, stored("reception", RECEPTIONS, "ppr")),
    position: pick("pos", POSITIONS, "All"),
    game: q.get("game") ?? undefined,
    team: q.get("team") ?? undefined,
    side: pick("side", ["both", "away", "home"], "both"),
    subject: q.get("subject") ?? undefined,
    subjectLeague: q.get("subject") ? q.get("sl") ?? undefined : undefined,
  };
}

export function toSearch(s: AppState): string {
  const q = new URLSearchParams();
  q.set("view", s.view);
  if (s.season) q.set("season", String(s.season));
  if (s.week) q.set("week", String(s.week));
  q.set("platform", s.platform);
  q.set("reception", s.reception);
  if (s.position !== "All") q.set("pos", s.position);
  if (s.game) q.set("game", s.game);
  if (s.team) q.set("team", s.team);
  if (s.side !== "both") q.set("side", s.side);
  if (s.subject) q.set("subject", s.subject);
  if (s.subject && s.subjectLeague) q.set("sl", s.subjectLeague);
  return `?${q}`;
}

export function useAppState(): [AppState, (patch: Partial<AppState>) => void] {
  const [state, setState] = useState<AppState>(() => parseState(window.location.search));
  useEffect(() => {
    const onPop = () => setState(parseState(window.location.search));
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);
  const update = useCallback((patch: Partial<AppState>) => {
    setState((prev) => {
      const next = { ...prev, ...patch };
      try {
        localStorage.setItem("platform", next.platform);
        localStorage.setItem("reception", next.reception);
      } catch {
        /* private mode */
      }
      const search = toSearch(next);
      if (search !== window.location.search) window.history.pushState(null, "", search);
      return next;
    });
  }, []);
  return [state, update];
}

/** Tiny fetch hook: re-runs when the key changes, keeps the last good data. */
export function useFetch<T>(key: string | null, fn: () => Promise<T>): { data?: T; error?: string; loading: boolean } {
  const [res, setRes] = useState<{ data?: T; error?: string; loading: boolean }>({ loading: !!key });
  useEffect(() => {
    if (!key) return;
    let live = true;
    setRes((r) => ({ ...r, loading: true, error: undefined }));
    fn().then(
      (data) => live && setRes({ data, loading: false }),
      (e: Error) => live && setRes((r) => ({ data: r.data, error: e.message, loading: false })),
    );
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return res;
}
