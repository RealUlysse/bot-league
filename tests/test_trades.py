from __future__ import annotations

from bot_league.data import load_season
from bot_league.engine import Engine
from bot_league.models import Drop, ProposeTrade, TradeStatus
from bot_league.rules import LeagueRules

from helpers import AcceptingBot, RejectingBot, make_db


def build(tmp_path, *, beta_accepts: bool = True, bot_cls=None) -> Engine:
    db = make_db(tmp_path / "league.db")
    rules = LeagueRules(roster={"C": 1, "D": 1, "G": 1, "BN": 1}, teams=2)
    if bot_cls is not None:
        bots = {"alpha": bot_cls(), "beta": bot_cls()}
    else:
        bots = {
            "alpha": AcceptingBot(),
            "beta": AcceptingBot() if beta_accepts else RejectingBot(),
        }
    engine = Engine(
        data=load_season(db, "2025-26", "2024-25"),
        rules=rules,
        teams={"alpha": "Alpha", "beta": "Beta"},
        bots=bots,
        seed=5,
        data_path=db,
    )
    engine.draft()
    return engine


def owns(team, player_id: int) -> bool:
    return any(slot.player == player_id for slot in team.roster)


def bench_player(team) -> int:
    for slot in team.roster:
        if slot.slot.startswith("BN") and slot.player is not None:
            return slot.player
    raise AssertionError("no bench player")


def test_instant_trade_swaps_bench_players(tmp_path):
    engine = build(tmp_path)
    alpha = engine.state.teams["alpha"]
    beta = engine.state.teams["beta"]
    give = bench_player(alpha)
    get = bench_player(beta)

    status, reason = engine.apply_action(
        "alpha", ProposeTrade(to="beta", give=[give], get=[get])
    )

    assert status == "applied", reason
    assert owns(alpha, get) and not owns(alpha, give)
    assert owns(beta, give) and not owns(beta, get)
    assert engine.state.trades[-1].status == TradeStatus.applied


def test_trade_of_locked_starter_is_pending_until_rollover(tmp_path):
    engine = build(tmp_path)
    alpha = engine.state.teams["alpha"]
    beta = engine.state.teams["beta"]
    give = alpha.lineup["C1"]
    get = beta.lineup["C1"]

    status, reason = engine.apply_action(
        "alpha", ProposeTrade(to="beta", give=[give], get=[get])
    )
    assert status == "queued", reason
    assert owns(alpha, give) and owns(beta, get)
    assert give in alpha.pending_out and get in alpha.pending_in

    frozen, _ = engine.apply_action("alpha", Drop(player=give))
    assert frozen == "rejected"

    engine.apply_queued()

    assert engine.state.trades[-1].status == TradeStatus.applied
    assert owns(alpha, get) and not owns(alpha, give)
    assert owns(beta, give) and not owns(beta, get)
    assert not alpha.pending_out and not alpha.pending_in


def test_declined_trade_changes_nothing_and_caps_daily_proposals(tmp_path):
    engine = build(tmp_path, beta_accepts=False)
    alpha = engine.state.teams["alpha"]
    beta = engine.state.teams["beta"]
    give = bench_player(alpha)
    get = bench_player(beta)

    status, _ = engine.apply_action("alpha", ProposeTrade(to="beta", give=[give], get=[get]))
    assert status == "rejected"
    assert engine.state.trades[-1].status == TradeStatus.cancelled
    assert owns(alpha, give) and owns(beta, get)

    second, reason = engine.apply_action(
        "alpha", ProposeTrade(to="beta", give=[give], get=[get])
    )
    assert second == "rejected"
    assert reason == "one proposal per team per day"


def test_bench_drop_is_immediate(tmp_path):
    engine = build(tmp_path)
    alpha = engine.state.teams["alpha"]
    player_id = bench_player(alpha)

    status, reason = engine.apply_action("alpha", Drop(player=player_id))

    assert status == "applied", reason
    assert not owns(alpha, player_id)
    assert any(card.id == player_id for card in engine.state.free_agents)


def test_locked_starter_drop_applies_now_and_keeps_scoring(tmp_path):
    """A weekly lineup is a scoring snapshot: the drop frees the roster slot
    immediately, the player keeps scoring until the rollover."""
    engine = build(tmp_path)
    alpha = engine.state.teams["alpha"]
    player_id = alpha.lineup["C1"]
    before = alpha.week_skater_points

    status, reason = engine.apply_action("alpha", Drop(player=player_id))

    assert status == "applied", reason
    assert not owns(alpha, player_id)
    assert any(card.id == player_id for card in engine.state.free_agents)
    # The frozen lineup still carries him, so his games keep counting this week.
    assert player_id in alpha.lineup.values()
    assert alpha.week_skater_points == before


def test_a_starter_drop_frees_the_roster_slot(tmp_path):
    engine = build(tmp_path)
    alpha = engine.state.teams["alpha"]
    player_id = alpha.lineup["C1"]
    free_before = sum(1 for slot in alpha.roster if slot.player is None)

    engine.apply_action("alpha", Drop(player=player_id))

    assert sum(1 for slot in alpha.roster if slot.player is None) == free_before + 1


def test_pending_trade_scores_for_old_team_then_applies_at_rollover(tmp_path):
    from datetime import date

    from bot_league.history import verify_results

    engine = build(tmp_path)
    alpha = engine.state.teams["alpha"]
    beta = engine.state.teams["beta"]
    give = alpha.lineup["C1"]
    get = beta.lineup["C1"]

    status, _ = engine.apply_action(
        "alpha", ProposeTrade(to="beta", give=[give], get=[get])
    )
    assert status == "queued"
    assert alpha.lineup["C1"] == give  # lineup figé, toujours l'ancien propriétaire

    while engine.state.current_date is None or engine.state.current_date < date(2025, 10, 13):
        engine.tick()

    lineups = {(e["week"], e["team"]): e["slots"] for e in engine.lineups_log}
    assert lineups[(1, "alpha")]["C1"] == give
    problems = verify_results(
        engine.data,
        engine.rules.scoring,
        engine.rules.goalie_min_appearances,
        engine.state.week_results,
        lineups,
    )
    assert problems == []

    assert owns(alpha, get) and not owns(alpha, give)
    assert owns(beta, give) and not owns(beta, get)
    assert engine.state.trades[-1].status == TradeStatus.applied


def test_pending_trade_is_cancelled_if_roster_changes(tmp_path):
    engine = build(tmp_path)
    alpha = engine.state.teams["alpha"]
    beta = engine.state.teams["beta"]
    give = alpha.lineup["C1"]
    get = beta.lineup["C1"]

    status, _ = engine.apply_action(
        "alpha", ProposeTrade(to="beta", give=[give], get=[get])
    )
    assert status == "queued"

    # Sabotage : le joueur attendu n'est plus dans le roster de beta.
    engine._owned(beta, get).player = None
    engine.apply_queued()

    assert engine.state.trades[-1].status == TradeStatus.cancelled
    assert owns(alpha, give) and not owns(alpha, get)


def test_engine_refuses_trades_in_final_week(tmp_path):
    engine = build(tmp_path)
    alpha = engine.state.teams["alpha"]
    beta = engine.state.teams["beta"]
    give = alpha.lineup["C1"]
    get = beta.lineup["C1"]
    engine.state.week = len(engine.schedule)
    before = len(engine.state.trades)

    status, reason = engine.apply_action(
        "alpha", ProposeTrade(to="beta", give=[give], get=[get])
    )

    assert status == "rejected"
    assert reason == "no rollover left (final week)"
    assert len(engine.state.trades) == before


def test_cancel_pending_season_end_clears_pending(tmp_path):
    engine = build(tmp_path)
    alpha = engine.state.teams["alpha"]
    beta = engine.state.teams["beta"]
    give = alpha.lineup["C1"]
    get = beta.lineup["C1"]

    status, _ = engine.apply_action(
        "alpha", ProposeTrade(to="beta", give=[give], get=[get])
    )
    assert status == "queued"
    assert give in alpha.pending_out and get in alpha.pending_in

    engine.cancel_pending_season_end()

    assert engine.state.trades[-1].status == TradeStatus.cancelled
    assert not alpha.pending_out and not alpha.pending_in
    assert owns(alpha, give) and owns(beta, get)


def _slot(team, slot_id):
    return next(slot.player for slot in team.roster if slot.slot == slot_id)


def test_multi_player_trade_with_responder_drop(tmp_path):
    from bot_league.bots.naive import NaiveBot

    engine = build(tmp_path, bot_cls=NaiveBot)
    alpha = engine.state.teams["alpha"]
    beta = engine.state.teams["beta"]
    give = [_slot(alpha, "D1"), _slot(alpha, "BN1")]
    get = [_slot(beta, "C1")]

    status, reason = engine.apply_action(
        "alpha", ProposeTrade(to="beta", give=give, get=get)
    )
    assert status == "queued", reason
    trade = engine.state.trades[-1]
    assert trade.drop_frm == []
    assert len(trade.drop_to) == 1

    engine.apply_queued()

    assert trade.status == TradeStatus.applied
    assert owns(alpha, get[0])
    assert owns(beta, give[0]) and owns(beta, give[1])
    dropped = trade.drop_to[0]
    assert not owns(beta, dropped)
    assert any(card.id == dropped for card in engine.state.free_agents)


def test_unequal_trade_requires_responder_drop(tmp_path):
    engine = build(tmp_path)  # AcceptingBot accepte sans drop
    alpha = engine.state.teams["alpha"]
    beta = engine.state.teams["beta"]
    give = [_slot(alpha, "D1"), _slot(alpha, "BN1")]
    get = [_slot(beta, "C1")]

    status, reason = engine.apply_action(
        "alpha", ProposeTrade(to="beta", give=give, get=get)
    )

    assert status == "rejected"
    assert "counterparty must drop" in (reason or "")


def test_proposer_drop_is_required_when_unequal(tmp_path):
    engine = build(tmp_path)
    alpha = engine.state.teams["alpha"]
    beta = engine.state.teams["beta"]
    give = [_slot(alpha, "C1")]
    get = [_slot(beta, "D1"), _slot(beta, "BN1")]

    status, reason = engine.apply_action(
        "alpha", ProposeTrade(to="beta", give=give, get=get)
    )
    assert status == "rejected"
    assert "proposer must drop" in (reason or "")


def test_proposer_drop_allows_unequal_trade(tmp_path):
    engine = build(tmp_path)
    alpha = engine.state.teams["alpha"]
    beta = engine.state.teams["beta"]
    give = [_slot(alpha, "C1")]
    get = [_slot(beta, "D1"), _slot(beta, "BN1")]
    drop = [_slot(alpha, "BN1")]

    status, reason = engine.apply_action(
        "alpha", ProposeTrade(to="beta", give=give, get=get, drop=drop)
    )
    assert status == "queued", reason

    engine.apply_queued()

    assert owns(alpha, get[0]) and owns(alpha, get[1])
    assert owns(beta, give[0])
    assert not owns(alpha, drop[0])
