from __future__ import annotations

import sqlite3
from pathlib import Path

from bot_league.bots.naive import NaiveBot
from bot_league.models import RespondTrade

SCHEMA = """
CREATE TABLE players (
  player_id INTEGER PRIMARY KEY, name TEXT, kind TEXT, position TEXT,
  age INTEGER, team TEXT, updated_at TEXT
);
CREATE TABLE api_rosters (
  season TEXT, team TEXT, nhl_player_id INTEGER, first_name TEXT,
  last_name TEXT, position TEXT, sweater INTEGER, birth_date TEXT
);
CREATE TABLE skater_games (
  player_id INTEGER, game_id TEXT, season TEXT, game_date TEXT, team TEXT,
  opponent TEXT, home INTEGER, g INTEGER, a INTEGER, ppp INTEGER,
  sog INTEGER, hits INTEGER, blocks INTEGER, toi_seconds INTEGER,
  PRIMARY KEY (player_id, game_id)
);
CREATE TABLE goalie_games (
  player_id INTEGER, game_id TEXT, season TEXT, game_date TEXT, team TEXT,
  opponent TEXT, home INTEGER, wins INTEGER, ga INTEGER, sv INTEGER,
  shutouts INTEGER, toi_seconds INTEGER,
  PRIMARY KEY (player_id, game_id)
);
CREATE TABLE team_games (
  team TEXT, game_id TEXT, season TEXT, game_date TEXT, opponent TEXT,
  home INTEGER, PRIMARY KEY (team, game_id)
);
CREATE TABLE player_availability (
  player_id INTEGER PRIMARY KEY, status TEXT, expected_return TEXT,
  source TEXT, note TEXT, updated_at TEXT
);
CREATE TABLE player_availability_override (
  player_id INTEGER PRIMARY KEY, status TEXT, expected_return TEXT,
  note TEXT, updated_at TEXT
);
CREATE TABLE player_availability_history (
  player_id INTEGER NOT NULL, start_date TEXT NOT NULL, end_date TEXT NOT NULL,
  status TEXT NOT NULL, source TEXT NOT NULL,
  PRIMARY KEY (player_id, start_date, source)
);
"""


class AcceptingBot(NaiveBot):
    def respond_trade(self, ctx) -> RespondTrade:
        return RespondTrade(offer_id=ctx.offer.id, accept=True)


class RejectingBot(NaiveBot):
    def respond_trade(self, ctx) -> RespondTrade:
        return RespondTrade(offer_id=ctx.offer.id, accept=False)


def make_db(path: Path) -> Path:
    players = []
    positions = {}
    for i in range(6):
        players.append((1001 + i, f"C{i}", "skater", "F", "AAA"))
        positions[1001 + i] = "C"
    for i in range(4):
        players.append((2001 + i, f"D{i}", "skater", "D", "AAA"))
        positions[2001 + i] = "D"
    for i in range(4):
        players.append((3001 + i, f"G{i}", "goalie", "G", "AAA"))
        positions[3001 + i] = "G"

    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    conn.executemany(
        "INSERT INTO players VALUES (?,?,?,?,?,?,?)",
        [(pid, name, kind, pos, 25, "AAA", "2025-01-01") for pid, name, kind, pos, _ in players],
    )
    conn.executemany(
        "INSERT INTO api_rosters VALUES (?,?,?,?,?,?,?,?)",
        [
            ("2025-26", "AAA", pid, name, "", positions[pid], 1, "1999-01-01")
            for pid, name, _, _, _ in players
        ],
    )

    dates = ["2025-10-07", "2025-10-09", "2025-10-14", "2025-10-16"]
    for index, day in enumerate(dates):
        game_id = f"G{index}"
        for team in ("AAA", "BBB"):
            conn.execute(
                "INSERT INTO team_games VALUES (?,?,?,?,?,?)",
                (team, f"{game_id}{team}", "2025-26", day, "BBB" if team == "AAA" else "AAA", 1),
            )

    for season in ("2024-25", "2025-26"):
        for pid, name, kind, _, _ in players:
            for index, day in enumerate(dates):
                game_id = f"{season}-{pid}-{index}"
                if kind == "goalie":
                    conn.execute(
                        "INSERT INTO goalie_games VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (pid, game_id, season, day, "AAA", "BBB", 1, 1, 2, 25, 0, 3600),
                    )
                else:
                    base = (pid % 10) + 1
                    conn.execute(
                        "INSERT INTO skater_games VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (pid, game_id, season, day, "AAA", "BBB", 1, base, base, 1, 3, 2, 1, 1200),
                    )
    conn.commit()
    conn.close()
    return path
