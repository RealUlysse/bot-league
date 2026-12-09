from __future__ import annotations

import json
import sys
from pathlib import Path

from bot_league.audit import audit, write_report

TESTS = str(Path(__file__).resolve().parent)
if TESTS not in sys.path:
    sys.path.insert(0, TESTS)


def test_a_clean_bot_passes():
    report = audit("bot_league.bots.naive")
    assert report.verdict == "clean", [f.as_dict() for f in report.findings]
    assert len(report.code_sha256) == 64
    assert report.files, "the bot's own files are listed"


def test_a_network_import_is_flagged():
    report = audit("rogue_bot")
    rules = {finding.rule for finding in report.findings}
    assert "network" in rules
    assert report.verdict == "review"


def test_the_report_carries_no_source(tmp_path):
    """The organizer gets a verdict, never the code."""
    out = tmp_path / "audit.json"
    write_report(audit("rogue_bot"), out)
    payload = out.read_text()
    assert "class RogueBot" not in payload
    assert "def take_turn" not in payload
    data = json.loads(payload)
    assert set(data) == {
        "module",
        "verdict",
        "code_sha256",
        "files",
        "findings",
        "rules",
    }


def test_the_hash_ties_a_verdict_to_a_version(tmp_path):
    first = audit("rogue_bot").code_sha256
    assert first == audit("rogue_bot").code_sha256, "deterministic"
    assert audit("bot_league.bots.naive").code_sha256 != first
