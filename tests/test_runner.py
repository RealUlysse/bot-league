from __future__ import annotations

from bot_league.bots.naive import NaiveBot
from bot_league.runner import SubprocessRunner


def test_subprocess_runner_executes_a_bot_method():
    bot = NaiveBot()
    result = SubprocessRunner().call(bot.set_draft_board, None, 60, ["fallback"])
    assert result == []
