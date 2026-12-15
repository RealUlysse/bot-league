"""Règles de ligue et helpers de slots.

Scoring de la ligue, avec les écarts décidés dans la spec : trades et
acquisitions sans limite.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

ROSTER_SLOTS: dict[str, int] = {
    "C": 2,
    "LW": 2,
    "RW": 2,
    "D": 4,
    "G": 2,
    "BN": 4,
    "IR": 2,
}

SCORING: dict[str, float] = {
    "G": 6.0,
    "A": 4.0,
    "PPP": 2.0,
    "SOG": 0.9,
    "HIT": 1.0,
    "BLK": 1.0,
    "W": 5.0,
    "GA": -3.0,
    "SV": 0.6,
    "SHO": 5.0,
}

ACTIVE_POSITIONS = ("C", "LW", "RW", "D", "G")
BENCH_POSITIONS = ("BN", "IR")


class LeagueRules(BaseModel):
    teams: int = 6
    season_weeks: int = 20
    roster: dict[str, int] = Field(default_factory=lambda: dict(ROSTER_SLOTS))
    scoring: dict[str, float] = Field(default_factory=lambda: dict(SCORING))
    goalie_min_appearances: int = 3
    rounds_per_day: int = 3
    rounds_on_monday: int = 5
    turn_timeout_s: int = 30
    model_update_timeout_s: int = 600
    # Un bot qui projette au premier pick n'a pas 30 s pour le faire : le
    # warm-up avant le draft a le même délai que update_model.
    warm_up_timeout_s: int = 600
    lineup_lock: str = "weekly"
    trade_deadline_week: int | None = None


def slot_position(slot: str) -> str:
    """``"LW2"`` -> ``"LW"``."""
    i = 0
    while i < len(slot) and slot[i].isalpha():
        i += 1
    return slot[:i]


def slot_ids(roster: dict[str, int]) -> list[str]:
    out: list[str] = []
    for position, count in roster.items():
        for index in range(1, count + 1):
            out.append(f"{position}{index}")
    return out


def active_slots(roster: dict[str, int]) -> list[str]:
    return [s for s in slot_ids(roster) if slot_position(s) in ACTIVE_POSITIONS]


def bench_slots(roster: dict[str, int]) -> list[str]:
    return [s for s in slot_ids(roster) if slot_position(s) in BENCH_POSITIONS]


def draft_rounds(roster: dict[str, int]) -> int:
    """Nombre de rondes : slots actifs + banc, hors IR."""
    return sum(count for position, count in roster.items() if position in (*ACTIVE_POSITIONS, "BN"))


def slot_accepts(slot: str, positions: list[str], status: str = "ok") -> bool:
    position = slot_position(slot)
    if position == "BN":
        return True
    if position == "IR":
        return status == "ir"
    return position in positions
