"""Calcul de fantasy points à partir de stats brutes.

Le moteur ne s'en sert que pour régler les matchups ; ces valeurs ne sont
jamais exposées aux bots.
"""

from __future__ import annotations

SKATER_KEYS = {
    "G": "g",
    "A": "a",
    "PPP": "ppp",
    "SOG": "sog",
    "HIT": "hits",
    "BLK": "blocks",
}

GOALIE_KEYS = {
    "W": "wins",
    "GA": "ga",
    "SV": "sv",
    "SHO": "shutouts",
}


def fantasy_points(stats: dict[str, float], scoring: dict[str, float], keys: dict[str, str]) -> float:
    total = 0.0
    for category, weight in scoring.items():
        field = keys.get(category)
        if field is not None:
            total += float(stats.get(field, 0.0)) * weight
    return total


def skater_points(stats: dict[str, float], scoring: dict[str, float]) -> float:
    return fantasy_points(stats, scoring, SKATER_KEYS)


def goalie_points(stats: dict[str, float], scoring: dict[str, float]) -> float:
    return fantasy_points(stats, scoring, GOALIE_KEYS)


def week_score(
    lineup: dict[str, int],
    *,
    week: int,
    skater_week,
    goalie_week,
    goalie_apps,
    scoring: dict[str, float],
    goalie_min_appearances: int,
) -> float:
    """FP d'une équipe pour une semaine.

    Le minimum de gardiens est évalué sur les gardiens du lineup ; s'il n'est
    pas atteint, la contribution des gardiens est mise à zéro.
    """
    skater_total = 0.0
    goalie_total = 0.0
    appearances = 0

    for slot, player_id in lineup.items():
        if slot.startswith("G"):
            goalie_total += goalie_points(goalie_week[week].get(player_id, {}), scoring)
            appearances += int(goalie_apps[week].get(player_id, 0))
        else:
            skater_total += skater_points(skater_week[week].get(player_id, {}), scoring)

    if appearances < goalie_min_appearances:
        goalie_total = 0.0

    return skater_total + goalie_total
