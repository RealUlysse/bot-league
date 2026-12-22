"""Viewer web read-only de la ligue.

Sert l'état persisté dans ``league.db`` (aucune écriture). Lancement :

    bot-league serve --league league.db

Pages : classement, semaine, équipe, trades, journal.
"""

from __future__ import annotations

import html
import json
import os
import posixpath
import re
import sqlite3
from datetime import date, datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from .data import (
    PlayerInfo,
    SeasonData,
    connect_ro,
    load_day_games,
    load_historical_availability,
    load_player_info,
    load_season,
    load_totals_until,
    player_totals,
    slice_weeks,
)
from .history import Period, SlotFP, day_period, season_totals, week_dates, week_period
from .models import LeagueState, TeamState
from .rules import draft_rounds, slot_position
from .scoring import goalie_points, skater_points

SKATER_COLUMNS = (
    ("g", "G"),
    ("a", "A"),
    ("ppp", "PPP"),
    ("sog", "SOG"),
    ("hits", "HIT"),
    ("blocks", "BLK"),
)
GOALIE_COLUMNS = (
    ("wins", "W"),
    ("ga", "GA"),
    ("sv", "SV"),
    ("shutouts", "SHO"),
)
FR_DAYS = ("lun", "mar", "mer", "jeu", "ven", "sam", "dim")
POSITION_ORDER = {"C": 0, "LW": 1, "RW": 2, "D": 3, "G": 4, "BN": 5, "IR": 6}


def slot_sort_key(slot_id: str) -> tuple[int, int]:
    position = slot_position(slot_id)
    suffix = slot_id[len(position):]
    index = int(suffix) if suffix.isdigit() else 0
    return (POSITION_ORDER.get(position, 99), index)

CSS = """
:root { color-scheme: light dark; }
body { font-family: system-ui, sans-serif; margin: 0; background: canvas; color: canvastext; }
header { padding: 1rem 2rem; border-bottom: 1px solid color-mix(in srgb, canvastext 20%, transparent); }
header h1 { margin: 0 0 .25rem; font-size: 1.25rem; }
nav a { margin-right: 1rem; }
main { padding: 1rem 2rem 3rem; max-width: 70rem; }
table { border-collapse: collapse; margin: .5rem 0 1.5rem; }
th, td { border: 1px solid color-mix(in srgb, canvastext 25%, transparent); padding: .25rem .7rem; text-align: left; }
th { background: color-mix(in srgb, canvastext 8%, transparent); }
a { color: inherit; }
.muted { opacity: .65; }
.pill { border: 1px solid currentColor; border-radius: 999px; padding: 0 .5rem; font-size: .8rem; }
h2 { margin-top: 2rem; }
.player { display: flex; align-items: center; gap: .55rem; min-width: 14rem; }
.avatar { width: 38px; height: 38px; border-radius: 50%; object-fit: cover;
          background: color-mix(in srgb, canvastext 12%, transparent); }
.pname { font-weight: 600; line-height: 1.2; }
.pmeta, .plast { font-size: .76rem; opacity: .7; line-height: 1.2; }
"""


def _esc(value: Any) -> str:
    return html.escape(str(value))


def _render_page(title: str, body: str, links: dict[str, str] | None = None) -> str:
    links = links or {
        "home": "/",
        "draft": "/draft",
        "managers": "/managers",
        "players": "/players",
        "log": "/log",
    }
    return f"""<!doctype html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)} — Bot League</title>
<style>{CSS}</style></head>
<body>
<header>
  <h1>Bot League</h1>
  <nav>
    <a href="{_esc(links['home'])}">Classement</a>
    <a href="{_esc(links['draft'])}">Draft</a>
    <a href="{_esc(links['managers'])}">Managers</a>
    <a href="{_esc(links['players'])}">Joueurs</a>
    <a href="{_esc(links['log'])}">Journal</a>
  </nav>
</header>
<main>{body}</main>
</body></html>
"""


class Viewer:
    def __init__(
        self,
        league_path: str | Path,
        players: dict[int, PlayerInfo] | None = None,
        data_path: str | Path | None = None,
        bots: dict[str, str] | None = None,
        statuses: dict[int, str] | None = None,
        static: bool = False,
    ):
        self.league_path = Path(league_path)
        self.players = players or {}
        self.data_path = Path(data_path) if data_path else None
        self.bots = bots or {}
        self.statuses = statuses
        self.static = static
        self._page_path = "index.html"
        self._default_team: str | None = None
        self._data: SeasonData | None = None
        self._data_mtime: float | None = None
        self._start_week: int | None = None
        self._prior_stats: dict[str, dict[int, dict[str, float]]] = {}

    # ------------------------------------------------------------------ #
    # URLs (serveur dynamique ou export statique)
    # ------------------------------------------------------------------ #

    def _static_target(self, route: str, params: dict[str, Any]) -> str:
        team = str(params.get("team") or self._default_team_id())
        week = str(params.get("week") or "")
        day = str(params.get("day") or "")
        if route == "/":
            return "index.html"
        if route == "/draft":
            return "draft/index.html"
        if route == "/draft.json":
            return "draft/draft.json"
        if route == "/players":
            return "players/index.html"
        if route == "/trades":
            return "trades/index.html"
        if route == "/log":
            return "log/index.html"
        if route.startswith("/week/"):
            return f"week/{route.split('/')[2]}/index.html"
        if route.startswith("/day/"):
            return f"day/{route.split('/')[2]}/index.html"
        if route.startswith("/team/"):
            return f"team/{route.split('/')[2]}/index.html"
        if route == "/managers":
            if week in ("", "0"):
                return f"managers/{team}/index.html"
            base = f"managers/{team}/week-{week}"
            return f"{base}/{day}/index.html" if day else f"{base}/index.html"
        raise ValueError(f"no static target for {route}")

    def _default_team_id(self) -> str:
        if self._default_team is None:
            state = self.load()
            ids = list(state.standings) or list(state.teams)
            self._default_team = ids[0] if ids else ""
        return self._default_team

    def href(self, route: str, **params: Any) -> str:
        """Lien vers une route ; relatif à la page en cours en mode statique."""
        clean = {key: value for key, value in params.items() if value not in (None, "")}
        if not self.static:
            if not clean:
                return route
            return f"{route}?{urlencode(clean)}"
        target = self._static_target(route, clean)
        base = posixpath.dirname(self._page_path) or "."
        return posixpath.relpath(target, base)

    def _page(self, title: str, body: str) -> str:
        return _render_page(
            title,
            body,
            {
                "home": self.href("/"),
                "draft": self.href("/draft"),
                "managers": self.href("/managers"),
                "players": self.href("/players"),
                "log": self.href("/log"),
            },
        )

    # ------------------------------------------------------------------ #

    def season_data(self, season: str) -> SeasonData | None:
        if self.data_path is None or not self.data_path.exists():
            return None
        mtime = os.path.getmtime(self.data_path)
        if self._data is None or self._data.season != season or mtime != self._data_mtime:
            data = load_season(self.data_path, season)
            if self._start_week is None:
                try:
                    self._start_week = int(_read_meta(self.league_path).get("start_week") or 1)
                except Exception:
                    self._start_week = 1
            if self._start_week > 1:
                slice_weeks(data, self._start_week)
            self._data = data
            self._data_mtime = mtime
        return self._data

    # ------------------------------------------------------------------ #

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(f"file:{self.league_path}?mode=ro", uri=True)

    def load(self) -> LeagueState:
        conn = self._conn()
        try:
            row = conn.execute("SELECT data FROM league WHERE id = 1").fetchone()
        finally:
            conn.close()
        if not row:
            raise RuntimeError(f"no league state in {self.league_path}")
        return LeagueState.model_validate_json(row[0])

    def logs(self, limit: int = 100) -> list[dict[str, Any]]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT ts, week, event, team, status, reason, payload "
                "FROM actions_log ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        finally:
            conn.close()
        return [
            {
                "ts": ts,
                "week": week,
                "event": event,
                "team": team,
                "status": status,
                "reason": reason,
                "payload": json.loads(payload) if payload else {},
            }
            for ts, week, event, team, status, reason, payload in rows
        ]

    # ------------------------------------------------------------------ #

    def name(self, player_id: int | None) -> str:
        if player_id is None:
            return "—"
        info = self.players.get(player_id)
        return info.name if info else str(player_id)

    def _player_link(self, player_id: int | None) -> str:
        return _esc(self.name(player_id))

    def _running_points(self, state: LeagueState, team: TeamState) -> float:
        points = team.week_skater_points
        if team.week_goalie_apps >= state.rules.goalie_min_appearances:
            points += team.week_goalie_points
        return points

    @staticmethod
    def _format_toi(seconds: float, games: int, average: bool) -> str:
        if average and games > 0:
            seconds = seconds / games
        total = int(round(seconds))
        return f"{total // 60}:{total % 60:02d}"

    def _slot_table(
        self,
        period,
        *,
        average: bool,
        season: str,
        day: date | None = None,
    ) -> str:
        pids = [item.player for item in period.slots if item.player is not None]
        games = (
            load_day_games(self.data_path, season, day.isoformat(), pids)
            if day is not None and self.data_path is not None and pids
            else {}
        )
        header = "".join(f"<th>{label}</th>" for _key, label in SKATER_COLUMNS)
        header += "".join(f"<th>{label}</th>" for _key, label in GOALIE_COLUMNS)
        rows = []
        for item in sorted(period.slots, key=lambda slot: slot_sort_key(slot.slot)):
            goalie = item.slot.startswith("G")
            cells = ""
            for key, _label in SKATER_COLUMNS:
                cells += "<td></td>" if goalie else f"<td>{item.stats.get(key, 0):.0f}</td>"
            for key, _label in GOALIE_COLUMNS:
                cells += f"<td>{item.stats.get(key, 0):.0f}</td>" if goalie else "<td></td>"
            toi = self._format_toi(item.toi, item.games, average)
            rows.append(
                f"<tr><td>{_esc(slot_position(item.slot))}</td>"
                f"<td>{self._player_cell(item.player, games.get(item.player))}</td>"
                f"<td>{item.games}</td><td>{item.fp:.1f}</td>{cells}<td>{toi}</td></tr>"
            )
        if not rows:
            return '<p class="muted">lineup indisponible</p>'
        return (
            "<table><tr><th>Pos.</th><th>Joueur</th><th>GP</th><th>FP</th>"
            f"{header}<th>TOI</th></tr>{''.join(rows)}</table>"
        )

    def _manager_day_selector(self, team_id: str, week: int, day, days) -> str:
        total_url = self.href("/managers", team=team_id, week=week)
        total_style = ' style="font-weight:bold"' if day is None else ""
        links = [f'<a href="{_esc(total_url)}"{total_style}>Total</a>']
        for current in days:
            style = ' style="font-weight:bold"' if day == current else ""
            day_url = self.href(
                "/managers", team=team_id, week=week, day=current.isoformat()
            )
            links.append(
                f'<a href="{_esc(day_url)}"{style}>{FR_DAYS[current.weekday()]} {current.day}</a>'
            )
        return "<p>Jour : " + " · ".join(links) + "</p>"

    def _season_period(self, state, data, team, until) -> Period:
        period = Period()
        for slot, player_id in sorted(team.lineup.items(), key=lambda kv: slot_sort_key(kv[0])):
            info = self.players.get(player_id)
            goalie = info.kind == "goalie" if info else slot.startswith("G")
            totals = season_totals(data, player_id, "goalie" if goalie else "skater", until)
            fp = (
                goalie_points(totals, state.rules.scoring)
                if goalie
                else skater_points(totals, state.rules.scoring)
            )
            period.slots.append(
                SlotFP(
                    slot=slot,
                    player=player_id,
                    fp=fp,
                    stats=totals,
                    toi=float(totals.get("toi", 0.0)),
                    games=int(totals.get("games", 0)),
                )
            )
            if goalie:
                period.goalie += fp
                period.apps += int(totals.get("games", 0))
            else:
                period.skater += fp
        period.score = period.skater + period.goalie
        return period

    def lineups(self, season: str) -> dict[tuple[int, str], dict[str, int]]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT week, team, slot, player FROM lineups WHERE season = ?", (season,)
            ).fetchall()
        except sqlite3.OperationalError:
            rows = []
        finally:
            conn.close()
        out: dict[tuple[int, str], dict[str, int]] = {}
        for week, team, slot, player in rows:
            out.setdefault((int(week), team), {})[slot] = player
        return out

    def draft_events(self) -> list[dict[str, Any]]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT id, ts, kind, payload FROM draft_events ORDER BY id"
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        finally:
            conn.close()
        events: list[dict[str, Any]] = []
        for event_id, ts, kind, payload in rows:
            try:
                item = json.loads(payload or "{}")
            except (TypeError, ValueError):
                item = {}
            item.update({"event": kind, "ts": ts, "id": event_id})
            events.append(item)
        return events

    def _prior_totals(self, season: str) -> dict[int, dict[str, float]]:
        """Totaux de la saison précédente (stats « de l'an passé »)."""
        if season in self._prior_stats:
            return self._prior_stats[season]
        out: dict[int, dict[str, float]] = {}
        if self.data_path is not None and self.data_path.exists():
            year = int(str(season).split("-")[0])
            prior = f"{year - 1}-{str(year)[-2:]}"
            try:
                conn = connect_ro(self.data_path)
                try:
                    out = player_totals(conn, prior)
                finally:
                    conn.close()
            except Exception:  # pragma: no cover - base absente ou illisible
                out = {}
        self._prior_stats[season] = out
        return out

    def _player_positions(self, player_id: int | None) -> list[str]:
        if player_id is None:
            return []
        info = self.players.get(player_id)
        if info is None or not info.positions:
            return []
        return sorted(info.positions, key=lambda p: POSITION_ORDER.get(p, 99))

    @staticmethod
    def _prior_fp(stats: dict[str, Any], scoring: dict[str, float]) -> float:
        kind = stats.get("kind")
        if kind == "goalie":
            return (
                float(stats.get("wins") or 0) * float(scoring.get("W", 0))
                + float(stats.get("ga") or 0) * float(scoring.get("GA", 0))
                + float(stats.get("sv") or 0) * float(scoring.get("SV", 0))
                + float(stats.get("shutouts") or 0) * float(scoring.get("SHO", 0))
            )
        return (
            float(stats.get("g") or 0) * float(scoring.get("G", 0))
            + float(stats.get("a") or 0) * float(scoring.get("A", 0))
            + float(stats.get("ppp") or 0) * float(scoring.get("PPP", 0))
            + float(stats.get("sog") or 0) * float(scoring.get("SOG", 0))
            + float(stats.get("hits") or 0) * float(scoring.get("HIT", 0))
            + float(stats.get("blocks") or 0) * float(scoring.get("BLK", 0))
        )

    def draft_json(self) -> dict[str, Any]:
        """Tout ce qu'il faut pour la page /draft : état, ordre, picks."""
        state = self.load()
        events = self.draft_events()
        prior = self._prior_totals(state.season)
        scoring = state.rules.scoring
        picks = [event for event in events if event.get("event") == "pick"]
        clocks = [event for event in events if event.get("event") == "on_the_clock"]
        started = next(
            (event for event in events if event.get("event") == "draft_start"), None
        )
        order = state.draft_order or (started.get("order") if started else []) or []
        on_clock = None
        if clocks and (not picks or clocks[-1]["id"] > picks[-1]["id"]):
            on_clock = clocks[-1]
        rounds = draft_rounds(state.rules.roster)
        total = rounds * len(state.teams)
        enriched_picks = []
        for pick in picks:
            player_id = pick.get("player")
            stats = prior.get(int(player_id)) if player_id is not None else None
            enriched = dict(pick)
            enriched["positions"] = self._player_positions(player_id)
            enriched["prior"] = (
                {**stats, "fp": round(self._prior_fp(stats, scoring), 1)}
                if stats
                else None
            )
            enriched_picks.append(enriched)
        rosters = {
            team_id: {
                "name": team.name,
                "players": [
                    {
                        "id": slot.player,
                        "name": self.name(slot.player),
                        "positions": self._player_positions(slot.player),
                    }
                    for slot in team.roster
                    if slot.player is not None
                ],
            }
            for team_id, team in state.teams.items()
        }
        return {
            "season": state.season,
            "prior_season": (
                f"{int(str(state.season).split('-')[0]) - 1}-"
                f"{str(int(str(state.season).split('-')[0]))[-2:]}"
            ),
            "phase": state.phase,
            "order": order,
            "rounds": rounds,
            "pick": len(picks),
            "total": total,
            "on_clock": on_clock,
            "turn_timeout_s": state.rules.turn_timeout_s,
            "now": datetime.now(timezone.utc).isoformat(),
            "picks": enriched_picks,
            "rosters": rosters,
            "teams": {team_id: team.name for team_id, team in state.teams.items()},
        }

    def draft_page(self) -> str:
        body = """
<style>
#draft-clock { font-size: 1.1rem; }
#pick-list td.auto { color: #c66; }
#draft-rosters { display: grid; grid-template-columns: repeat(auto-fit, minmax(17.5rem, 1fr)); gap: 1rem; }
#draft-rosters .team { border: 1px solid color-mix(in srgb, canvastext 20%, transparent); padding: .5rem .8rem; border-radius: .4rem; }
#draft-rosters h3 { margin: .2rem 0 .4rem; font-size: 1rem; }
#draft-rosters ul { margin: 0; padding-left: 0; font-size: .9rem; list-style: none; }
#draft-rosters li { display: grid; grid-template-columns: 26px 4.9rem minmax(0, 1fr);
  align-items: center; column-gap: .5rem; margin: .15rem 0; }
#draft-rosters .avatar { width: 26px; height: 26px; }
#draft-rosters .rpos { min-width: 0; white-space: nowrap; opacity: .65; font-size: .78rem; }
#draft-rosters li span:last-child { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.on-clock { font-weight: 700; }
</style>
<p class="muted" id="draft-status">Chargement…</p>
<p id="draft-clock"></p>
<div id="draft-picks"></div>
<h2>Rosters en construction</h2>
<div id="draft-rosters"></div>
<script>
const ORDER = [];
let offset = 0;
function esc(v) { return String(v ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c])); }
function fmtClock(sec) {
  const s = Math.max(0, Math.ceil(sec));
  return Math.floor(s/60) + ":" + String(s%60).padStart(2, "0");
}
function renderClock(data) {
  const el = document.getElementById("draft-clock");
  const oc = data.on_clock;
  if (!oc) { el.textContent = ""; return; }
  const serverNow = Date.parse(data.now);
  const at = Date.parse(oc.ts);
  const elapsed = (serverNow - at) / 1000 + offset;
  const remaining = data.turn_timeout_s - elapsed;
  const team = data.teams[oc.team] || oc.team;
  el.innerHTML = "Ronde " + oc.round + " · pick " + oc.pick + "/" + data.total +
    " · <span class='on-clock'>" + esc(team) + "</span> au choix — " +
    fmtClock(remaining) + " restantes";
}
function render(data) {
  const status = document.getElementById("draft-status");
  if (data.phase === "preseason" && data.pick === 0) {
    status.textContent = "Le draft n'a pas encore commencé (" + data.total + " picks, " + Object.keys(data.teams).length + " équipes).";
  } else if (data.phase === "draft") {
    status.textContent = "Draft en cours — " + data.pick + " / " + data.total + " picks.";
  } else {
    status.textContent = "Draft terminé — " + data.pick + " / " + data.total + " picks.";
  }
  renderClock(data);
  const rows = data.picks.map(p => {
    const pos = (p.positions || []).join("/");
    const s = p.prior;
    let stats = "—";
    if (s) {
      if (s.kind === "goalie") {
        stats = "MJ " + s.gp + " · W " + s.wins + " · GA " + s.ga + " · SV " + s.sv + " · BL " + s.shutouts;
      } else {
        stats = "MJ " + s.gp + " · B " + s.g + " · P " + s.a + " · PPP " + s.ppp +
                " · T " + s.sog + " · HIT " + s.hits + " · BLK " + s.blocks;
      }
      stats += " · FP " + s.fp;
    }
    const photo = p.player != null
      ? "<img class='avatar' loading='lazy' alt='' src='https://assets.nhle.com/mugs/nhl/latest/" + p.player + ".png' onerror=this.remove()>"
      : "";
    const auto = p.auto ? " <span class='pill'>auto</span>" : "";
    return "<tr><td>" + p.round + "</td><td>" + p.pick + "</td><td>" + esc(data.teams[p.team] || p.team) +
      "</td><td><div class='player'>" + photo + "<div class='pinfo'><div class='pname'>" +
      esc(p.name || p.player) + auto + "</div><div class='pmeta'>" + esc(pos) + "</div></div></div></td>" +
      "<td>" + esc(stats) + "</td></tr>";
  }).join("");
  document.getElementById("draft-picks").innerHTML =
    "<table><tr><th>R</th><th>#</th><th>Équipe</th><th>Joueur</th><th>Stats " +
    esc(data.prior_season || "") + "</th></tr>" + rows + "</table>";
  const rosters = data.order.length ? data.order : Object.keys(data.teams);
  document.getElementById("draft-rosters").innerHTML = rosters.map(id => {
    const r = data.rosters[id] || {name: id, players: []};
    return "<div class='team'><h3>" + esc(r.name) + "</h3><ul>" +
      r.players.map(p =>
        "<li><img class='avatar' loading='lazy' alt='' src='https://assets.nhle.com/mugs/nhl/latest/" +
        p.id + ".png' onerror=this.remove()>" +
        "<span class='rpos'>" + esc((p.positions || []).join("/")) + "</span>" +
        "<span>" + esc(p.name) + "</span></li>").join("") +
      "</ul></div>";
  }).join("");
}
async function refresh() {
  try {
    const response = await fetch("/draft.json", {cache: "no-store"});
    if (!response.ok) return;
    const data = await response.json();
    offset = (Date.parse(data.now) - Date.now()) / 1000;
    render(data);
    window._draftData = data;
  } catch (err) { /* on réessaie au prochain tick */ }
}
setInterval(() => {
  const data = window._draftData;
  if (data && data.on_clock) {
    const serverNow = Date.parse(data.now);
    renderClock(data);
  }
}, 250);
setInterval(refresh, 1500);
refresh();
</script>
"""
        body = body.replace(
            'fetch("/draft.json"', f'fetch("{self.href("/draft.json")}"'
        )
        return self._page("Draft", body)

    def _weeks_played(self, state: LeagueState) -> int:
        per_week = max(1, len(state.teams) // 2)
        return len(state.week_results) // per_week

    # ------------------------------------------------------------------ #
    # Pages
    # ------------------------------------------------------------------ #

    def _moves_for_day(self, state: LeagueState, day: str) -> list[dict[str, Any]]:
        """Moves (pickups, drops, IR, trades) enregistrés pour une journée."""
        moves: list[dict[str, Any]] = []
        for item in self.logs(1000):
            if item.get("event") != "turn":
                continue
            payload = item.get("payload") or {}
            if str(payload.get("day") or "") != day:
                continue
            action = payload.get("action") or {}
            moves.append(
                {
                    "team": item.get("team"),
                    "round": payload.get("round"),
                    "text": self._describe_action(action),
                    "status": self._status_label(item),
                    "status_raw": item.get("status"),
                    "kind": action.get("type"),
                }
            )
        moves.sort(key=lambda move: (move.get("round") or 0, move.get("team") or ""))
        return moves

    def home(self) -> str:
        state = self.load()
        weeks = self._weeks_played(state)
        week = weeks if state.phase == "final" else state.week
        rows = []
        for rank, team_id in enumerate(state.standings, start=1):
            team = state.teams[team_id]
            w, l, t = team.record
            team_url = _esc(self.href("/managers", team=team_id))
            rows.append(
                f"<tr><td>{rank}</td>"
                f"<td><a href=\"{team_url}\">{_esc(team.name)}</a></td>"
                f"<td>{w}-{l}-{t}</td>"
                f"<td>{team.points_for:.1f}</td>"
                f"<td>{self._running_points(state, team):.1f}</td></tr>"
            )

        matchups = []
        for team_a, team_b in state.matchups:
            a, b = state.teams[team_a], state.teams[team_b]
            url_a = _esc(self.href("/managers", team=team_a, week=week))
            url_b = _esc(self.href("/managers", team=team_b, week=week))
            matchups.append(
                f"<tr><td><a href=\"{url_a}\">{_esc(a.name)}</a></td>"
                f"<td>{self._running_points(state, a):.1f}</td>"
                f"<td><a href=\"{url_b}\">{_esc(b.name)}</a></td>"
                f"<td>{self._running_points(state, b):.1f}</td></tr>"
            )

        body = f"""
<p class="muted">Saison {_esc(state.season)} · phase <span class="pill">{_esc(state.phase)}</span>
 · semaine {week} · date {_esc(state.current_date or '—')}</p>
<h2>Classement des managers</h2>
<table><tr><th>#</th><th>Équipe</th><th>V-D-N</th><th>Points pour</th><th>Semaine en cours</th></tr>
{''.join(rows)}</table>
<h2>Matchups — semaine {week}</h2>
<table><tr><th>Équipe A</th><th>FP</th><th>Équipe B</th><th>FP</th></tr>
{''.join(matchups) or '<tr><td colspan="4" class="muted">aucun matchup</td></tr>'}</table>
"""
        if state.current_date:
            moves = self._moves_for_day(state, state.current_date.isoformat())
            if moves:
                rows_moves = "".join(
                    f"<tr><td>{_esc(self._team_name(state, m['team']))}</td>"
                    f"<td>{_esc(m['text'])}</td>"
                    f"<td>{_esc(m['status'])}</td></tr>"
                    for m in moves
                )
                body += (
                    f"<h2>Mouvements du jour — {_esc(state.current_date)}</h2>"
                    "<table><tr><th>Équipe</th><th>Move</th><th>Statut</th></tr>"
                    f"{rows_moves}</table>"
                )
            else:
                body += (
                    f"<h2>Mouvements du jour — {_esc(state.current_date)}</h2>"
                    '<p class="muted">aucun move aujourd\'hui.</p>'
                )
        links = " ".join(
            f'<a href="{_esc(self.href(f"/week/{w}"))}">{w}</a>'
            for w in range(1, weeks + 1)
        )
        body += f"<h2>Historique</h2><p>Semaines : {links}</p>"
        if state.current_date:
            day_url = _esc(self.href(f"/day/{state.current_date}"))
            body += f'<p><a href="{day_url}">Voir le jour {state.current_date}</a></p>'
        return self._page("Classement", body)

    def players_page(self) -> str:
        state = self.load()
        if self.data_path is None:
            return self._page("Joueurs", '<p class="muted">données indisponibles</p>')
        until = state.current_date or date.max
        until_iso = until.isoformat()
        scoring = state.rules.scoring
        totals = load_totals_until(self.data_path, state.season, until_iso)

        owner: dict[int, str] = {}
        for team in state.teams.values():
            for slot in team.roster:
                if slot.player is not None:
                    owner[slot.player] = team.name

        entries = []
        for player_id, info in self.players.items():
            stats = totals.get(player_id) or {}
            if not stats and player_id not in owner:
                continue
            goalie = info.kind == "goalie"
            fp = goalie_points(stats, scoring) if goalie else skater_points(stats, scoring)
            entries.append((fp, player_id, info, stats, owner.get(player_id, ""), goalie))
        entries.sort(key=lambda entry: entry[0], reverse=True)

        header = (
            "<tr><th>Joueur</th><th>Propriétaire</th><th>GP</th>"
            + "".join(f"<th>{label}</th>" for _key, label in SKATER_COLUMNS)
            + "".join(f"<th>{label}</th>" for _key, label in GOALIE_COLUMNS)
            + "<th>TOI</th><th>FP</th></tr>"
        )
        rows = []
        for fp, player_id, info, stats, owner_name, goalie in entries:
            cells = ""
            for key, _label in SKATER_COLUMNS:
                cells += "<td></td>" if goalie else f"<td>{stats.get(key, 0):.0f}</td>"
            for key, _label in GOALIE_COLUMNS:
                cells += f"<td>{stats.get(key, 0):.0f}</td>" if goalie else "<td></td>"
            games = int(stats.get("games", 0))
            toi = self._format_toi(stats.get("toi", 0.0), games, True)
            rows.append(
                f'<tr data-name="{_esc(info.name.lower())}">'
                f"<td>{self._player_cell(player_id)}</td>"
                f"<td>{_esc(owner_name or 'FA')}</td>"
                f"<td>{games}</td>{cells}<td>{toi}</td><td>{fp:.1f}</td></tr>"
            )

        script = """
<script>
const q = document.getElementById('q');
q.addEventListener('input', () => {
  const needle = q.value.toLowerCase();
  for (const row of document.querySelectorAll('#players tbody tr')) {
    row.style.display = row.dataset.name.includes(needle) ? '' : 'none';
  }
});
</script>
"""
        body = (
            f"<h2>Joueurs ({len(entries)})</h2>"
            '<p><input id="q" placeholder="Filtrer un joueur..." '
            'style="padding:.4rem;width:20rem"></p>'
            f'<table id="players"><thead>{header}</thead>'
            f"<tbody>{''.join(rows)}</tbody></table>"
            + script
        )
        return self._page("Joueurs", body)

    def managers(
        self,
        team_id: str | None = None,
        week: str | None = None,
        day: str | None = None,
    ) -> str:
        state = self.load()
        data = self.season_data(state.season)
        lineups = self.lineups(state.season)
        team_ids = list(state.standings) or list(state.teams)
        if team_id not in state.teams:
            team_id = team_ids[0]
        team = state.teams[team_id]
        weeks = len(data.weeks) if data is not None else self._weeks_played(state)

        try:
            selected_week = int(week) if week not in (None, "", "0") else None
        except (TypeError, ValueError):
            selected_week = None
        if selected_week is not None and not 1 <= selected_week <= weeks:
            selected_week = None

        selected_day = None
        if selected_week and data is not None and day:
            try:
                candidate = date.fromisoformat(day)
            except ValueError:
                candidate = None
            if candidate is not None and candidate in week_dates(data, selected_week - 1):
                selected_day = candidate

        team_options = "".join(
            f'<option value="{_esc(self.href("/managers", team=tid))}"'
            f'{" selected" if tid == team_id else ""}>'
            f"{_esc(state.teams[tid].name)}</option>"
            for tid in team_ids
        )
        season_url = _esc(self.href("/managers", team=team_id))
        week_options = (
            f'<option value="{season_url}"'
            f'{" selected" if selected_week is None else ""}>Saison (total)</option>'
            + "".join(
                f'<option value="{_esc(self.href("/managers", team=team_id, week=index))}"'
                f'{" selected" if selected_week == index else ""}>Semaine {index}</option>'
                for index in range(1, weeks + 1)
            )
        )
        selects = (
            '<p><label>Manager '
            '<select onchange="location.href=this.value">'
            f"{team_options}</select></label> "
            '<label>Période '
            '<select onchange="location.href=this.value">'
            f"{week_options}</select></label></p>"
        )

        until = state.current_date or date.max
        w, l, t = team.record
        period_label = ""
        content = ""

        if selected_week is None:
            heading = f"Saison {state.season}"
            if data is None or not team.lineup:
                content = '<p class="muted">lineup actif indisponible</p>'
            else:
                period = self._season_period(state, data, team, until)
                content = (
                    "<h3>Roster actif — totaux de la saison</h3>"
                    + self._slot_table(period, average=True, season=state.season)
                    + f"<p><strong>Total : {period.score:.1f} FP</strong></p>"
                )
        else:
            heading = f"Semaine {selected_week}"
            days = week_dates(data, selected_week - 1) if data is not None else []
            if days:
                period_label = f'<p class="muted">{days[0]} → {days[-1]}</p>'
            lineup = lineups.get((selected_week, team_id), {})
            if data is None or not lineup:
                content = '<p class="muted">lineup indisponible pour cette semaine</p>'
            else:
                if selected_day is not None:
                    period = day_period(data, state.rules.scoring, lineup, selected_day)
                    content = (
                        self._slot_table(
                            period,
                            average=False,
                            season=state.season,
                            day=selected_day,
                        )
                        + f"<p><strong>Total du jour : {period.score:.1f} FP</strong></p>"
                    )
                else:
                    period = week_period(
                        data,
                        state.rules.scoring,
                        lineup,
                        selected_week - 1,
                        state.rules.goalie_min_appearances,
                    )
                    content = (
                        self._slot_table(
                            period,
                            average=True,
                            season=state.season,
                        )
                        + f"<p><strong>Total de la semaine : {period.score:.1f} FP</strong></p>"
                    )
                    result = next(
                        (
                            r
                            for r in state.week_results
                            if r["week"] == selected_week and team_id in (r["team_a"], r["team_b"])
                        ),
                        None,
                    )
                    if result is not None:
                        opponent = (
                            result["team_b"] if result["team_a"] == team_id else result["team_a"]
                        )
                        team_fp = (
                            result["fp_a"] if result["team_a"] == team_id else result["fp_b"]
                        )
                        opponent_fp = (
                            result["fp_b"] if result["team_a"] == team_id else result["fp_a"]
                        )
                        content = (
                            f"<p>Matchup : {_esc(team.name)} {team_fp:.1f} — "
                            f"{opponent_fp:.1f} {_esc(state.teams[opponent].name)}</p>"
                            + content
                        )
                content = (
                    self._manager_day_selector(team_id, selected_week, selected_day, days)
                    + content
                )

        body = f"""
<h2>{_esc(team.name)} — {_esc(heading)}</h2>
<p class="muted">{w}-{l}-{t} · {team.points_for:.1f} points pour la saison</p>
{selects}
{period_label}
{content}
"""
        return self._page(team.name, body)

    def week(self, number: int) -> str:
        state = self.load()
        data = self.season_data(state.season)
        results = [r for r in state.week_results if r["week"] == number]
        rows = "".join(
            f"<tr><td><a href=\""
            f"{_esc(self.href('/managers', team=r['team_a'], week=number))}\">"
            f"{_esc(state.teams[r['team_a']].name)}</a></td>"
            f"<td>{r['fp_a']:.1f}</td>"
            f"<td><a href=\""
            f"{_esc(self.href('/managers', team=r['team_b'], week=number))}\">"
            f"{_esc(state.teams[r['team_b']].name)}</a></td>"
            f"<td>{r['fp_b']:.1f}</td></tr>"
            for r in results
        )

        period_label = ""
        if data is not None and 0 <= number - 1 < len(data.weeks):
            days = week_dates(data, number - 1)
            period_label = f"<p class=\"muted\">{days[0]} → {days[-1]}</p>"

        navigation = []
        if number > 1:
            navigation.append(
                f'<a href="{_esc(self.href(f"/week/{number - 1}"))}">'
                f"← semaine {number - 1}</a>"
            )
        if data is not None and number < len(data.weeks):
            navigation.append(
                f'<a href="{_esc(self.href(f"/week/{number + 1}"))}">'
                f"semaine {number + 1} →</a>"
            )

        body = f"<h2>Semaine {number}</h2>{period_label}"
        body += "<p>" + " · ".join(navigation) + "</p>" if navigation else ""
        if rows:
            body += (
                "<table><tr><th>Équipe A</th><th>FP</th><th>Équipe B</th><th>FP</th></tr>"
                f"{rows}</table>"
            )
        else:
            body += "<p class=\"muted\">Semaine non jouée.</p>"
        return self._page(f"Semaine {number}", body)

    def day(self, value: str) -> str:
        state = self.load()
        data = self.season_data(state.season)
        if data is None or not data.weeks:
            raise RuntimeError("données de saison indisponibles")
        day = date.fromisoformat(value)
        week = 1
        for index, (start, end) in enumerate(data.weeks, start=1):
            if start <= day <= end:
                week = index
                break
        lineups = self.lineups(state.season)

        blocks = []
        for team_id, team in state.teams.items():
            lineup = lineups.get((week, team_id), {})
            period = day_period(data, state.rules.scoring, lineup, day)
            blocks.append(
                f"<h3><a href=\""
                f"{_esc(self.href('/managers', team=team_id, week=week, day=str(day)))}\">"
                f"{_esc(team.name)}</a> — {period.score:.1f} FP</h3>"
                + self._slot_table(
                    period, average=False, season=state.season, day=day
                )
            )
        body = f"<h2>{day}</h2><p class=\"muted\">semaine {week}</p>" + "".join(blocks)
        return self._page(str(day), body)

    def team(self, team_id: str) -> str:
        state = self.load()
        team = state.teams.get(team_id)
        if team is None:
            raise KeyError(team_id)
        data = self.season_data(state.season)
        w, l, t = team.record
        roster = self._roster_table(
            state,
            data,
            sorted(
                (s for s in team.roster if s.player is not None),
                key=lambda s: slot_sort_key(s.slot),
            ),
        )
        lineup = "".join(
            f"<tr><td>{_esc(slot_position(slot))}</td><td>{self._player_link(player_id)}</td></tr>"
            for slot, player_id in sorted(team.lineup.items(), key=lambda kv: slot_sort_key(kv[0]))
        )
        pending = "".join(
            f"<tr><td>in</td><td>{self._player_link(pid)}</td></tr>" for pid in team.pending_in
        ) + "".join(
            f"<tr><td>out</td><td>{self._player_link(pid)}</td></tr>" for pid in team.pending_out
        )
        body = f"""
<h2>{_esc(team.name)}</h2>
<p class="muted">{w}-{l}-{t} · {team.points_for:.1f} points pour</p>
<p class="muted">Bot : {_esc(self.bots.get(team_id, '—'))}</p>
<h3>Lineup figé</h3>
<table><tr><th>Pos.</th><th>Joueur</th></tr>
{lineup or '<tr><td colspan="2" class="muted">non figé</td></tr>'}</table>
<h3>Roster — statistiques au {state.current_date or '—'}</h3>
{roster}
<h3>En attente</h3>
<table><tr><th>Sens</th><th>Joueur</th></tr>
{pending or '<tr><td colspan="2" class="muted">rien</td></tr>'}</table>
"""
        return self._page(team.name, body)

    def _roster_table(self, state, data, slots) -> str:
        header = (
            "<tr><th>Pos.</th><th>Joueur</th><th>GP</th>"
            + "".join(f"<th>{label}</th>" for _key, label in SKATER_COLUMNS)
            + "".join(f"<th>{label}</th>" for _key, label in GOALIE_COLUMNS)
            + "<th>TOI</th><th>FP</th></tr>"
        )
        until = state.current_date or date.max
        pids = [slot.player for slot in slots if slot.player is not None]
        rows = []
        for slot in slots:
            player_id = slot.player
            if player_id is None:
                continue
            info = self.players.get(player_id)
            goalie = info.kind == "goalie" if info else slot.slot.startswith("G")
            if info and info.positions:
                positions = "/".join(
                    sorted(info.positions, key=lambda p: POSITION_ORDER.get(p, 99))
                )
            else:
                positions = slot_position(slot.slot)
            totals = (
                season_totals(data, player_id, "goalie" if goalie else "skater", until)
                if data is not None
                else {}
            )
            fp = (
                goalie_points(totals, state.rules.scoring)
                if goalie
                else skater_points(totals, state.rules.scoring)
            )
            games = int(totals.get("games", 0))
            toi = self._format_toi(totals.get("toi", 0.0), games, True)
            cells = ""
            for key, _label in SKATER_COLUMNS:
                cells += "<td></td>" if goalie else f"<td>{totals.get(key, 0):.0f}</td>"
            for key, _label in GOALIE_COLUMNS:
                cells += f"<td>{totals.get(key, 0):.0f}</td>" if goalie else "<td></td>"
            rows.append(
                f"<tr><td>{_esc(positions)}</td>"
                f"<td>{self._player_cell(player_id)}</td>"
                f"<td>{games}</td>{cells}<td>{toi}</td><td>{fp:.1f}</td></tr>"
            )
        if not rows:
            return '<p class="muted">roster vide</p>'
        return "<table>" + header + "".join(rows) + "</table>"

    def _player_cell(self, player_id: int, game: dict[str, Any] | None = None) -> str:
        info = self.players.get(player_id)
        name = info.name if info else str(player_id)
        team = (info.team or "") if info else ""
        positions = (
            "/".join(sorted(info.positions, key=lambda p: POSITION_ORDER.get(p, 99)))
            if info and info.positions
            else ""
        )
        meta = " - ".join(part for part in (team, positions) if part)
        label = self._last_game_label(game)
        plast = f'<div class="plast">{_esc(label)}</div>' if label else ""
        badge = ""
        if info is not None:
            if self.statuses is not None:
                status = self.statuses.get(player_id, "ok")
                title = None
            else:
                status = info.status
                title = info.note or info.expected_return
            status_label = {
                "ir": "IR",
                "dtd": "DTD",
                "injured": "OUT",
                "suspended": "SUSP",
            }.get(status, "")
            if status_label:
                title_attr = f' title="{_esc(title)}"' if title else ""
                badge = f' <span class="pill"{title_attr}>{status_label}</span>'
        return (
            '<div class="player">'
            f'<img class="avatar" loading="lazy" alt="" '
            f'onerror="this.style.display=\'none\'" '
            f'src="https://assets.nhle.com/mugs/nhl/latest/{player_id}.png">'
            '<div class="pinfo">'
            f'<div class="pname">{_esc(name)}{badge}</div>'
            f'<div class="pmeta">{_esc(meta)}</div>'
            f"{plast}"
            "</div></div>"
        )

    @staticmethod
    def _last_game_label(game: dict[str, Any] | None) -> str:
        if not game:
            return ""
        score = str(game.get("score") or "")
        match = re.match(r"\((\d+)-(\d+)\)", score)
        if match:
            team_goals, opponent_goals = int(match.group(1)), int(match.group(2))
            result = "W" if team_goals > opponent_goals else "L" if team_goals < opponent_goals else "T"
            score_label = f"{team_goals}-{opponent_goals}"
        else:
            result = ""
            score_label = score.strip("()")
        location = "vs" if game.get("home") else "@"
        opponent = game.get("opponent") or ""
        return ", ".join(
            part for part in (result, f"{score_label} {location} {opponent}".strip()) if part
        )

    def trades(self) -> str:
        state = self.load()
        rows = []
        for trade in state.trades:
            give = ", ".join(self.name(pid) for pid in trade.give)
            if trade.drop_frm:
                give += " (drop " + ", ".join(self.name(pid) for pid in trade.drop_frm) + ")"
            if trade.kind == "drop":
                rows.append(
                    f"<tr><td>W{trade.created_week}</td><td>{_esc(trade.frm)}</td>"
                    f"<td>{_esc(give)}</td><td>drop</td><td>—</td>"
                    f"<td>{_esc(trade.status.value)}</td></tr>"
                )
                continue
            get = ", ".join(self.name(pid) for pid in trade.get)
            if trade.drop_to:
                get += " (drop " + ", ".join(self.name(pid) for pid in trade.drop_to) + ")"
            rows.append(
                f"<tr><td>W{trade.created_week}</td><td>{_esc(trade.frm)}</td>"
                f"<td>{_esc(give)}</td><td>{_esc(trade.to)}</td><td>{_esc(get)}</td>"
                f"<td>{_esc(trade.status.value)}</td></tr>"
            )
        empty = '<tr><td colspan="6" class="muted">aucun</td></tr>'
        body = (
            "<h2>Trades</h2><table><tr><th>Sem.</th><th>De</th><th>Donne</th>"
            "<th>À</th><th>Reçoit</th><th>Statut</th></tr>"
            f"{''.join(rows) or empty}</table>"
        )
        return self._page("Trades", body)

    def log(self) -> str:
        state = self.load()
        trades = {trade.id: trade for trade in state.trades}
        rows = "".join(
            f"<tr><td>{_esc(self._short_ts(item['ts']))}</td><td>{_esc(item['week'])}</td>"
            f"<td>{_esc(item['event'])}</td><td>{_esc(self._team_name(state, item['team']))}</td>"
            f"<td>{_esc(self._status_label(item))}</td>"
            f"<td>{_esc(self._describe(item, trades, state))}</td></tr>"
            for item in self.logs(300)
        )
        body = (
            f'<p><a href="{_esc(self.href("/trades"))}">Historique des trades</a></p>'
            "<h2>Journal</h2><table><tr><th>Horodatage</th><th>Sem.</th><th>Événement</th>"
            f"<th>Équipe</th><th>Statut</th><th>Détail</th></tr>{rows}</table>"
        )
        return self._page("Journal", body)

    @staticmethod
    def _status_label(item: dict[str, Any]) -> str:
        payload = item.get("payload") or {}
        action = payload.get("action") or {}
        status = item.get("status")
        is_trade = action.get("type") == "propose_trade"
        if is_trade:
            return {
                "applied": "accepté",
                "queued": "accepté (lundi)",
                "rejected": "refusé",
            }.get(status, status or "")
        return {
            "applied": "appliqué",
            "queued": "en attente",
            "rejected": "refusé",
            "timeout": "timeout",
            "error": "erreur",
        }.get(status, status or "")

    @staticmethod
    def _short_ts(value: str) -> str:
        return value.replace("T", " ")[:16]

    def _team_name(self, state: LeagueState, team_id: str | None) -> str:
        if not team_id:
            return ""
        team = state.teams.get(team_id)
        return team.name if team else team_id

    def _describe(self, item: dict[str, Any], trades: dict[str, Any], state: LeagueState) -> str:
        payload = item.get("payload") or {}
        event = item.get("event")
        if event == "draft":
            player = self.name(payload.get("player"))
            auto = " (auto)" if payload.get("auto") else ""
            return f"R{payload.get('round', '?')} — {player}{auto}"
        if event == "lineup_fallback":
            return f"lineup auto (fallback) — semaine {payload.get('week', '?')}"
        if event == "week_closed":
            result = payload.get("result")
            if result:
                return (
                    f"semaine close : {self._team_name(state, result['team_a'])} "
                    f"{result['fp_a']:.0f}–{result['fp_b']:.0f} "
                    f"{self._team_name(state, result['team_b'])}"
                )
            results = payload.get("results") or []
            parts = [
                f"{self._team_name(state, r['team_a'])} {r['fp_a']:.0f}–{r['fp_b']:.0f} "
                f"{self._team_name(state, r['team_b'])}"
                for r in results
            ]
            return "semaine close : " + " ; ".join(parts)
        trade_id = payload.get("trade")
        if trade_id and trade_id in trades:
            trade = trades[trade_id]
            give = ", ".join(self.name(pid) for pid in trade.give)
            if trade.drop_frm:
                give += " (drop " + ", ".join(self.name(pid) for pid in trade.drop_frm) + ")"
            if trade.kind == "drop":
                return f"drop {give} → {trade.status.value}"
            get = ", ".join(self.name(pid) for pid in trade.get)
            if trade.drop_to:
                get += " (drop " + ", ".join(self.name(pid) for pid in trade.drop_to) + ")"
            return (
                f"{self._team_name(state, trade.frm)} donne {give} pour {get} "
                f"à {self._team_name(state, trade.to)} → {trade.status.value}"
            )
        if event == "turn":
            action = payload.get("action") or {}
            text = self._describe_action(action)
            if action.get("type") == "propose_trade" and item.get("status") == "rejected":
                reason = item.get("reason")
                if reason:
                    text += f" — {reason}"
            return text
        return item.get("reason") or ""

    def _describe_action(self, action: dict[str, Any]) -> str:
        kind = action.get("type")
        if kind == "pickup":
            drop = action.get("drop")
            suffix = f" (drop {self.name(drop)})" if drop else ""
            return f"pickup {self.name(action.get('add'))}{suffix}"
        if kind == "drop":
            return f"drop {self.name(action.get('player'))}"
        if kind == "propose_trade":
            give = ", ".join(self.name(pid) for pid in action.get("give", []))
            get = ", ".join(self.name(pid) for pid in action.get("get", []))
            return f"trade propose {give} ↔ {get} à {action.get('to')}"
        return json.dumps(action, ensure_ascii=False)

    @staticmethod
    def _team_name_short(team_id: str) -> str:
        return team_id


# --------------------------------------------------------------------------- #
# Serveur
# --------------------------------------------------------------------------- #


def _make_handler(viewer: Viewer):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):  # silence per-request logging
            return

        def _send(self, status: int, body: str = "", content_type: str = "text/html; charset=utf-8"):
            payload = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                if path == "/":
                    return self._send(200, viewer.home())
                if path == "/players":
                    return self._send(200, viewer.players_page())
                if path == "/draft":
                    return self._send(200, viewer.draft_page())
                if path == "/draft.json":
                    return self._send(
                        200, json.dumps(viewer.draft_json()),
                        "application/json; charset=utf-8",
                    )
                if path == "/trades":
                    return self._send(200, viewer.trades())
                if path == "/log":
                    return self._send(200, viewer.log())
                if path.startswith("/week/"):
                    return self._send(200, viewer.week(int(path.split("/")[2])))
                if path == "/managers":
                    query = parse_qs(parsed.query)
                    return self._send(
                        200,
                        viewer.managers(
                            team_id=query.get("team", [None])[0],
                            week=query.get("week", [None])[0],
                            day=query.get("day", [None])[0],
                        ),
                    )
                if path.startswith("/day/"):
                    return self._send(200, viewer.day(path.split("/")[2]))
                if path.startswith("/team/"):
                    return self._send(200, viewer.team(path.split("/")[2]))
                if path == "/favicon.ico":
                    return self._send(204)
                return self._send(404, _render_page("404", "<p>Page inconnue.</p>"))
            except KeyError:
                return self._send(404, _render_page("404", "<p>Équipe inconnue.</p>"))
            except (ValueError, RuntimeError) as exc:
                return self._send(500, _render_page("Erreur", f"<p>{_esc(exc)}</p>"))

    return Handler


def serve(league_path: str | Path, host: str = "127.0.0.1", port: int = 8000) -> None:
    store_meta = _read_meta(Path(league_path))
    players: dict[int, PlayerInfo] = {}
    db = store_meta.get("db")
    if db and Path(db).exists():
        try:
            players = load_player_info(db)
        except Exception:  # pragma: no cover - dépend de la base externe
            players = {}

    viewer = Viewer(league_path, players, data_path=db, bots=store_meta.get("bots") or {})
    state = viewer.load()  # fail fast si l'état est absent
    if store_meta.get("availability") == "history" and db and state.current_date:
        viewer.statuses = load_historical_availability(
            db, state.current_date.isoformat()
        )
    server = ThreadingHTTPServer((host, port), _make_handler(viewer))
    print(f"viewer: http://{host}:{port}  (league={league_path})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def _read_meta(league_path: Path) -> dict[str, Any]:
    conn = sqlite3.connect(f"file:{league_path}?mode=ro", uri=True)
    try:
        return {key: json.loads(value) for key, value in conn.execute("SELECT key, value FROM meta")}
    finally:
        conn.close()
