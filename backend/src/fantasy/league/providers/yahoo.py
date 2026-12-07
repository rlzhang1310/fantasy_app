"""Yahoo Fantasy: read-only OAuth 2.0 (https://developer.yahoo.com/fantasysports/guide/).

Server-side configuration (never sent to the browser):

  YAHOO_CLIENT_ID, YAHOO_CLIENT_SECRET   from the Yahoo app (API permissions: Fantasy Sports, Read)
  YAHOO_REDIRECT_URI                     e.g. https://your.host/api/yahoo/callback (Yahoo requires https);
                                         unset -> "oob": Yahoo shows a code the user pastes back

Flow: /api/yahoo/login -> Yahoo consent -> /api/yahoo/callback (or pasted code)
-> tokens stored server-side per browser session -> discover the authorized
user's NFL leagues and the team they own (``is_owned_by_current_login``).
Tokens are refreshed with the refresh token when they expire.

Yahoo's JSON wraps everything in numbered dicts and lists of one-key dicts;
``_find`` / ``_items`` walk that shape. This adapter is fixture-tested only.

Schedule: ``league/{key}/scoreboard;week=N`` lists that week's matchups (with
``is_playoffs`` / ``is_consolation``). Yahoo publishes a playoff matchup only once
both teams are known and does not list byes, so unresolved Yahoo playoff slots
and byes are not shown. Lineups cost one request per team, so by default they are
read only up to the upcoming week; opening a later week fetches its lineups.
"""

from __future__ import annotations

import base64
import os
import re
import time
import urllib.parse
from typing import Any

import httpx

from ..model import Http, ImportedLeague, LeagueTeam, Pairing, ProviderError, Starter, TeamWeek
from ..scoring import CANONICAL, LeagueScoring

AUTH_URL = "https://api.login.yahoo.com/oauth2/request_auth"
TOKEN_URL = "https://api.login.yahoo.com/oauth2/get_token"
API = "https://fantasysports.yahooapis.com/fantasy/v2"
SLOT = {"QB": "QB", "RB": "RB", "WR": "WR", "TE": "TE", "K": "K", "DEF": "DEF", "W/R/T": "FLEX", "W/R": "WRRB_FLEX",
        "W/T": "REC_FLEX", "Q/W/R/T": "SUPER_FLEX", "BN": "BN", "IR": "IR"}
POS = {"QB": "QB", "RB": "RB", "WR": "WR", "TE": "TE", "K": "K", "DEF": "D/ST"}
STAT = {4: "pass_yd", 5: "pass_td", 6: "pass_int", 9: "rush_yd", 10: "rush_td", 11: "rec", 12: "rec_yd", 13: "rec_td",
        15: "st_td", 18: "fum_lost", 19: "fgm_0_19", 20: "fgm_20_29", 21: "fgm_30_39", 22: "fgm_40_49",
        23: "fgm_50p", 24: "fgmiss_0_19", 25: "fgmiss_20_29", 26: "fgmiss_30_39", 27: "fgmiss_40_49",
        28: "fgmiss_50p", 29: "xpm", 30: "xpmiss", 32: "sack", 33: "int", 34: "fum_rec", 35: "def_td", 36: "safe",
        37: "blk_kick", 49: "def_st_td", 1: "pass_att", 2: "pass_cmp", 3: "pass_inc", 8: "rush_att", 78: "rec_tgt",
        17: "fum"}
BONUS_COMP = {4: "pass", 9: "rush", 12: "rec"}


def configured() -> bool:
    return bool(os.environ.get("YAHOO_CLIENT_ID") and os.environ.get("YAHOO_CLIENT_SECRET"))


def redirect_uri() -> str:
    return os.environ.get("YAHOO_REDIRECT_URI") or "oob"


def authorize_url(state: str) -> str:
    q = {"client_id": os.environ["YAHOO_CLIENT_ID"], "redirect_uri": redirect_uri(), "response_type": "code",
         "state": state, "scope": "fspt-r"}
    return f"{AUTH_URL}?{urllib.parse.urlencode(q)}"


def _token_request(data: dict[str, str]) -> dict[str, Any]:
    cid, secret = os.environ["YAHOO_CLIENT_ID"], os.environ["YAHOO_CLIENT_SECRET"]
    auth = base64.b64encode(f"{cid}:{secret}".encode()).decode()
    try:
        resp = httpx.post(TOKEN_URL, data=data, headers={"Authorization": f"Basic {auth}"}, timeout=30)
    except httpx.HTTPError as exc:
        raise ProviderError(f"Yahoo token request failed: {exc}") from exc
    if resp.status_code != 200:
        raise ProviderError(f"Yahoo token request failed ({resp.status_code})", "auth_required")
    tok = resp.json()
    tok["expires_at"] = time.time() + float(tok.get("expires_in", 3600)) - 60
    return tok


def exchange_code(code: str) -> dict[str, Any]:
    return _token_request({"grant_type": "authorization_code", "code": code.strip(), "redirect_uri": redirect_uri()})


def refresh(token: dict[str, Any]) -> dict[str, Any]:
    new = _token_request({"grant_type": "refresh_token", "refresh_token": token["refresh_token"],
                          "redirect_uri": redirect_uri()})
    new.setdefault("refresh_token", token["refresh_token"])
    return new


# -- Yahoo JSON helpers --------------------------------------------------------------------

def _find(obj: Any, key: str) -> Any:
    """First value stored under ``key`` anywhere inside Yahoo's nested lists/dicts."""
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            r = _find(v, key)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find(v, key)
            if r is not None:
                return r
    return None


def _items(container: Any, key: str) -> list[Any]:
    """Yahoo collections: {"0": {key: ...}, "1": {...}, "count": n}."""
    if not isinstance(container, dict):
        return []
    out = []
    for k in sorted((k for k in container if k.isdigit()), key=int):
        v = container[k]
        if isinstance(v, dict) and key in v:
            out.append(v[key])
    return out


def _flat(meta: Any) -> dict[str, Any]:
    """Merge Yahoo's list of one-key dicts (possibly nested one level) into one dict."""
    out: dict[str, Any] = {}
    stack = [meta]
    while stack:
        x = stack.pop()
        if isinstance(x, list):
            stack.extend(reversed(x))
        elif isinstance(x, dict):
            out.update(x)
    return out


class YahooClient:
    def __init__(self, http: Http, token: dict[str, Any]):
        self.http, self.token = http, token

    def get(self, path: str) -> Any:
        return self.http.get(f"{API}/{path}", {"format": "json"},
                             {"Authorization": f"Bearer {self.token.get('access_token', '')}"})


def discover(client: YahooClient) -> list[dict[str, Any]]:
    body = client.get("users;use_login=1/games;game_keys=nfl/leagues")
    out = []
    for lg in _items(_find(body, "leagues") or {}, "league"):
        m = _flat(lg)
        out.append({"league_id": m["league_key"], "name": m.get("name") or m["league_key"],
                    "season": int(m.get("season") or 0), "teams": m.get("num_teams"),
                    "status": "complete" if m.get("is_finished") else "in_season"})
    return out


def _range(name: str) -> tuple[int, int] | None:
    m = re.search(r"(\d+)\s*-\s*(\d+)", name)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.search(r"(\d+)\+", name)
    if m:
        return int(m.group(1)), 9999
    if re.search(r"\b0\b", name):
        return 0, 0
    return None


def scoring_from_yahoo(settings: dict[str, Any]) -> LeagueScoring:
    cats = {}
    for s in _find(settings, "stat_categories").get("stats", []):
        st = s["stat"]
        cats[int(st["stat_id"])] = st.get("name") or st.get("display_name") or ""
    canon: dict[str, float] = {}
    unknown: dict[str, float] = {}
    pa, ya = [], []
    for s in (_find(settings, "stat_modifiers") or {}).get("stats", []):
        st = s["stat"]
        sid, val = int(st["stat_id"]), float(st.get("value") or 0)
        name = cats.get(sid, "")
        if "Points Allowed" in name or name.startswith("Pts Allow"):
            r = _range(name)
            if r:
                pa.append([r[0], r[1] if r[1] != 9999 else 999, val])
                continue
        if "Yards Allowed" in name or name.startswith("Yds Allow"):
            r = _range(name)
            if r:
                ya.append([-999 if r[0] == 0 else r[0], r[1], val])
                continue
        key = STAT.get(sid)
        if key == "fgm_50p":
            canon["fgm_50_59"] = canon["fgm_60p"] = val
        elif key in ("pass_2pt",):
            canon[key] = val
        elif sid == 16:  # two-point conversions (any)
            canon["pass_2pt"] = canon["rush_2pt"] = canon["rec_2pt"] = val
        elif key in CANONICAL:
            canon[key] = val
        elif key:
            unknown[key] = val
        elif val:
            unknown[f"yahoo_stat_{sid}_{name or 'unknown'}"] = val
        for b in st.get("bonuses") or []:
            bb = b.get("bonus") or b
            comp = BONUS_COMP.get(sid)
            if comp:
                canon[f"bonus_{comp}_yd_{int(float(bb['target']))}"] = float(bb["points"])
            else:
                unknown[f"yahoo_bonus_{sid}"] = float(bb["points"])
    if "rec_td" in canon and "st_td" not in canon:
        canon["st_td"] = canon["rec_td"]
    return LeagueScoring(canon, sorted(pa) or None, sorted(ya) or None, unknown, precision=2)


def _team(meta: Any) -> tuple[str, str, bool, str]:
    m = _flat(meta)
    managers = m.get("managers") or []
    mgr = _flat(managers[0]) if managers else {}
    owned = bool(int(m.get("is_owned_by_current_login") or 0)) or bool(int((mgr.get("manager") or {}).get(
        "is_current_login") or 0))
    return m["team_key"], m.get("name") or m["team_key"], owned, (mgr.get("manager") or {}).get("nickname", "")


def _player(p: Any) -> Starter:
    m = _flat(p)
    sel = _flat(m.get("selected_position") or [])
    slot = SLOT.get(sel.get("position") or "BN", "BN")
    pos = POS.get(m.get("primary_position") or (m.get("display_position") or "").split(",")[0], "")
    name = (m.get("name") or {}).get("full") or m.get("player_key")
    team = (m.get("editorial_team_abbr") or "").upper() or None
    pts = (m.get("player_points") or {}).get("total")
    return Starter(slot, m.get("player_key"), name, pos, team, None if pts in (None, "") else float(pts))


def import_league(client: YahooClient, league_key: str, weeks: list[int] | None = None,
                  lineups_through: int | None = None) -> ImportedLeague:
    meta = _flat(_find(client.get(f"league/{league_key}"), "league"))
    settings = client.get(f"league/{league_key}/settings")
    slots = []
    for rp in _find(settings, "roster_positions") or []:
        r = rp.get("roster_position") or rp
        slots += [SLOT.get(r["position"], r["position"])] * int(r.get("count", 1))
    teams, user_team = [], None
    for t in _items(_find(client.get(f"league/{league_key}/teams"), "teams") or {}, "team"):
        key, name, owned, nick = _team(t)
        teams.append(LeagueTeam(key, name, nick))
        if owned:
            user_team = key
    current = int(meta.get("current_week") or 1)
    start = int(meta.get("start_week") or 1)
    end = int(meta.get("end_week") or 17)
    through = current + 1 if lineups_through is None else lineups_through
    out: dict[int, list[TeamWeek]] = {}
    schedule: dict[int, list[Pairing]] = {}
    for wk in weeks or range(start, current + 1):
        try:
            sb = client.get(f"league/{league_key}/scoreboard;week={wk}")
        except ProviderError as exc:
            if exc.kind != "not_found":
                raise
            schedule[wk] = []
            continue
        tw = []
        pairs: list[Pairing] = []
        for i, mu in enumerate(_items(_find(sb, "matchups") or {}, "matchup")):
            keys = [_flat(t)["team_key"] for t in _items(_find(mu, "teams") or {}, "team")]
            playoff = str(_find(mu, "is_playoffs") or "0") == "1"
            consolation = str(_find(mu, "is_consolation") or "0") == "1"
            pairs.append(Pairing("y" + "-".join(sorted(keys)), [wk], (keys + [None, None])[:2],
                                 kind="consolation" if consolation else "playoff" if playoff else "regular",
                                 label="Consolation" if consolation else "Playoffs" if playoff else None, order=i))
            if wk > through:
                continue  # schedule only; lineups are fetched when this week is opened
            for t in _items(_find(mu, "teams") or {}, "team"):
                key = _flat(t)["team_key"]
                total = (_flat(t).get("team_points") or {}).get("total")
                ros = client.get(f"team/{key}/roster;week={wk}/players/stats;type=week;week={wk}")
                entries = [_player(p) for p in _items(_find(ros, "players") or {}, "player")]
                starters = [e for e in entries if e.slot not in ("BN", "IR")]
                need = [s for s in slots if s not in ("BN", "IR")]
                for s in starters:
                    if s.slot in need:
                        need.remove(s.slot)
                starters += [Starter(s, None, "Empty", "", None, 0.0, None, "empty slot") for s in need]
                tw.append(TeamWeek(key, str(i), starters, [e for e in entries if e.slot in ("BN", "IR")],
                                   None if total in (None, "") else float(total)))
        schedule[wk] = pairs
        if tw:
            out[wk] = tw
    return ImportedLeague("yahoo", league_key, int(meta.get("season") or 0), meta.get("name") or league_key, "live",
                          scoring_from_yahoo(settings), slots, teams, out, current, user_team,
                          raw_scoring={"league_key": league_key}, schedule=schedule, season_weeks=(start, end))
