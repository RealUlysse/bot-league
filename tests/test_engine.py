from __future__ import annotations

from bot_league.bots.naive import NaiveBot, previous_season
from bot_league.data import load_season
from bot_league.engine import Engine, state_results
from bot_league.rules import LeagueRules
from bot_league.store import LeagueStore

from helpers import make_db


def test_previous_season():
    assert previous_season("2025-26") == "2024-25"
    assert previous_season("2026-27") == "2025-26"


def test_engine_runs_a_short_season(tmp_path):
    db = make_db(tmp_path / "league.db")
    data = load_season(db, "2025-26", "2024-25")
    rules = LeagueRules(roster={"C": 1, "D": 1, "G": 1, "BN": 1}, teams=2)
    teams = {"alpha": "Alpha", "beta": "Beta"}
    bots = {"alpha": NaiveBot(), "beta": NaiveBot()}

    engine = Engine(
        data=data,
        rules=rules,
        teams=teams,
        bots=bots,
        seed=7,
        data_path=db,
    )
    results = engine.run()

    assert results["weeks"] == 2
    assert len(results["standings"]) == 2
    for team in results["teams"].values():
        drafted = [slot for slot in team["roster"] if slot["player"] is not None]
        assert len(drafted) == 4
    assert len(results["week_results"]) == 2  # un matchup par semaine


def test_same_seed_same_standings(tmp_path):
    db = make_db(tmp_path / "league.db")
    rules = LeagueRules(roster={"C": 1, "D": 1, "G": 1, "BN": 1}, teams=2)
    teams = {"alpha": "Alpha", "beta": "Beta"}

    def run(seed: int):
        data = load_season(db, "2025-26", "2024-25")
        engine = Engine(
            data=data,
            rules=rules,
            teams=teams,
            bots={"alpha": NaiveBot(), "beta": NaiveBot()},
            seed=seed,
            data_path=db,
        )
        return engine.run()

    assert run(3)["standings"] == run(3)["standings"]


def test_persistent_tick_matches_single_run(tmp_path):
    db = make_db(tmp_path / "league.db")
    rules = LeagueRules(roster={"C": 1, "D": 1, "G": 1, "BN": 1}, teams=2)
    teams = {"alpha": "Alpha", "beta": "Beta"}

    def build():
        return Engine(
            data=load_season(db, "2025-26", "2024-25"),
            rules=rules,
            teams=teams,
            bots={"alpha": NaiveBot(), "beta": NaiveBot()},
            seed=11,
            data_path=db,
        )

    reference = build().run()

    stepwise = build()
    stepwise.draft()
    while stepwise.state.phase != "final":
        stepwise.tick()
    assert stepwise.results()["standings"] == reference["standings"]

    store = LeagueStore(tmp_path / "league.db")
    store.save(stepwise.state)
    restored = store.load()
    assert restored.model_dump() == stepwise.state.model_dump()
    assert state_results(restored)["standings"] == reference["standings"]
