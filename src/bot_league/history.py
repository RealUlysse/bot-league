"""Reconstruction de l'historique à partir des lineups persistés + stats brutes.

C'est la brique qui permet de tester une semaine (ou un jour) après coup :
on rejoue le scoring sur le lineup figé et on compare au résultat réglé.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from .data import SeasonData
from .scoring import goalie_points, skater_points


@dataclass
class SlotFP:
    slot: str
    player: int | None
    fp: float
    stats: dict[str, float] = field(default_factory=dict)
    toi: float = 0.0
    games: int = 0


@dataclass
class Period:
    skater: float = 0.0
    goalie: float = 0.0
    apps: int = 0
    score: float = 0.0
    slots: list[SlotFP] = field(default_factory=list)


def week_dates(data: SeasonData, week_index: int) -> list[date]:
    start, _end = data.weeks[week_index]
    return [start + timedelta(days=i) for i in range(7)]


def team_period(
    data: SeasonData,
    scoring: dict[str, float],
    lineup: dict[str, int],
    dates: list[date],
    *,
    min_apps: int | None = None,
) -> Period:
    """FP d'une équipe sur un ensemble de jours, slot par slot."""
    period = Period()
    for slot, player_id in sorted(lineup.items()):
        if player_id is None:
            continue
        stats: dict[str, float] = {}
        fp = 0.0
        if slot.startswith("G"):
            for day in dates:
                day_stats = data.goalie_day.get(day, {}).get(player_id)
                if not day_stats:
                    continue
                fp += goalie_points(day_stats, scoring)
                for key, value in day_stats.items():
                    stats[key] = stats.get(key, 0.0) + float(value)
            period.goalie += fp
            period.apps += int(stats.get("games", 0))
        else:
            for day in dates:
                day_stats = data.skater_day.get(day, {}).get(player_id)
                if not day_stats:
                    continue
                fp += skater_points(day_stats, scoring)
                for key, value in day_stats.items():
                    stats[key] = stats.get(key, 0.0) + float(value)
            period.skater += fp
        period.slots.append(
            SlotFP(
                slot=slot,
                player=player_id,
                fp=fp,
                stats=stats,
                toi=float(stats.get("toi", 0.0)),
                games=int(stats.get("games", 0)),
            )
        )

    if min_apps is not None and period.apps < min_apps:
        period.score = period.skater
    else:
        period.score = period.skater + period.goalie
    return period


def week_period(
    data: SeasonData,
    scoring: dict[str, float],
    lineup: dict[str, int],
    week_index: int,
    min_apps: int,
) -> Period:
    return team_period(
        data, scoring, lineup, week_dates(data, week_index), min_apps=min_apps
    )


def day_period(
    data: SeasonData,
    scoring: dict[str, float],
    lineup: dict[str, int],
    day: date,
) -> Period:
    return team_period(data, scoring, lineup, [day], min_apps=None)


def season_totals(
    data: SeasonData,
    player_id: int,
    kind: str,
    until: date,
) -> dict[str, float]:
    """Sommes brutes d'un joueur depuis le début de la saison jusqu'à ``until``."""
    source = data.skater_day if kind == "skater" else data.goalie_day
    totals: dict[str, float] = {}
    for day, players in source.items():
        if day > until:
            continue
        stats = players.get(player_id)
        if not stats:
            continue
        for key, value in stats.items():
            totals[key] = totals.get(key, 0.0) + float(value)
    return totals


def verify_results(
    data: SeasonData,
    scoring: dict[str, float],
    min_apps: int,
    week_results: list[dict],
    lineups: dict[tuple[int, str], dict[str, int]],
    *,
    tolerance: float = 0.01,
) -> list[dict]:
    """Compare le scoring recalculé aux résultats réglés.

    Retourne la liste des écarts (vide si tout est cohérent).
    """
    problems: list[dict] = []
    for result in week_results:
        week = int(result["week"])
        index = week - 1
        if not 0 <= index < len(data.weeks):
            problems.append({"week": week, "team": None, "reason": "semaine hors données"})
            continue
        for side, team_id in (("fp_a", result["team_a"]), ("fp_b", result["team_b"])):
            lineup = lineups.get((week, team_id), {})
            if not lineup:
                problems.append({"week": week, "team": team_id, "reason": "lineup absent"})
                continue
            recomputed = week_period(data, scoring, lineup, index, min_apps).score
            settled = float(result[side])
            if abs(recomputed - settled) > tolerance:
                problems.append(
                    {
                        "week": week,
                        "team": team_id,
                        "reason": "écart",
                        "recomputed": round(recomputed, 4),
                        "settled": settled,
                    }
                )
    return problems
