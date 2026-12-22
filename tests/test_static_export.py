"""Export du viewer en site statique (draft + pages + liens relatifs)."""

from __future__ import annotations

import json
from pathlib import Path

from bot_league.bots.naive import NaiveBot
from bot_league.cli import main
from bot_league.data import load_season
from bot_league.engine import Engine
from bot_league.rules import LeagueRules
from bot_league.static_export import MANIFEST, export_static
from bot_league.store import LeagueStore
from bot_league.viewer import Viewer

from helpers import make_db


def build_league(tmp_path: Path) -> Path:
    db = make_db(tmp_path / "hockey.db")
    data = load_season(db, "2025-26", "2024-25")
    path = tmp_path / "league.db"
    store = LeagueStore(path)
    engine = Engine(
        data=data,
        rules=LeagueRules(roster={"C": 1, "D": 1, "G": 1, "BN": 1}, teams=2),
        teams={"alpha": "Alpha", "beta": "Beta"},
        bots={"alpha": NaiveBot(), "beta": NaiveBot()},
        seed=7,
        data_path=db,
    )
    store.set_meta("db", str(db))
    store.set_meta("availability", "current")
    store.save(engine.state)
    engine.draft(on_event=store.append_draft_event)
    for _ in range(8):
        engine.tick()
    store.save(engine.state)
    store.append_log(engine.log, 0)
    store.save_lineups(engine.state.season, engine.lineups_log)
    return path


def test_export_static_writes_site_with_relative_links(tmp_path):
    league = build_league(tmp_path)
    out = tmp_path / "site"
    files = export_static(league, out)

    for rel in (
        "index.html",
        "draft/index.html",
        "draft/draft.json",
        "players/index.html",
        "trades/index.html",
        "log/index.html",
        "week/1/index.html",
        "day/2025-10-07/index.html",
        "team/alpha/index.html",
        "managers/index.html",
        "managers/alpha/index.html",
        "managers/alpha/week-1/index.html",
        "managers/alpha/week-1/2025-10-07/index.html",
    ):
        assert (out / rel).exists(), rel
        assert rel in files
    assert json.loads((out / MANIFEST).read_text()) == sorted(files)

    home = (out / "index.html").read_text()
    assert 'href="draft/index.html"' in home
    assert 'href="/' not in home

    draft = (out / "draft/index.html").read_text()
    assert 'fetch("draft.json"' in draft
    payload = json.loads((out / "draft/draft.json").read_text())
    assert payload["total"] == 8
    assert payload["picks"]

    manager = (out / "managers/alpha/index.html").read_text()
    assert 'href="../../index.html"' in manager
    assert 'value="../beta/index.html"' in manager
    assert 'value="week-1/index.html"' in manager

    day = (out / "day/2025-10-07/index.html").read_text()
    assert "../../managers/alpha/week-1/2025-10-07/index.html" in day
    assert 'href="/' not in day

    week = (out / "week/1/index.html").read_text()
    assert "../../managers/alpha/week-1/index.html" in week


def test_draft_only_writes_only_draft_files(tmp_path):
    league = build_league(tmp_path)
    out = tmp_path / "draft_site"
    files = export_static(league, out, draft_only=True)
    assert sorted(files) == ["draft/draft.json", "draft/index.html"]
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()) == [
        "draft/draft.json",
        "draft/index.html",
    ]
    assert not (out / MANIFEST).exists()


def test_static_export_prunes_removed_pages(tmp_path):
    league = build_league(tmp_path)
    out = tmp_path / "site"
    export_static(league, out)
    stale = out / "week/99/index.html"
    stale.parent.mkdir(parents=True)
    stale.write_text("old")
    manifest = out / MANIFEST
    entries = json.loads(manifest.read_text())
    entries.append("week/99/index.html")
    manifest.write_text(json.dumps(entries))
    export_static(league, out)
    assert not stale.exists()


def test_dynamic_viewer_keeps_query_links(tmp_path):
    league = build_league(tmp_path)
    viewer = Viewer(league, {}, data_path=league)
    home = viewer.home()
    assert "/managers?team=alpha" in home
    assert viewer.href("/managers", team="alpha", week=1) == "/managers?team=alpha&week=1"
    assert viewer.href("/") == "/"


def test_cli_export_static(tmp_path):
    league = build_league(tmp_path)
    out = tmp_path / "cli_site"
    assert main(["export-static", "--league", str(league), "--out", str(out), "--draft-only"]) == 0
    assert (out / "draft/index.html").exists()
    assert (out / "draft/draft.json").exists()
