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
