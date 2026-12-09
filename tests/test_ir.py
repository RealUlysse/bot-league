from __future__ import annotations

from bot_league.bots.naive import NaiveBot
from bot_league.data import load_season
from bot_league.engine import Engine
from bot_league.models import ActivateFromIR, Pickup, PlaceOnIR
from bot_league.rules import LeagueRules, slot_position

from helpers import make_db


def build(tmp_path) -> Engine:
    db = make_db(tmp_path / "league.db")
    engine = Engine(
        data=load_season(db, "2025-26", "2024-25"),
        rules=LeagueRules(roster={"C": 1, "D": 1, "G": 1, "BN": 1, "IR": 1}, teams=2),
        teams={"alpha": "Alpha", "beta": "Beta"},
        bots={"alpha": NaiveBot(), "beta": NaiveBot()},
        seed=5,
        data_path=db,
    )
    engine.draft()
    return engine


def bench_slot(team):
    return next(
        slot
        for slot in team.roster
        if slot.player is not None and slot_position(slot.slot) == "BN"
    )


def on_ir(team, player_id: int) -> bool:
    return any(
        slot.player == player_id and slot_position(slot.slot) == "IR"
        for slot in team.roster
    )


def test_injured_free_agent_is_placed_on_ir(tmp_path):
    engine = build(tmp_path)
    alpha = engine.state.teams["alpha"]
    free_agent = engine.state.free_agents[0]
    engine.data.players[free_agent.id].status = "ir"
    free_agent.status = "ir"
    bench = bench_slot(alpha)

    status, reason = engine._apply_pickup(
        "alpha", Pickup(add=free_agent.id, drop=bench.player)
    )

    assert status == "applied", reason
    assert on_ir(alpha, free_agent.id)


def test_place_on_ir(tmp_path):
    engine = build(tmp_path)
    alpha = engine.state.teams["alpha"]
    bench = bench_slot(alpha)
    player_id = bench.player
    engine.data.players[player_id].status = "ir"

    status, reason = engine.apply_action("alpha", PlaceOnIR(player=player_id))
    assert status == "applied", reason
    assert on_ir(alpha, player_id)

    again, _ = engine.apply_action("alpha", PlaceOnIR(player=player_id))
    assert again == "rejected"


def test_place_on_ir_requires_injured_status(tmp_path):
    engine = build(tmp_path)
    alpha = engine.state.teams["alpha"]
    bench = bench_slot(alpha)
    engine.data.players[bench.player].status = "ok"

    status, reason = engine.apply_action("alpha", PlaceOnIR(player=bench.player))
    assert status == "rejected"
    assert reason == "player is not on IR status"


def test_activate_from_ir_with_free_slot(tmp_path):
    engine = build(tmp_path)
    alpha = engine.state.teams["alpha"]
    bench = bench_slot(alpha)
    player_id = bench.player
    engine.data.players[player_id].status = "ir"
    assert engine.apply_action("alpha", PlaceOnIR(player=player_id))[0] == "applied"

    engine.data.players[player_id].status = "ok"
    status, reason = engine.apply_action("alpha", ActivateFromIR(player=player_id))
    assert status == "applied", reason
    assert not on_ir(alpha, player_id)
    assert engine._owned(alpha, player_id) is not None


def test_activate_from_ir_with_drop_when_full(tmp_path):
    engine = build(tmp_path)
    alpha = engine.state.teams["alpha"]
    bench = bench_slot(alpha)
    player_id = bench.player
    engine.data.players[player_id].status = "ir"
    assert engine.apply_action("alpha", PlaceOnIR(player=player_id))[0] == "applied"

    # Roster non-IR plein : on ajoute un FA sans drop.
    free_agent = engine.state.free_agents[0]
    status, reason = engine._apply_pickup("alpha", Pickup(add=free_agent.id))
    assert status == "applied", reason
    assert engine._owned(alpha, free_agent.id) is not None

    engine.data.players[player_id].status = "ok"
    status, reason = engine.apply_action(
        "alpha", ActivateFromIR(player=player_id, drop=free_agent.id)
    )
    assert status == "applied", reason
    assert not on_ir(alpha, player_id)
    assert engine._owned(alpha, free_agent.id) is None
    assert any(card.id == free_agent.id for card in engine.state.free_agents)


def player_in(team, slot_id):
    return next(slot.player for slot in team.roster if slot.slot == slot_id)


def test_unequal_trade_needs_no_drop_with_free_slot_from_ir(tmp_path):
    from bot_league.models import ProposeTrade, TradeStatus

    engine = build(tmp_path)
    alpha = engine.state.teams["alpha"]
    beta = engine.state.teams["beta"]

    # beta place un joueur de banc sur IR -> un slot non-IR se libère.
    bench = bench_slot(beta)
    engine.data.players[bench.player].status = "ir"
    assert engine.apply_action("beta", PlaceOnIR(player=bench.player))[0] == "applied"

    give = [player_in(alpha, "D1"), player_in(alpha, "BN1")]
    get = [player_in(beta, "C1")]
    status, reason = engine.apply_action(
        "alpha", ProposeTrade(to="beta", give=give, get=get)
    )

    assert status == "queued", reason
    trade = engine.state.trades[-1]
    assert trade.drop_to == []
    engine.apply_queued()
    assert trade.status == TradeStatus.applied
