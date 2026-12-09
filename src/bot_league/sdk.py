"""SDK minimal fourni aux bots.

Un bot reçoit ``ctx.data_path`` (SQLite read-only) et peut interroger les
faits bruts via :class:`Snapshot`. Aucune métrique de valeur n'est fournie.
"""

from __future__ import annotations

from pathlib import Path

from .data import PlayerInfo, connect_ro, load_players, player_totals, player_totals_until


class Snapshot:
    """Vue read-only sur le snapshot de données du tick."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._conn = connect_ro(self.path)
        self._players: dict[int, PlayerInfo] | None = None

    def players(self) -> dict[int, PlayerInfo]:
        if self._players is None:
            self._players = load_players(self._conn)
        return self._players

    def player_totals(self, season: str) -> dict[int, dict[str, float]]:
        """Sommes brutes (g, a, ppp, sog, hits, blocks / wins, ga, sv, shutouts)."""
        return player_totals(self._conn, season)

    def player_totals_until(
        self, season: str, until: str | None
    ) -> dict[int, dict[str, float]]:
        """Comme :meth:`player_totals`, mais limité aux matchs jusqu'à ``until``."""
        return player_totals_until(self._conn, season, until)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "Snapshot":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()
