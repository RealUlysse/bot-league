from __future__ import annotations

from bot_league.rules import SCORING
from bot_league.scoring import goalie_points, skater_points, week_score


def test_skater_points():
    stats = {"g": 2, "a": 1, "ppp": 1, "sog": 3, "hits": 2, "blocks": 1}
    expected = 2 * 6 + 1 * 4 + 1 * 2 + 3 * 0.9 + 2 * 1 + 1 * 1
    assert skater_points(stats, SCORING) == expected


def test_goalie_points():
    stats = {"wins": 1, "ga": 2, "sv": 30, "shutouts": 0}
    expected = 1 * 5 - 2 * 3 + 30 * 0.6
    assert goalie_points(stats, SCORING) == expected


def test_goalie_minimum_zeroes_goalie_points():
    lineup = {"C1": 1, "G1": 2, "G2": 3}
    skater_week = [{1: {"g": 1}}]
    goalie_week = [{2: {"wins": 1, "sv": 20}, 3: {"wins": 1, "sv": 20}}]
    apps = [{2: 1, 3: 1}]
    score = week_score(
        lineup,
        week=0,
        skater_week=skater_week,
        goalie_week=goalie_week,
        goalie_apps=apps,
        scoring=SCORING,
        goalie_min_appearances=3,
    )
    assert score == 6.0


def test_goalie_minimum_met_counts_goalie_points():
    lineup = {"C1": 1, "G1": 2, "G2": 3}
    skater_week = [{1: {"g": 1}}]
    goalie_week = [{2: {"wins": 1, "sv": 0}, 3: {"wins": 1, "sv": 0}}]
    apps = [{2: 2, 3: 1}]
    score = week_score(
        lineup,
        week=0,
        skater_week=skater_week,
        goalie_week=goalie_week,
        goalie_apps=apps,
        scoring=SCORING,
        goalie_min_appearances=3,
    )
    assert score == 6.0 + 5.0 + 5.0
