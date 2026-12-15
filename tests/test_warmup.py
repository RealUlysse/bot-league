"""Le warm-up du draft : une fois, avant le premier pick, avec un délai large."""

from __future__ import annotations

from bot_league.bots.naive import NaiveBot
from bot_league.data import load_season
from bot_league.engine import Engine
from bot_league.models import DraftPick
from bot_league.rules import LeagueRules

from helpers import make_db


class WarmBot(NaiveBot):
    def __init__(self):
        super().__init__()
        self.events: list[str] = []

    def warm_up(self, ctx) -> None:
        ctx.workspace.mkdir(parents=True, exist_ok=True)
        (ctx.workspace / "ready").write_text("ok")
        self.events.append("warm_up")

    def make_pick(self, ctx) -> DraftPick:
        self.events.append("pick")
        return super().make_pick(ctx)


def build(tmp_path):
    db = make_db(tmp_path / "league.db")
    data = load_season(db, "2025-26", "2024-25")
    bot = WarmBot()
    engine = Engine(
        data=data,
        rules=LeagueRules(roster={"C": 1, "D": 1, "G": 1, "BN": 1}, teams=2),
        teams={"alpha": "Alpha", "beta": "Beta"},
        bots={"alpha": bot, "beta": NaiveBot()},
        seed=5,
        data_path=db,
        workspace_root=tmp_path / "workspaces",
    )
    return engine, bot


def test_warm_up_runs_once_before_the_first_pick(tmp_path):
    engine, bot = build(tmp_path)

    engine.draft()

    assert bot.events.count("warm_up") == 1
    assert bot.events[0] == "warm_up"
    assert "pick" in bot.events
    assert (tmp_path / "workspaces" / "alpha" / "ready").exists()
    assert "alpha" in engine.warm_up_timings
    assert engine.warm_up_timings.keys() == {"alpha"}


def test_the_workspace_is_the_same_in_every_context(tmp_path):
    engine, _ = build(tmp_path)
    seen: dict[str, object] = {}

    class SpyBot(NaiveBot):
        def warm_up(self, ctx) -> None:
            seen["warm_up"] = ctx.workspace

        def make_pick(self, ctx) -> DraftPick:
            seen.setdefault("pick", ctx.workspace)
            return super().make_pick(ctx)

    engine.bots["alpha"] = SpyBot()
    engine.draft()

    expected = tmp_path / "workspaces" / "alpha"
    assert seen["warm_up"] == expected
    assert seen["pick"] == expected


def test_warm_up_has_its_own_generous_timeout(tmp_path):
    engine, _ = build(tmp_path)
    assert engine.rules.warm_up_timeout_s == 600

    class SlowWarmBot(WarmBot):
        def warm_up(self, ctx) -> None:
            ctx.workspace.mkdir(parents=True, exist_ok=True)
            (ctx.workspace / "deadline").write_text(str(ctx.deadline - ctx.now))
            super().warm_up(ctx)

    engine.bots["alpha"] = SlowWarmBot()
    engine.draft()
    seconds = (tmp_path / "workspaces" / "alpha" / "deadline").read_text()
    assert seconds.startswith("0:10:00")
