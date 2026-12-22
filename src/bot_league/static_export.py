"""Export du viewer en site statique (aucun Python requis sur le serveur web).

Écrit des fichiers HTML et le JSON du draft dans un répertoire. Les liens sont
relatifs : le site fonctionne à la racine du domaine comme dans un sous-dossier.
``draft_only`` ne régénère que ``draft/index.html`` et ``draft/draft.json``
pour la boucle de mise à jour pendant le draft.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from .data import load_historical_availability, load_player_info
from .history import week_dates
from .viewer import Viewer, _read_meta

MANIFEST = ".export-manifest.json"


def _make_viewer(league_path: Path) -> tuple[Viewer, dict[str, Any]]:
    meta = _read_meta(league_path)
    players = {}
    db = meta.get("db")
    if db and Path(db).exists():
        try:
            players = load_player_info(db)
        except Exception:
            players = {}
    viewer = Viewer(
        league_path,
        players,
        data_path=db,
        bots=meta.get("bots") or {},
        static=True,
    )
    viewer.load()  # fail fast si l'état est absent
    _refresh_statuses(viewer, meta)
    return viewer, meta


def _refresh_statuses(viewer: Viewer, meta: dict[str, Any]) -> None:
    if meta.get("availability") != "history" or not meta.get("db"):
        return
    state = viewer.load()
    if state.current_date:
        viewer.statuses = load_historical_availability(
            meta["db"], state.current_date.isoformat()
        )


def _write(out: Path, rel: str, text: str) -> str:
    target = out / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, target)
    return rel


def _render(viewer: Viewer, out: Path, rel: str, build) -> str:
    viewer._page_path = rel
    return _write(out, rel, build())


def _write_draft(viewer: Viewer, out: Path) -> list[str]:
    written = [
        _render(viewer, out, "draft/index.html", viewer.draft_page),
    ]
    viewer._page_path = "draft/index.html"
    written.append(
        _write(
            out,
            "draft/draft.json",
            json.dumps(viewer.draft_json(), ensure_ascii=False),
        )
    )
    return written


def _write_site(viewer: Viewer, out: Path) -> list[str]:
    state = viewer.load()
    data = viewer.season_data(state.season)
    teams = list(state.standings) or list(state.teams)
    written: set[str] = set()

    def put(rel: str, build) -> None:
        written.add(_render(viewer, out, rel, build))

    put("index.html", viewer.home)
    written.update(_write_draft(viewer, out))
    put("players/index.html", viewer.players_page)
    put("trades/index.html", viewer.trades)
    put("log/index.html", viewer.log)

    for team_id in teams:
        put(f"team/{team_id}/index.html", lambda tid=team_id: viewer.team(tid))

    put("managers/index.html", lambda: viewer.managers(team_id=None))
    weeks_count = len(data.weeks) if data is not None else 0
    extra_days: list[tuple[int, str]] = []
    if data is not None and state.current_date:
        iso = state.current_date.isoformat()
        if not any(
            iso == day.isoformat()
            for week in range(1, weeks_count + 1)
            for day in week_dates(data, week - 1)
        ):
            extra_days.append((1, iso))
    for team_id in teams:
        put(
            f"managers/{team_id}/index.html",
            lambda tid=team_id: viewer.managers(team_id=tid),
        )
        for week in range(1, weeks_count + 1):
            put(
                f"managers/{team_id}/week-{week}/index.html",
                lambda tid=team_id, wk=week: viewer.managers(
                    team_id=tid, week=str(wk)
                ),
            )
            if data is None:
                continue
            for day in week_dates(data, week - 1):
                iso = day.isoformat()
                put(
                    f"managers/{team_id}/week-{week}/{iso}/index.html",
                    lambda tid=team_id, wk=week, d=iso: viewer.managers(
                        team_id=tid, week=str(wk), day=d
                    ),
                )
        for week, iso in extra_days:
            put(
                f"managers/{team_id}/week-{week}/{iso}/index.html",
                lambda tid=team_id, wk=week, d=iso: viewer.managers(
                    team_id=tid, week=str(wk), day=d
                ),
            )

    for week in range(1, weeks_count + 1):
        put(
            f"week/{week}/index.html",
            lambda wk=week: viewer.week(wk),
        )

    day_values: set[str] = set()
    if data is not None:
        for week in range(1, weeks_count + 1):
            for day in week_dates(data, week - 1):
                day_values.add(day.isoformat())
        if state.current_date:
            day_values.add(state.current_date.isoformat())
    for iso in sorted(day_values):
        put(
            f"day/{iso}/index.html",
            lambda d=iso: viewer.day(d),
        )

    rels = sorted(written)
    previous: set[str] = set()
    manifest_path = out / MANIFEST
    if manifest_path.exists():
        try:
            previous = set(json.loads(manifest_path.read_text()))
        except (OSError, ValueError):
            previous = set()
    for old in sorted(previous - written):
        old_path = out / old
        if old_path.is_file():
            old_path.unlink()
            parent = old_path.parent
            while parent != out and parent.is_dir():
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent
    _write(out, MANIFEST, json.dumps(rels, ensure_ascii=False))
    return rels


def export_static(
    league_path: str | Path, out_dir: str | Path, *, draft_only: bool = False
) -> list[str]:
    """Écrit le site statique une fois ; renvoie les fichiers générés."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    viewer, _meta = _make_viewer(Path(league_path))
    return _write_draft(viewer, out) if draft_only else _write_site(viewer, out)


def _stamp(league_path: Path) -> tuple[tuple[int, int], ...]:
    values = []
    for path in (league_path, Path(str(league_path) + "-wal")):
        try:
            stat = path.stat()
            values.append((stat.st_mtime_ns, stat.st_size))
        except OSError:
            values.append((0, 0))
    return tuple(values)


def watch_static(
    league_path: str | Path,
    out_dir: str | Path,
    *,
    draft_only: bool = False,
    interval: float = 2.0,
) -> None:
    """Régénère le site quand ``league.db`` change (boucle infinie)."""
    league = Path(league_path)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    viewer, meta = _make_viewer(league)
    last: tuple[tuple[int, int], ...] | None = None
    delay = max(0.1, float(interval))
    while True:
        stamp = _stamp(league)
        if stamp != last:
            if draft_only:
                files = _write_draft(viewer, out)
            else:
                _refresh_statuses(viewer, meta)
                files = _write_site(viewer, out)
            print(
                f"static: {out} ({len(files)} fichiers) "
                f"{time.strftime('%H:%M:%S')}",
                flush=True,
            )
            last = stamp
        time.sleep(delay)
