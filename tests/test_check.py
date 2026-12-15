"""check-bot : import, constructeur sans argument, erreurs et timings."""

from __future__ import annotations

from pathlib import Path

from bot_league.check import check_bot, format_report

from helpers import make_db

STARTER = Path(__file__).resolve().parents[1] / "examples" / "starter_bot.py"


def test_starter_bot_runs_clean(tmp_path):
    db = make_db(tmp_path / "facts.db")
    result = check_bot(
        f"{STARTER}:StarterBot",
        db=db,
        season="2025-26",
        prior="2024-25",
        days=10,
        teams=2,
        roster={"C": 1, "D": 1, "G": 1, "BN": 1},
        block_network_access=False,
    )
    assert result.ok, format_report(result)
    methods = {call.method for call in result.calls}
    assert {"warm_up", "make_pick", "set_lineup", "take_turn"} <= methods
    assert result.roster_size == 4
    assert result.lineup_slots > 0
    assert result.manifest.name == "starter"
    assert any(row["mine"] for row in result.standings)
    assert "OK" in format_report(result)


def test_errors_are_reported(tmp_path):
    db = make_db(tmp_path / "facts.db")
    bot_file = tmp_path / "bad_bot.py"
    bot_file.write_text(
        "from bot_league.models import Manifest\n"
        "class BadBot:\n"
        "    def manifest(self): return Manifest(name='bad')\n"
        "    def make_pick(self, ctx): raise ValueError('boom')\n"
        "    def take_turn(self, ctx): raise KeyError('nope')\n"
    )
    result = check_bot(
        f"{bot_file}:BadBot", db=db, days=3, teams=2,
        roster={"C": 1, "D": 1, "G": 1, "BN": 1}, block_network_access=False,
    )
    assert result.ok is False
    errors = [call.error for call in result.calls if call.error]
    assert any("ValueError: boom" in error for error in errors)
    assert any("KeyError" in error and "nope" in error for error in errors)
    assert "ÉCHEC" in format_report(result)


def test_constructor_must_take_no_argument(tmp_path):
    db = make_db(tmp_path / "facts.db")
    bot_file = tmp_path / "needs_arg.py"
    bot_file.write_text(
        "class NeedsArg:\n"
        "    def __init__(self, model): self.model = model\n"
    )
    result = check_bot(f"{bot_file}:NeedsArg", db=db, block_network_access=False)
    assert result.ok is False
    assert "sans argument" in (result.error or "")


def test_missing_module(tmp_path):
    result = check_bot(
        "nope.not_a_module:Nope",
        db=tmp_path / "none.db",
        block_network_access=False,
    )
    assert result.ok is False
    assert "import impossible" in (result.error or "")
