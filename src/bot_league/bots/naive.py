"""Bot de référence : classement naïf par points bruts de la saison précédente.

Il calcule lui-même ses points à partir des stats brutes et des poids de
scoring exposés dans ``ctx.league.rules``. Aucune métrique fournie par le
moteur n'est utilisée.
"""

from __future__ import annotations

from pathlib import Path

from bot_league.models import (
    ActivateFromIR,
    DraftContext,
    DraftPick,
    LineupContext,
    Manifest,
    Pass,
    Pickup,
    PlaceOnIR,
    ProposeTrade,
    RespondTrade,
    SetLineup,
    TradeContext,
    TurnContext,
)
from bot_league.rules import active_slots, slot_position
from bot_league.sdk import Snapshot


def previous_season(season: str) -> str:
    start, end = season.split("-")
    return f"{int(start) - 1}-{(int(end) - 1) % 100:02d}"


class NaiveBot:
    def __init__(self, prior: str | None = None):
        self.prior = prior
        self._snapshot: Snapshot | None = None
        self._snapshot_path: Path | None = None
        self._rank: dict[int, float] | None = None
        self._rank_date = None
        self._move_day = None
        self._trade_day = None

    def manifest(self) -> Manifest:
        return Manifest(
            name="naive",
            version="0.1",
            notes="ranks players by previous-season raw fantasy points",
        )

    # ------------------------------------------------------------------ #

    def _snap(self, ctx) -> Snapshot:
        path = Path(ctx.data_path)
        if self._snapshot is None or self._snapshot_path != path:
            self._snapshot = Snapshot(path)
            self._snapshot_path = path
            self._rank = None
            self._rank_date = None
        return self._snapshot

    @staticmethod
    def _value(stats: dict[str, float], scoring: dict[str, float]) -> float:
        if stats.get("kind") == "goalie":
            return (
                stats["wins"] * scoring["W"]
                + stats["ga"] * scoring["GA"]
                + stats["sv"] * scoring["SV"]
                + stats["shutouts"] * scoring["SHO"]
            )
        return (
            stats["g"] * scoring["G"]
            + stats["a"] * scoring["A"]
            + stats["ppp"] * scoring["PPP"]
            + stats["sog"] * scoring["SOG"]
            + stats["hits"] * scoring["HIT"]
            + stats["blocks"] * scoring["BLK"]
        )

    def _ranking(self, ctx) -> dict[int, float]:
        current_date = ctx.league.current_date
        if self._rank is not None and self._rank_date == current_date:
            return self._rank
        scoring = ctx.league.rules.scoring
        snap = self._snap(ctx)
        prior = self.prior or previous_season(ctx.league.season)
        prior_totals = snap.player_totals(prior)
        until = current_date.isoformat() if current_date else None
        current_totals = (
            snap.player_totals_until(ctx.league.season, until) if until else {}
        )

        rank: dict[int, float] = {}
        for player_id in set(prior_totals) | set(current_totals):
            current = current_totals.get(player_id)
            if current and current.get("gp", 0) >= 5:
                value = self._value(current, scoring)
            else:
                previous = prior_totals.get(player_id)
                value = self._value(previous, scoring) if previous else float("-inf")
            rank[player_id] = value
        self._rank = rank
        self._rank_date = current_date
        return rank

    def _fits(self, ctx, player_id: int, positions: list[str]) -> bool:
        for slot in ctx.me.roster:
            if slot.player is not None:
                continue
            position = slot_position(slot.slot)
            if position == "BN":
                return True
            if position == "IR":
                continue
            if position in positions:
                return True
        return False

    # ------------------------------------------------------------------ #

    def update_model(self, ctx) -> None:
        return None

    def set_draft_board(self, ctx: DraftContext) -> list[int]:
        return []

    def make_pick(self, ctx: DraftContext) -> DraftPick:
        rank = self._ranking(ctx)
        eligible = [card for card in ctx.available if self._fits(ctx, card.id, card.positions)]
        pool = eligible or ctx.available
        best = max(pool, key=lambda card: rank.get(card.id, float("-inf")))
        return DraftPick(player=best.id)

    def take_turn(self, ctx: TurnContext) -> Pass | Pickup | ProposeTrade:
        # Lundi : pickup / échange de banc, avant le set_lineup.
        if ctx.day.weekday() == 0 and self._move_day != ctx.day:
            return self._monday_action(ctx)
        # Mercredi : tentative d'échange titulaire-titulaire (file pending).
        if ctx.day.weekday() == 2 and self._trade_day != ctx.day:
            return self._wednesday_trade(ctx)
        return Pass()

    def _monday_action(
        self, ctx: TurnContext
    ) -> Pass | Pickup | ProposeTrade | PlaceOnIR | ActivateFromIR:
        rank = self._ranking(ctx)
        owned = [(slot, slot.player) for slot in ctx.me.roster if slot.player is not None]

        free_ir = any(
            slot.player is None and slot_position(slot.slot) == "IR"
            for slot in ctx.me.roster
        )
        if free_ir:
            for slot, player_id in owned:
                if slot_position(slot.slot) == "IR":
                    continue
                if ctx.statuses.get(player_id) == "ir":
                    self._move_day = ctx.day
                    return PlaceOnIR(player=player_id)

        healthy_ir = [
            player_id
            for slot, player_id in owned
            if slot_position(slot.slot) == "IR"
            and ctx.statuses.get(player_id, "ok") != "ir"
        ]
        if healthy_ir:
            free_non_ir = any(
                slot.player is None and slot_position(slot.slot) != "IR"
                for slot in ctx.me.roster
            )
            if free_non_ir:
                self._move_day = ctx.day
                return ActivateFromIR(player=healthy_ir[0])
            bench = [
                player_id
                for slot, player_id in owned
                if slot_position(slot.slot) == "BN"
            ]
            if bench:
                self._move_day = ctx.day
                drop = min(bench, key=lambda pid: rank.get(pid, float("-inf")))
                return ActivateFromIR(player=healthy_ir[0], drop=drop)

        capacity = sum(
            count for position, count in ctx.league.rules.roster.items() if position != "IR"
        )
        bench = [
            (slot, pid) for slot, pid in owned if slot_position(slot.slot) == "BN"
        ]
        non_ir = [(slot, pid) for slot, pid in owned if slot_position(slot.slot) != "IR"]

        # 1. Agent libre : le meilleur disponible contre le pire du banc.
        if ctx.league.free_agents:
            best = max(ctx.league.free_agents, key=lambda card: rank.get(card.id, float("-inf")))
            best_value = rank.get(best.id, float("-inf"))
            if best_value != float("-inf"):
                if len(non_ir) < capacity:
                    self._move_day = ctx.day
                    return Pickup(add=best.id)
                if bench:
                    worst_pid = min(bench, key=lambda item: rank.get(item[1], float("-inf")))[1]
                    if best_value > rank.get(worst_pid, float("-inf")) + 1.0:
                        self._move_day = ctx.day
                        return Pickup(add=best.id, drop=worst_pid)

        # 2. Échange volontairement naïf : donne son pire banc contre le meilleur
        #    banc d'une autre équipe s'il est nettement meilleur.
        if bench:
            worst_pid = min(bench, key=lambda item: rank.get(item[1], float("-inf")))[1]
            worst_value = rank.get(worst_pid, float("-inf"))
            target = None
            for other_id, other in ctx.league.teams.items():
                if other_id == ctx.me.id:
                    continue
                other_bench = [
                    (slot, slot.player)
                    for slot in other.roster
                    if slot.player is not None and slot_position(slot.slot) == "BN"
                ]
                if not other_bench:
                    continue
                candidate = max(
                    other_bench, key=lambda item: rank.get(item[1], float("-inf"))
                )[1]
                candidate_value = rank.get(candidate, float("-inf"))
                if candidate_value > worst_value + 10 and (
                    target is None or candidate_value > target[1]
                ):
                    target = (other_id, candidate_value, candidate)
            if target is not None:
                self._move_day = ctx.day
                return ProposeTrade(to=target[0], give=[worst_pid], get=[target[2]])

        return Pass()

    def _wednesday_trade(self, ctx: TurnContext) -> Pass | ProposeTrade:
        """Échange titulaire-titulaire de même position (mène à `accepted_pending`)."""
        rank = self._ranking(ctx)
        by_position: dict[str, list[int]] = {}
        for slot in ctx.me.roster:
            if slot.player is None:
                continue
            position = slot_position(slot.slot)
            if position in ("C", "LW", "RW", "D", "G"):
                by_position.setdefault(position, []).append(slot.player)

        best: tuple[str, float, int, int] | None = None
        for position, players in by_position.items():
            worst = min(players, key=lambda pid: rank.get(pid, float("-inf")))
            worst_value = rank.get(worst, float("-inf"))
            for other_id, other in ctx.league.teams.items():
                if other_id == ctx.me.id:
                    continue
                theirs = [
                    slot.player
                    for slot in other.roster
                    if slot.player is not None and slot_position(slot.slot) == position
                ]
                if not theirs:
                    continue
                candidate = max(theirs, key=lambda pid: rank.get(pid, float("-inf")))
                gain = rank.get(candidate, float("-inf")) - worst_value
                if gain > 10 and (best is None or gain > best[1]):
                    best = (other_id, gain, worst, candidate)

        if best is not None:
            self._trade_day = ctx.day
            return ProposeTrade(to=best[0], give=[best[2]], get=[best[3]])
        return Pass()

    def respond_trade(self, ctx: TradeContext) -> RespondTrade:
        offer = ctx.offer
        team = ctx.me
        capacity = sum(
            count for position, count in ctx.league.rules.roster.items() if position != "IR"
        )

        def owned_slot(other_team, player_id):
            for slot in other_team.roster:
                if slot.player == player_id:
                    return slot
            return None

        def non_ir(other_team, player_id: int) -> int:
            slot = owned_slot(other_team, player_id)
            if slot is None or slot_position(slot.slot) == "IR":
                return 0
            return 1

        proposer = ctx.league.teams.get(offer.frm)
        incoming = (
            sum(non_ir(proposer, pid) for pid in offer.give)
            if proposer is not None
            else len(offer.give)
        )
        outgoing = sum(non_ir(team, pid) for pid in offer.get)
        current = sum(
            1
            for slot in team.roster
            if slot.player is not None and slot_position(slot.slot) != "IR"
        )
        need = max(0, current - outgoing + incoming - capacity)

        if need <= 0:
            return RespondTrade(offer_id=offer.id, accept=True)
        rank = self._ranking(ctx)
        bench = [
            slot.player
            for slot in team.roster
            if slot.player is not None and slot_position(slot.slot) == "BN"
        ]
        if len(bench) < need:
            return RespondTrade(offer_id=offer.id, accept=False)
        drops = sorted(bench, key=lambda pid: rank.get(pid, float("-inf")))[:need]
        return RespondTrade(offer_id=offer.id, accept=True, drop=drops)

    def set_lineup(self, ctx: LineupContext) -> SetLineup:
        rank = self._ranking(ctx)
        positions = self._snap(ctx).players()
        owned = [slot.player for slot in ctx.me.roster if slot.player is not None]
        owned.sort(key=lambda pid: rank.get(pid, float("-inf")), reverse=True)
        slots: dict[str, int] = {}
        used: set[int] = set()
        for slot_id in active_slots(ctx.league.rules.roster):
            position = slot_position(slot_id)
            for player_id in owned:
                if player_id in used:
                    continue
                info = positions.get(player_id)
                if info and position in info.positions:
                    slots[slot_id] = player_id
                    used.add(player_id)
                    break
        return SetLineup(slots=slots)
