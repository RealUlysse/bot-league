"""Persistance SQLite de l'état de ligue.

L'état complet est stocké en JSON dans une seule ligne (petit volume), plus un
journal d'actions append-only.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import LeagueState

SCHEMA = """
CREATE TABLE IF NOT EXISTS league (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    data TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS actions_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    week INTEGER,
    event TEXT NOT NULL,
    team TEXT,
    status TEXT,
    reason TEXT,
    payload TEXT
);
CREATE TABLE IF NOT EXISTS draft_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS lineups (
    season TEXT NOT NULL,
    week INTEGER NOT NULL,
    team TEXT NOT NULL,
    slot TEXT NOT NULL,
    player INTEGER,
    PRIMARY KEY (season, week, team, slot)
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class LeagueStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.conn = sqlite3.connect(self.path)
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # ------------------------------------------------------------------ #

    def save(self, state: LeagueState) -> None:
        self.conn.execute(
            "INSERT INTO league (id, data, updated_at) VALUES (1, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET data = excluded.data, updated_at = excluded.updated_at",
            (state.model_dump_json(), _now()),
        )
        self.conn.commit()

    def load(self) -> LeagueState:
        row = self.conn.execute("SELECT data FROM league WHERE id = 1").fetchone()
        if not row:
            raise RuntimeError(f"no league state in {self.path}; run `bot-league init` first")
        return LeagueState.model_validate_json(row[0])

    def exists(self) -> bool:
        row = self.conn.execute("SELECT 1 FROM league WHERE id = 1").fetchone()
        return bool(row)

    # ------------------------------------------------------------------ #

    def set_meta(self, key: str, value: Any) -> None:
        self.conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value)),
        )
        self.conn.commit()

    def get_meta(self, key: str, default: Any = None) -> Any:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def meta(self) -> dict[str, Any]:
        return {key: json.loads(value) for key, value in self.conn.execute("SELECT key, value FROM meta")}

    # ------------------------------------------------------------------ #

    def append_log(self, entries: list[dict[str, Any]], week: int | None = None) -> None:
        if not entries:
            return
        ts = _now()
        self.conn.executemany(
            "INSERT INTO actions_log (ts, week, event, team, status, reason, payload) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    ts,
                    entry.get("week", week),
                    str(entry.get("event", "")),
                    entry.get("team"),
                    entry.get("status"),
                    entry.get("reason"),
                    json.dumps(entry, ensure_ascii=False),
                )
                for entry in entries
            ],
        )
        self.conn.commit()

    def logs(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT ts, week, event, team, status, reason, payload "
            "FROM actions_log ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        return [
            {
                "ts": ts,
                "week": week,
                "event": event,
                "team": team,
                "status": status,
                "reason": reason,
                "payload": json.loads(payload),
            }
            for ts, week, event, team, status, reason, payload in rows
        ]

    # ------------------------------------------------------------------ #
    # Lineups (historique)
    # ------------------------------------------------------------------ #

    def append_draft_event(self, event: dict[str, Any]) -> None:
        """Journalise un événement de draft en direct (on_the_clock, pick...)."""
        payload = {key: value for key, value in event.items() if key != "event"}
        self.conn.execute(
            "INSERT INTO draft_events (ts, kind, payload) VALUES (?, ?, ?)",
            (_now(), str(event.get("event") or "event"), json.dumps(payload)),
        )
        self.conn.commit()

    def draft_events(self, limit: int = 5000) -> list[dict[str, Any]]:
        try:
            rows = self.conn.execute(
                "SELECT id, ts, kind, payload FROM draft_events ORDER BY id LIMIT ?",
                (limit,),
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        out: list[dict[str, Any]] = []
        for event_id, ts, kind, payload in rows:
            item = json.loads(payload or "{}")
            item["event"] = kind
            item["ts"] = ts
            item["id"] = event_id
            out.append(item)
        return out

    def save_lineups(self, season: str, entries: list[dict[str, Any]]) -> None:
        if not entries:
            return
        rows = [
            (season, int(entry["week"]), str(entry["team"]), slot, player_id)
            for entry in entries
            for slot, player_id in entry["slots"].items()
        ]
        if not rows:
            return
        self.conn.executemany(
            "INSERT INTO lineups (season, week, team, slot, player) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(season, week, team, slot) DO UPDATE SET player = excluded.player",
            rows,
        )
        self.conn.commit()

    def load_lineups(self, season: str) -> dict[tuple[int, str], dict[str, int]]:
        out: dict[tuple[int, str], dict[str, int]] = {}
        rows = self.conn.execute(
            "SELECT week, team, slot, player FROM lineups WHERE season = ?", (season,)
        )
        for week, team, slot, player in rows:
            out.setdefault((int(week), team), {})[slot] = player
        return out

    def close(self) -> None:
        self.conn.close()
