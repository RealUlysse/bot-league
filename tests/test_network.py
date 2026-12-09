"""The network guard has to be tested in a separate process.

An audit hook cannot be removed once installed, so a test that installs it in
the pytest process would break every later test that opens a socket (the viewer
tests start an HTTP server).
"""

import os
import subprocess
import sys
import textwrap
from pathlib import Path

TESTS = str(Path(__file__).resolve().parent)


def _run(code: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    # The spawned runner inherits this too, so the helper bot stays importable.
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [TESTS, env.get("PYTHONPATH")]))
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
    )


def test_a_bot_cannot_open_a_socket():
    result = _run(
        """
        import socket
        from bot_league.network import block_network

        block_network()
        try:
            socket.socket()
        except PermissionError as exc:
            print("blocked:", exc)
        else:
            raise SystemExit("socket was allowed")
        """
    )
    assert result.returncode == 0, result.stderr
    assert "blocked:" in result.stdout
    assert "no network access" in result.stdout


def test_a_bot_cannot_fetch_a_url():
    result = _run(
        """
        import urllib.request
        from bot_league.network import block_network

        block_network()
        # urlopen wraps the audit failure in URLError, which is an OSError.
        try:
            urllib.request.urlopen("http://127.0.0.1:9/", timeout=1)
        except OSError as exc:
            print("blocked:", exc)
        else:
            raise SystemExit("urlopen was allowed")
        """
    )
    assert result.returncode == 0, result.stderr
    assert "blocked:" in result.stdout
    assert "no network access" in result.stdout


def test_reading_the_snapshot_still_works(tmp_path):
    facts = tmp_path / "facts.db"
    facts.write_bytes(b"")
    result = _run(
        f"""
        from bot_league.network import block_network

        block_network()
        with open({str(facts)!r}, "rb") as handle:
            handle.read()
        print("local read ok")
        """
    )
    assert result.returncode == 0, result.stderr
    assert "local read ok" in result.stdout


def test_the_runner_turns_a_network_call_into_a_skip():
    """A bot that reaches for the web is skipped, not fatal for the engine."""
    result = _run(
        """
        import socket
        from bot_league.runner import InProcessRunner

        class Rogue:
            def take_turn(self, ctx):
                socket.socket()
                return "should not happen"

        print("result:", InProcessRunner().call(Rogue().take_turn, None, 5, "pass"))
        """
    )
    assert result.returncode == 0, result.stderr
    assert "result: pass" in result.stdout
    assert "no network access" in result.stderr


def test_the_subprocess_runner_blocks_the_network_too():
    result = _run(
        """
        from bot_league.runner import SubprocessRunner
        from rogue_bot import RogueBot

        runner = SubprocessRunner()
        print("result:", runner.call(RogueBot().take_turn, None, 20, "pass"))
        """
    )
    assert result.returncode == 0, result.stderr
    assert "result: pass" in result.stdout
    assert "no network access" in result.stderr
