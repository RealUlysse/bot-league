from __future__ import annotations

from bot_league.bots.naive import NaiveBot
from bot_league.data import load_season
from bot_league.engine import Engine
from bot_league.history import verify_results, week_period
from bot_league.rules import LeagueRules

from helpers import make_db


def run_season(tmp_path):
    db = make_db(tmp_path / "hockey.db")
    data = load_season(db, "2025-26", "2024-25")
    rules = LeagueRules(roster={"C": 1, "D": 1, "G": 1, "BN": 1}, teams=2)
    engine = Engine(
        data=data,
        rules=rules,
        teams={"alpha": "Alpha", "beta": "Beta"},
        bots={"alpha": NaiveBot(), "beta": NaiveBot()},
        seed=7,
        data_path=db,
    )
    engine.run()
    return data, rules, engine


def test_verify_recomputes_every_week_without_mismatch(tmp_path):
    data, rules, engine = run_season(tmp_path)
    lineups = {(e["week"], e["team"]): e["slots"] for e in engine.lineups_log}

    problems = verify_results(
        data,
        rules.scoring,
        rules.goalie_min_appearances,
        engine.state.week_results,
        lineups,
    )

    assert problems == []


def test_week_period_matches_settled_score(tmp_path):
    data, rules, engine = run_season(tmp_path)
    lineups = {(e["week"], e["team"]): e["slots"] for e in engine.lineups_log}
    result = engine.state.week_results[0]

    for side, team_id in (("fp_a", result["team_a"]), ("fp_b", result["team_b"])):
        period = week_period(
            data,
            rules.scoring,
            lineups[(result["week"], team_id)],
            result["week"] - 1,
            rules.goalie_min_appearances,
        )
        assert abs(period.score - result[side]) < 0.01
