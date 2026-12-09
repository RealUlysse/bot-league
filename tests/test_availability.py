from __future__ import annotations

import sqlite3

from bot_league.availability import normalize_name, parse_snapshot
from bot_league.data import (
    load_availability,
    load_historical_availability,
    load_player_info,
)

from helpers import make_db

HTML = """
<table>
  <tr><th>NAME</th><th>POS</th><th>EST. RETURN DATE</th><th>STATUS</th><th>COMMENT</th></tr>
  <tr><td>Ryan Strome</td><td>C</td><td>Nov 13</td><td>Out</td><td>note</td></tr>
  <tr><td>Radko Gudas</td><td>D</td><td>Nov 13</td><td>Injured Reserve</td><td></td></tr>
  <tr><td>Test Player</td><td>LW</td><td></td><td>Day-To-Day</td><td></td></tr>
</table>
"""


def test_parse_espn_injuries_snapshot():
    records = parse_snapshot(HTML)
    statuses = {normalize_name(r["name"]): r["status"] for r in records}
    assert statuses["ryan strome"] == "injured"
    assert statuses["radko gudas"] == "ir"
    assert statuses["test player"] == "dtd"


def test_normalize_name_handles_accents():
    assert normalize_name("Victor Östman") == "victor ostman"
    assert normalize_name("J.T. Miller") == "j t miller"


def test_manual_override_wins_over_espn(tmp_path):
    db = make_db(tmp_path / "hockey.db")
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO player_availability VALUES (1001, 'dtd', NULL, 'espn', NULL, NULL)"
    )
    conn.execute(
        "INSERT INTO player_availability_override VALUES (1001, 'ir', NULL, NULL, NULL)"
    )
    conn.commit()
    conn.close()

    assert load_availability(db)[1001] == "ir"
    assert load_player_info(db)[1001].status == "ir"


def test_historical_availability_maps_status(tmp_path):
    db = make_db(tmp_path / "hockey.db")
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO player_availability_history "
        "VALUES (1001, '2025-11-01', '2025-11-01', 'out', 'daily')"
    )
    conn.commit()
    conn.close()

    assert load_historical_availability(db, "2025-11-01")[1001] == "injured"
    assert load_historical_availability(db, "2025-11-02") == {}
