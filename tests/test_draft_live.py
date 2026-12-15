"""Le draft en direct : événements, durée minimale par pick, journal."""

from __future__ import annotations

from bot_league.bots.naive import NaiveBot
from bot_league.data import load_season
from bot_league.engine import Engine
from bot_league.rules import LeagueRules
from bot_league.store import LeagueStore

from helpers import make_db


def build(tmp_path):
    db = make_db(tmp_path / "league.db")
    data = load_season(db, "2025-26", "2024-25")
    return db, data


def test_events_clock_and_picks(tmp_path):
    db, data = build(tmp_path)
    engine = Engine(
        data=data,
        rules=LeagueRules(roster={"C": 1, "D": 1, "G": 1, "BN": 1}, teams=2),
        teams={"alpha": "Alpha", "beta": "Beta"},
        bots={"alpha": NaiveBot(), "beta": NaiveBot()},
        seed=5,
        data_path=db,
    )
    events: list[dict] = []
    engine.draft(on_event=events.append)

    kinds = [event["event"] for event in events]
    assert kinds[0] == "draft_start"
    assert kinds[-1] == "draft_end"
    # 4 rounds x 2 teams = 8 picks
    assert kinds.count("on_the_clock") == 8
    assert kinds.count("pick") == 8
    assert events[0]["order"] == engine.state.draft_order
    assert len(engine.state.draft_order) == 2

    # Start of each pick precedes its pick event.
    for index, kind in enumerate(kinds):
        if kind == "on_the_clock":
            assert kinds[index + 1] == "pick"
    pick = next(e for e in events if e["event"] == "pick")
    assert pick["player"] is not None
    assert pick["name"]
    assert pick["auto"] is False


def test_min_pick_seconds_delays_the_announcement(tmp_path):
    db, data = build(tmp_path)
    engine = Engine(
        data=data,
        rules=LeagueRules(roster={"C": 1, "D": 1, "G": 1}, teams=2),
        teams={"alpha": "Alpha", "beta": "Beta"},
        bots={"alpha": NaiveBot(), "beta": NaiveBot()},
        seed=5,
        data_path=db,
    )
    slept: list[float] = []
    engine.draft(min_pick_seconds=10, sleep=slept.append)
    # 3 rounds x 2 teams = 6 picks, each held to at least 8 s after the bot
    # answered instantly (the hold is the remainder of 10 s).
    assert len(slept) == 6
    assert all(7.5 <= seconds <= 10 for seconds in slept)


def test_draft_events_are_persisted(tmp_path):
    db, data = build(tmp_path)
    path = tmp_path / "league.db"
    store = LeagueStore(path)
    engine = Engine(
        data=data,
        rules=LeagueRules(roster={"C": 1, "D": 1, "G": 1, "BN": 1}, teams=2),
        teams={"alpha": "Alpha", "beta": "Beta"},
        bots={"alpha": NaiveBot(), "beta": NaiveBot()},
        seed=5,
        data_path=db,
    )
    store.save(engine.state)
    engine.draft(on_event=store.append_draft_event)
    store.save(engine.state)

    kinds = [event["event"] for event in store.draft_events()]
    assert kinds[0] == "draft_start"
    assert kinds.count("pick") == 8
    assert kinds[-1] == "draft_end"
    from bot_league.data import load_player_info
    from bot_league.viewer import Viewer

    viewer = Viewer(path, players=load_player_info(db), data_path=db)
    payload = viewer.draft_json()
    assert payload["pick"] == 8
    assert payload["total"] == 8
    assert payload["phase"] == "season"
    assert len(payload["picks"]) == 8
    assert payload["rosters"]["alpha"]["players"]
    assert "/draft" in viewer.draft_page()

    # Positions et stats de l'année précédente sur chaque pick.
    pick = payload["picks"][0]
    assert pick["positions"], "positions du joueur"
    assert pick["prior"] is not None, "stats de la saison précédente"
    assert pick["prior"]["gp"] == 4.0
    assert pick["prior"]["fp"] > 0
    first_roster = payload["rosters"]["alpha"]["players"][0]
    assert "positions" in first_roster and "name" in first_roster
