from __future__ import annotations

from bot_league.bots.naive import NaiveBot
from bot_league.data import load_season
from bot_league.engine import Engine
from bot_league.rules import LeagueRules
from bot_league.store import LeagueStore
from bot_league.viewer import Viewer

from helpers import make_db


def build_viewer(tmp_path) -> Viewer:
    db = make_db(tmp_path / "hockey.db")
    data = load_season(db, "2025-26", "2024-25")
    engine = Engine(
        data=data,
        rules=LeagueRules(roster={"C": 1, "D": 1, "G": 1, "BN": 1}, teams=2),
        teams={"alpha": "Alpha", "beta": "Beta"},
        bots={"alpha": NaiveBot(), "beta": NaiveBot()},
        seed=7,
        data_path=db,
    )
    engine.draft()
    for _ in range(8):
        engine.tick()
    store = LeagueStore(tmp_path / "league.db")
    store.save(engine.state)
    store.append_log(engine.log, 0)
    store.save_lineups(engine.state.season, engine.lineups_log)
    return Viewer(tmp_path / "league.db", data.players, data_path=db)


def test_viewer_home_shows_standings_and_matchups(tmp_path):
    page = build_viewer(tmp_path).home()
    assert "Classement" in page
    assert "Alpha" in page and "Beta" in page
    assert "Matchups" in page


def test_viewer_manager_season_week_day(tmp_path):
    viewer = build_viewer(tmp_path)

    season = viewer.managers(team_id="alpha")
    assert "Alpha" in season
    assert "Roster actif" in season

    week = viewer.managers(team_id="alpha", week="1")
    assert "Semaine 1" in week
    assert "Total de la semaine" in week
    assert "Jour :" in week

    day_view = viewer.managers(team_id="alpha", week="1", day="2025-10-07")
    assert "Total du jour" in day_view


def test_viewer_week_page(tmp_path):
    page = build_viewer(tmp_path).week(1)
    assert "Semaine 1" in page


def test_viewer_trades_and_log_pages(tmp_path):
    viewer = build_viewer(tmp_path)
    assert "Trades" in viewer.trades()
    log = viewer.log()
    assert "Journal" in log
    assert "R1" in log  # les picks de draft sont décrits
    assert "draft" in log


def test_viewer_players_page(tmp_path):
    page = build_viewer(tmp_path).players_page()
    assert "Joueurs" in page
    assert "Propriétaire" in page
    assert "C0" in page


def test_moves_of_the_day_are_shown_on_home(tmp_path):
    from datetime import date

    db = make_db(tmp_path / "hockey.db")
    data = load_season(db, "2025-26", "2024-25")
    engine = Engine(
        data=data,
        rules=LeagueRules(roster={"C": 1, "D": 1, "G": 1, "BN": 1}, teams=2),
        teams={"alpha": "Alpha", "beta": "Beta"},
        bots={"alpha": NaiveBot(), "beta": NaiveBot()},
        seed=7,
        data_path=db,
    )
    engine.draft()
    store = LeagueStore(tmp_path / "league.db")
    store.save(engine.state)
    store.append_log(
        [
            {
                "event": "turn", "week": 1, "day": "2025-10-07", "round": 1,
                "team": "alpha", "status": "applied",
                "action": {"type": "pickup", "add": 1001, "drop": None},
            },
            {
                "event": "turn", "week": 1, "day": "2025-10-08", "round": 1,
                "team": "beta", "status": "applied",
                "action": {"type": "drop", "player": 1002},
            },
        ],
        1,
    )
    state = store.load()
    state.current_date = date(2025, 10, 7)
    store.save(state)

    page = Viewer(tmp_path / "league.db", data.players, data_path=db).home()
    assert "Mouvements du jour — 2025-10-07" in page
    assert "pickup C0" in page
    assert "appliqué" in page
    assert "drop C1" not in page  # move d'un autre jour
