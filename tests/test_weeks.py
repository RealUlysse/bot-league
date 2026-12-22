"""`Engine(weeks=n)` must shorten the season, not just the schedule.

Cutting only the matchup schedule left the season running to the end of the
data: weeks past the cut were still played, with no matchups to settle. That made
every "14-week" measurement a full season wearing a disguise.
"""

import sys
from pathlib import Path

from bot_league.bots.naive import NaiveBot
from bot_league.data import load_season
from bot_league.engine import Engine
from bot_league.rules import LeagueRules

from helpers import make_db


def build(tmp_path, weeks: int | None):
    db = make_db(tmp_path / "league.db")
    data = load_season(db, "2025-26", "2024-25")
    full = len(data.weeks)
    engine = Engine(
        data=data,
        rules=LeagueRules(roster={"C": 1, "D": 1, "G": 1, "BN": 1}, teams=2),
        teams={"alpha": "Alpha", "beta": "Beta"},
        bots={"alpha": NaiveBot(), "beta": NaiveBot()},
        seed=5,
        data_path=db,
        weeks=weeks,
    )
    return engine, full


def test_weeks_shortens_the_season(tmp_path):
    engine, full = build(tmp_path, weeks=1)
    assert full > 1, "the fixture needs a season longer than one week"
    assert engine.data.n_weeks == 1
    assert len(engine.schedule) == 1

    results = engine.run()

    # One week of play: a single matchup for two teams.
    assert len(results["week_results"]) == 1
    assert results["week"] == 1


def test_the_full_season_is_untouched(tmp_path):
    engine, full = build(tmp_path, weeks=None)
    assert engine.data.n_weeks == full
    results = engine.run()
    assert len(results["week_results"]) == full


def test_slice_weeks_drops_the_played_part(tmp_path):
    """Un draft en cours de saison ne joue que les semaines restantes."""
    from bot_league.data import slice_weeks

    db = make_db(tmp_path / "league.db")
    data = load_season(db, "2025-26", "2024-25")
    full = len(data.weeks)
    assert full == 2
    weeks_before = list(data.weeks)
    first_date = data.game_dates[0]

    slice_weeks(data, 2)

    assert data.n_weeks == 1
    assert data.weeks == [weeks_before[1]]
    assert all(day >= weeks_before[1][0] for day in data.game_dates)
    assert first_date not in data.game_dates
    assert len(data.skater_week) == 1 and len(data.goalie_week) == 1
    assert all(day >= weeks_before[1][0] for day in data.skater_day)
    assert data.team_week_games  # renumbered to week 0, still present

    engine = Engine(
        data=data,
        rules=LeagueRules(
            roster={"C": 1, "D": 1, "G": 1, "BN": 1}, teams=2, season_weeks=1
        ),
        teams={"alpha": "Alpha", "beta": "Beta"},
        bots={"alpha": NaiveBot(), "beta": NaiveBot()},
        seed=5,
        data_path=db,
    )
    results = engine.run()
    assert len(results["week_results"]) == 1
    # The draft and first tick start after the skipped weeks.
    assert results["current_date"] >= weeks_before[1][0].isoformat()


def test_tick_until_in_the_past_is_a_noop(tmp_path):
    """`tick --until hier` sur un état déjà à jour ne doit pas avancer d'un jour."""
    from bot_league.cli import main
    from bot_league.store import LeagueStore

    db = make_db(tmp_path / "facts.db")
    data = load_season(db, "2025-26", "2024-25")
    engine = Engine(
        data=data,
        rules=LeagueRules(roster={"C": 1, "D": 1, "G": 1, "BN": 1}, teams=2),
        teams={"alpha": "Alpha", "beta": "Beta"},
        bots={"alpha": NaiveBot(), "beta": NaiveBot()},
        seed=5,
        data_path=db,
    )
    path = tmp_path / "botleague.db"
    store = LeagueStore(path)
    store.set_meta("db", str(db))
    store.set_meta("seed", 5)
    store.save(engine.state)
    engine.draft()
    for _ in range(3):
        engine.tick()
    store.save(engine.state)
    already = engine.state.current_date.isoformat()

    assert main(["tick", "--league", str(path), "--until", already]) == 0
    reloaded = LeagueStore(path).load()
    assert reloaded.current_date.isoformat() == already
