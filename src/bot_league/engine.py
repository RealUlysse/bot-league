"""Moteur de ligue : draft, tick quotidien, lineup hebdomadaire, matchups.

Le tick est quotidien : il règle les matchs du jour dans les totaux de la
semaine, fait tourner les bots une fois par jour, et clôt la semaine le lundi.
"""

from __future__ import annotations

import hashlib
import random
import time
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from .data import (
    SeasonData,
    load_availability,
    load_historical_availability,
    truncate_weeks,
)
from .models import (
    DraftContext,
    DraftPick,
    Drop,
    PlaceOnIR,
    ActivateFromIR,
    LeagueState,
    LineupContext,
    ModelUpdateContext,
    Pass,
    Pickup,
    PlayerCard,
    ProposeTrade,
    RespondTrade,
    SetLineup,
    Slot,
    TeamState,
    Trade,
    TradeContext,
    TradeOffer,
    TradeStatus,
    TurnContext,
    WarmUpContext,
)
from .rules import (
    LeagueRules,
    active_slots,
    draft_rounds,
    slot_accepts,
    slot_ids,
    slot_position,
)
from .runner import InProcessRunner
from .scoring import goalie_points, skater_points


class Engine:
    def __init__(
        self,
        *,
        data: SeasonData,
        rules: LeagueRules,
        teams: dict[str, str] | None = None,
        bots: dict[str, Any] | None = None,
        runner: InProcessRunner | None = None,
        seed: int = 42,
        data_path: str | Path | None = None,
        weeks: int | None = None,
        state: LeagueState | None = None,
        workspace_root: str | Path = "workspaces",
        availability: str = "current",
    ):
        self.data = data
        self.rules = rules
        self.bots = bots or {}
        self.runner = runner or InProcessRunner()
        self.seed = seed
        self.rng = random.Random(seed)
        self.data_path = Path(data_path) if data_path else Path("")
        self.workspace_root = Path(workspace_root)
        self.availability = availability
        self.snapshot_id = hashlib.sha1(
            f"{data.season}:{seed}:{data_path}".encode()
        ).hexdigest()[:12]
        self.log: list[dict[str, Any]] = []
        self.lineups_log: list[dict[str, Any]] = []
        self.warm_up_timings: dict[str, float] = {}
        self.state = state if state is not None else self._initial_state(teams or {})
        self.state.rules = rules
        self._fa_index: dict[int, PlayerCard] = {card.id: card for card in self.state.free_agents}
        if weeks is not None:
            # `weeks` is the length of the *season*, not of the matchup
            # schedule: cutting only the schedule left the season running to the
            # end of the data, with weeks past the cut playing no matchups.
            truncate_weeks(self.data, weeks)
        self.schedule = self._build_schedule(list(self.state.teams))
        self._prior_rank: dict[int, float] | None = None
        self.refresh_statuses()

    # ------------------------------------------------------------------ #
    # Init
    # ------------------------------------------------------------------ #

    def _initial_state(self, teams: dict[str, str]) -> LeagueState:
        team_states: dict[str, TeamState] = {}
        for team_id, name in teams.items():
            team_states[team_id] = TeamState(
                id=team_id,
                name=name,
                roster=[Slot(slot=s) for s in slot_ids(self.rules.roster)],
            )
        cards = [self._card(player_id) for player_id in sorted(self.data.players)]
        start = self.data.game_dates[0] - timedelta(days=1) if self.data.game_dates else None
        return LeagueState(
            season=self.data.season,
            current_date=start,
            rules=self.rules,
            teams=team_states,
            free_agents=cards,
            standings=list(team_states),
        )

    def _card(self, player_id: int) -> PlayerCard:
        info = self.data.players[player_id]
        return PlayerCard(
            id=player_id,
            name=info.name,
            nhl_team=info.team,
            positions=list(info.positions),
            status=info.status,
        )

    def _build_schedule(self, teams: list[str]) -> list[list[tuple[str, str]]]:
        n = len(teams)
        if n < 2:
            raise ValueError("need at least two teams")
        arr: list[str | None] = list(teams)
        if n % 2:
            arr.append(None)
        rounds: list[list[tuple[str, str]]] = []
        m = len(arr)
        for _ in range(m - 1):
            pairs = []
            for i in range(m // 2):
                a, b = arr[i], arr[m - 1 - i]
                if a and b:
                    pairs.append((a, b))
            rounds.append(pairs)
            arr = [arr[0]] + [arr[-1]] + arr[1:-1]
        n_weeks = self.data.n_weeks
        return [rounds[w % len(rounds)] for w in range(n_weeks)]

    # ------------------------------------------------------------------ #
    # Contexte
    # ------------------------------------------------------------------ #

    @staticmethod
    def _method(bot: Any, name: str, default: Any = None):
        """La méthode du bot, ou un appel par défaut s'il ne l'implémente pas."""
        method = getattr(bot, name, None)
        if callable(method):
            return method

        def missing(_ctx):
            return default

        return missing

    def _ctx(self, team_id: str, timeout_s: int) -> dict[str, Any]:
        now = datetime.now()
        team = self.state.teams[team_id]
        statuses = {
            slot.player: self.data.players[slot.player].status
            for slot in team.roster
            if slot.player is not None and slot.player in self.data.players
        }
        return {
            "league": self.state,
            "me": team,
            "now": now,
            "deadline": now + timedelta(seconds=timeout_s),
            "seed": self.seed,
            "data_path": self.data_path,
            "snapshot_id": self.snapshot_id,
            "statuses": statuses,
            "workspace": self.workspace_root / str(team_id),
        }

    # ------------------------------------------------------------------ #
    # Draft
    # ------------------------------------------------------------------ #

    def warm_up_bots(self) -> dict[str, float]:
        """Appelle ``warm_up`` sur chaque bot juste avant le premier pick.

        Un bot qui calcule ses projections au premier pick n'a pas 30 s pour le
        faire : le warm-up a le même délai généreux qu'``update_model`` et
        laisse ses caches dans son workspace pour le draft. Retourne les durées
        par équipe (secondes).
        """
        timings: dict[str, float] = {}
        for team_id, bot in self.bots.items():
            warm_up = getattr(bot, "warm_up", None)
            if warm_up is None:
                continue
            workspace = self.workspace_root / str(team_id)
            workspace.mkdir(parents=True, exist_ok=True)
            ctx = WarmUpContext(**self._ctx(team_id, self.rules.warm_up_timeout_s))
            started = time.monotonic()
            self.runner.call(warm_up, ctx, self.rules.warm_up_timeout_s, None)
            timings[team_id] = round(time.monotonic() - started, 3)
        self.warm_up_timings = timings
        return timings

    def draft(
        self,
        *,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        min_pick_seconds: float = 0.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Draft snake. ``on_event`` reçoit on_the_clock / pick en direct.

        ``min_pick_seconds`` impose une durée minimale par pick (le temps que ça
        se voie) ; le délai de réponse du bot reste ``turn_timeout_s`` et un bot
        qui dépasse est remplacé par un pick automatique.
        """
        emit = on_event or (lambda _event: None)
        self.warm_up_bots()
        self.state.phase = "draft"
        order = list(self.state.teams)
        self.rng.shuffle(order)
        self.state.draft_order = list(order)
        rounds = draft_rounds(self.rules.roster)
        total_picks = rounds * len(order)
        emit({"event": "draft_start", "order": list(order), "rounds": rounds,
              "total": total_picks})
        pick_number = 0
        for round_index in range(rounds):
            sequence = order if round_index % 2 == 0 else list(reversed(order))
            for team_id in sequence:
                pick_number += 1
                started = time.monotonic()
                emit({"event": "on_the_clock", "round": round_index + 1,
                      "pick": pick_number, "team": team_id})
                ctx = DraftContext(
                    round=round_index + 1,
                    pick_number=pick_number,
                    available=list(self.state.free_agents),
                    board=[],
                    **self._ctx(team_id, self.rules.turn_timeout_s),
                )
                pick = self.runner.call(
                    self._method(self.bots[team_id], "make_pick", None),
                    ctx,
                    self.rules.turn_timeout_s,
                    None,
                )
                if isinstance(pick, DraftPick) and self._apply_pick(team_id, pick.player):
                    chosen = pick.player
                    auto = False
                else:
                    chosen = self._fallback_pick(team_id)
                    auto = True
                entry = {
                    "event": "draft",
                    "round": round_index + 1,
                    "team": team_id,
                    "auto": auto,
                    "player": chosen,
                }
                self.log.append(entry)
                remaining = min_pick_seconds - (time.monotonic() - started)
                if remaining > 0:
                    sleep(remaining)
                info = self.data.players.get(chosen) if chosen is not None else None
                emit({"event": "pick", "round": round_index + 1,
                      "pick": pick_number, "team": team_id, "player": chosen,
                      "name": info.name if info else None, "auto": auto})
        self.state.phase = "season"
        self.state.week = 1
        self.state.matchups = self.schedule[0]
        self.set_lineup(0)
        emit({"event": "draft_end"})

    def _apply_pick(self, team_id: str, player_id: int) -> bool:
        card = self._fa_index.get(player_id)
        if card is None:
            return False
        team = self.state.teams[team_id]
        slot = self._find_slot(team, card)
        if slot is None:
            return False
        slot.player = player_id
        self.state.free_agents = [c for c in self.state.free_agents if c.id != player_id]
        del self._fa_index[player_id]
        return True

    def _fallback_pick(self, team_id: str) -> int | None:
        team = self.state.teams[team_id]
        for player_id in self._ranked_free_agents():
            card = self._fa_index[player_id]
            if self._find_slot(team, card) is not None:
                if self._apply_pick(team_id, player_id):
                    return player_id
        return None

    def _find_slot(self, team: TeamState, card: PlayerCard) -> Slot | None:
        if card.status == "ir":
            # IR first, then the bench: an injured player must never take a
            # starting slot when a better home exists.
            for wanted in ("IR", "BN"):
                for slot in team.roster:
                    if slot.player is None and slot_position(slot.slot) == wanted:
                        return slot
        for slot in team.roster:
            if slot.player is not None:
                continue
            position = slot_position(slot.slot)
            if position in ("C", "LW", "RW", "D", "G") and slot_accepts(
                slot.slot, card.positions, card.status
            ):
                return slot
        for slot in team.roster:
            if slot.player is None and slot_position(slot.slot) == "BN":
                return slot
        for slot in team.roster:
            if slot.player is None and slot_position(slot.slot) == "IR" and card.status == "ir":
                return slot
        return None

    def _prior_fp(self, player_id: int) -> float:
        totals = self.data.prior_totals.get(player_id)
        if not totals:
            return float("-inf")
        if totals.get("kind") == "goalie":
            return goalie_points(totals, self.rules.scoring)
        return skater_points(totals, self.rules.scoring)

    def _ranked_free_agents(self) -> list[int]:
        if self._prior_rank is None:
            self._prior_rank = {pid: self._prior_fp(pid) for pid in self._fa_index}
        return sorted(
            self._fa_index,
            key=lambda pid: self._prior_rank.get(pid, float("-inf")),
            reverse=True,
        )

    # ------------------------------------------------------------------ #
    # Tours quotidiens
    # ------------------------------------------------------------------ #

    def turns(self, week_index: int, day: date) -> None:
        base = list(reversed(self.state.standings)) or list(self.state.teams)
        rounds = self.rules.rounds_on_monday if day.weekday() == 0 else self.rules.rounds_per_day
        for round_index in range(1, rounds + 1):
            sequence = base if round_index % 2 == 1 else list(reversed(base))
            passed: set[str] = set()
            for turn_index, team_id in enumerate(sequence):
                if team_id in passed:
                    continue
                ctx = TurnContext(
                    day=day,
                    round=round_index,
                    order=sequence,
                    turn_index=turn_index,
                    today_moves=0,
                    **self._ctx(team_id, self.rules.turn_timeout_s),
                )
                action = self.runner.call(
                    self._method(self.bots[team_id], "take_turn", None),
                    ctx,
                    self.rules.turn_timeout_s,
                    Pass(),
                )
                if action is None or isinstance(action, Pass):
                    passed.add(team_id)
                    continue
                status, reason = self.apply_action(team_id, action)
                self.log.append(
                    {
                        "event": "turn",
                        "week": week_index + 1,
                        "day": day.isoformat(),
                        "round": round_index,
                        "team": team_id,
                        "action": action.model_dump(),
                        "status": status,
                        "reason": reason,
                    }
                )
            if len(passed) == len(sequence):
                break

    def apply_action(self, team_id: str, action: Any) -> tuple[str, str | None]:
        if isinstance(action, Pickup):
            return self._apply_pickup(team_id, action)
        if isinstance(action, Drop):
            return self._apply_drop(team_id, action)
        if isinstance(action, PlaceOnIR):
            return self._apply_place_on_ir(team_id, action)
        if isinstance(action, ActivateFromIR):
            return self._apply_activate_from_ir(team_id, action)
        if isinstance(action, ProposeTrade):
            return self._apply_propose_trade(team_id, action)
        return ("rejected", f"unsupported action {type(action).__name__}")

    def _owned(self, team: TeamState, player_id: int) -> Slot | None:
        for slot in team.roster:
            if slot.player == player_id:
                return slot
        return None

    def _is_locked(self, team: TeamState, player_id: int) -> bool:
        slot_id = self._slot_of(team, player_id)
        if slot_id is None or slot_id not in active_slots(self.rules.roster):
            return False
        return team.lineup.get(slot_id) == player_id

    def _apply_pickup(self, team_id: str, action: Pickup) -> tuple[str, str | None]:
        team = self.state.teams[team_id]
        card = self._fa_index.get(action.add)
        if card is None:
            return ("rejected", "player is not a free agent")
        drop_slot: Slot | None = None
        if action.drop is not None:
            if action.drop in team.pending_in or action.drop in team.pending_out:
                return ("rejected", "player is frozen in a pending trade")
            drop_slot = self._owned(team, action.drop)
            if drop_slot is None:
                return ("rejected", "drop player not owned")
            # The lineup is a scoring snapshot frozen at the Monday rollover:
            # dropping a starter leaves him scoring this week and frees his
            # roster slot immediately, which is what a weekly-lineup league
            # does. `_release` keeps `team.lineup` untouched on purpose.
            drop_slot.player = None
        elif card.status != "ir" and self._non_ir_count(team) >= self._non_ir_capacity():
            # An injured player added to a free IR slot does not consume a
            # roster spot, so he never needs a drop.
            return ("rejected", "roster full, drop required")

        slot = self._find_slot(team, card)
        if slot is None:
            if drop_slot is not None:
                drop_slot.player = action.drop
            return ("rejected", "no compatible slot")
        slot.player = action.add
        self.state.free_agents = [c for c in self.state.free_agents if c.id != action.add]
        del self._fa_index[action.add]
        return ("applied", None)

    def _apply_drop(self, team_id: str, action: Drop) -> tuple[str, str | None]:
        team = self.state.teams[team_id]
        if action.player in team.pending_in or action.player in team.pending_out:
            return ("rejected", "player is frozen in a pending trade")
        slot = self._owned(team, action.player)
        if slot is None:
            return ("rejected", "player not owned")
        self._release(team, slot)
        return ("applied", None)

    def _apply_place_on_ir(self, team_id: str, action: PlaceOnIR) -> tuple[str, str | None]:
        team = self.state.teams[team_id]
        if action.player in team.pending_in or action.player in team.pending_out:
            return ("rejected", "player is frozen in a pending trade")
        slot = self._owned(team, action.player)
        if slot is None:
            return ("rejected", "player not owned")
        if slot_position(slot.slot) == "IR":
            return ("rejected", "player is already on IR")
        info = self.data.players.get(action.player)
        if info is None or info.status != "ir":
            return ("rejected", "player is not on IR status")
        ir_slot: Slot | None = None
        if action.drop is not None:
            # Claiming an occupied IR slot: the incoming injury is worth more
            # than what the slot holds, so the occupant is released. Without
            # this an injured player has nowhere to go once both slots are
            # taken, and he silently blocks a roster spot instead.
            if action.drop in team.pending_in or action.drop in team.pending_out:
                return ("rejected", "player is frozen in a pending trade")
            evicted = self._owned(team, action.drop)
            if evicted is None:
                return ("rejected", "drop player not owned")
            if slot_position(evicted.slot) != "IR":
                return ("rejected", "drop player is not on IR")
            ir_slot = evicted
            self._release(team, evicted)
        else:
            ir_slot = next(
                (
                    candidate
                    for candidate in team.roster
                    if candidate.player is None and slot_position(candidate.slot) == "IR"
                ),
                None,
            )
            if ir_slot is None:
                return ("rejected", "no IR slot available")
        ir_slot.player = action.player
        slot.player = None
        # Moving to IR is a roster move; the week's scoring is frozen, so the
        # lineup snapshot keeps him until the next rollover.
        return ("applied", None)

    def _apply_activate_from_ir(
        self, team_id: str, action: ActivateFromIR
    ) -> tuple[str, str | None]:
        team = self.state.teams[team_id]
        if action.player in team.pending_in or action.player in team.pending_out:
            return ("rejected", "player is frozen in a pending trade")
        slot = self._owned(team, action.player)
        if slot is None or slot_position(slot.slot) != "IR":
            return ("rejected", "player is not on IR")
        info = self.data.players.get(action.player)
        if info is None or info.status == "ir":
            return ("rejected", "player is still injured")
        drop_slot: Slot | None = None
        if action.drop is not None:
            if action.drop == action.player:
                return ("rejected", "cannot drop the player being activated")
            drop_slot = self._owned(team, action.drop)
            if drop_slot is None:
                return ("rejected", "drop player not owned")
            if slot_position(drop_slot.slot) == "IR":
                return ("rejected", "cannot drop an IR player")
        free = next(
            (
                candidate
                for candidate in team.roster
                if candidate.player is None and slot_position(candidate.slot) != "IR"
            ),
            None,
        )
        if free is None and drop_slot is None:
            # A drop creates the slot it frees, so it is only needed when
            # nothing is free to begin with.
            return ("rejected", "no non-IR slot; provide drop")
        if drop_slot is not None:
            self._release(team, drop_slot)
        slot.player = None
        if not self._place(team, action.player):
            # Roll the drop back: a rejected action must change nothing, and
            # losing the dropped player would be silent.
            slot.player = action.player
            if drop_slot is not None:
                self.state.free_agents = [
                    card for card in self.state.free_agents if card.id != action.drop
                ]
                self._fa_index.pop(action.drop, None)
                drop_slot.player = action.drop
            return ("rejected", "no compatible non-IR slot")
        return ("applied", None)

    def _release(self, team: TeamState, slot: Slot) -> None:
        player_id = slot.player
        slot.player = None
        if player_id is not None and player_id in self.data.players:
            card = self._card(player_id)
            self.state.free_agents.append(card)
            self._fa_index[player_id] = card

    def apply_action(self, team_id: str, action: Any) -> tuple[str, str | None]:
        if isinstance(action, Pickup):
            return self._apply_pickup(team_id, action)
        if isinstance(action, Drop):
            return self._apply_drop(team_id, action)
        if isinstance(action, PlaceOnIR):
            return self._apply_place_on_ir(team_id, action)
        if isinstance(action, ActivateFromIR):
            return self._apply_activate_from_ir(team_id, action)
        if isinstance(action, ProposeTrade):
            return self._apply_propose_trade(team_id, action)
        return ("rejected", f"unsupported action {type(action).__name__}")

    def _owned(self, team: TeamState, player_id: int) -> Slot | None:
        for slot in team.roster:
            if slot.player == player_id:
                return slot
        return None

    def _non_ir_count(self, team: TeamState) -> int:
        return sum(
            1 for slot in team.roster if slot.player is not None and slot_position(slot.slot) != "IR"
        )

    def _non_ir_capacity(self) -> int:
        return sum(count for pos, count in self.rules.roster.items() if pos != "IR")

    def _slot_of(self, team: TeamState, player_id: int) -> str | None:
        for slot in team.roster:
            if slot.player == player_id:
                return slot.slot
        return None

    def _is_locked(self, team: TeamState, player_id: int) -> bool:
        slot_id = self._slot_of(team, player_id)
        if slot_id is None or slot_id not in active_slots(self.rules.roster):
            return False
        return team.lineup.get(slot_id) == player_id

    def _apply_pickup(self, team_id: str, action: Pickup) -> tuple[str, str | None]:
        team = self.state.teams[team_id]
        card = self._fa_index.get(action.add)
        if card is None:
            return ("rejected", "player is not a free agent")
        drop_slot: Slot | None = None
        if action.drop is not None:
            if action.drop in team.pending_in or action.drop in team.pending_out:
                return ("rejected", "player is frozen in a pending trade")
            drop_slot = self._owned(team, action.drop)
            if drop_slot is None:
                return ("rejected", "drop player not owned")
            # The lineup is a scoring snapshot frozen at the Monday rollover:
            # dropping a starter leaves him scoring this week and frees his
            # roster slot immediately, which is what a weekly-lineup league
            # does. `_release` keeps `team.lineup` untouched on purpose.
            drop_slot.player = None
        elif card.status != "ir" and self._non_ir_count(team) >= self._non_ir_capacity():
            # An injured player added to a free IR slot does not consume a
            # roster spot, so he never needs a drop.
            return ("rejected", "roster full, drop required")

        slot = self._find_slot(team, card)
        if slot is None:
            if drop_slot is not None:
                drop_slot.player = action.drop
            return ("rejected", "no compatible slot")
        slot.player = action.add
        self.state.free_agents = [c for c in self.state.free_agents if c.id != action.add]
        del self._fa_index[action.add]
        return ("applied", None)

    def _apply_drop(self, team_id: str, action: Drop) -> tuple[str, str | None]:
        team = self.state.teams[team_id]
        if action.player in team.pending_in or action.player in team.pending_out:
            return ("rejected", "player is frozen in a pending trade")
        slot = self._owned(team, action.player)
        if slot is None:
            return ("rejected", "player not owned")
        self._release(team, slot)
        return ("applied", None)

    def _apply_place_on_ir(self, team_id: str, action: PlaceOnIR) -> tuple[str, str | None]:
        team = self.state.teams[team_id]
        if action.player in team.pending_in or action.player in team.pending_out:
            return ("rejected", "player is frozen in a pending trade")
        slot = self._owned(team, action.player)
        if slot is None:
            return ("rejected", "player not owned")
        if slot_position(slot.slot) == "IR":
            return ("rejected", "player is already on IR")
        info = self.data.players.get(action.player)
        if info is None or info.status != "ir":
            return ("rejected", "player is not on IR status")
        ir_slot: Slot | None = None
        if action.drop is not None:
            # Claiming an occupied IR slot: the incoming injury is worth more
            # than what the slot holds, so the occupant is released. Without
            # this an injured player has nowhere to go once both slots are
            # taken, and he silently blocks a roster spot instead.
            if action.drop in team.pending_in or action.drop in team.pending_out:
                return ("rejected", "player is frozen in a pending trade")
            evicted = self._owned(team, action.drop)
            if evicted is None:
                return ("rejected", "drop player not owned")
            if slot_position(evicted.slot) != "IR":
                return ("rejected", "drop player is not on IR")
            ir_slot = evicted
            self._release(team, evicted)
        else:
            ir_slot = next(
                (
                    candidate
                    for candidate in team.roster
                    if candidate.player is None and slot_position(candidate.slot) == "IR"
                ),
                None,
            )
            if ir_slot is None:
                return ("rejected", "no IR slot available")
        ir_slot.player = action.player
        slot.player = None
        # Moving to IR is a roster move; the week's scoring is frozen, so the
        # lineup snapshot keeps him until the next rollover.
        return ("applied", None)

    def _apply_activate_from_ir(
        self, team_id: str, action: ActivateFromIR
    ) -> tuple[str, str | None]:
        team = self.state.teams[team_id]
        if action.player in team.pending_in or action.player in team.pending_out:
            return ("rejected", "player is frozen in a pending trade")
        slot = self._owned(team, action.player)
        if slot is None or slot_position(slot.slot) != "IR":
            return ("rejected", "player is not on IR")
        info = self.data.players.get(action.player)
        if info is None or info.status == "ir":
            return ("rejected", "player is still injured")
        drop_slot: Slot | None = None
        if action.drop is not None:
            if action.drop == action.player:
                return ("rejected", "cannot drop the player being activated")
            drop_slot = self._owned(team, action.drop)
            if drop_slot is None:
                return ("rejected", "drop player not owned")
            if slot_position(drop_slot.slot) == "IR":
                return ("rejected", "cannot drop an IR player")
        free = next(
            (
                candidate
                for candidate in team.roster
                if candidate.player is None and slot_position(candidate.slot) != "IR"
            ),
            None,
        )
        if free is None and drop_slot is None:
            # A drop creates the slot it frees, so it is only needed when
            # nothing is free to begin with.
            return ("rejected", "no non-IR slot; provide drop")
        if drop_slot is not None:
            self._release(team, drop_slot)
        slot.player = None
        if not self._place(team, action.player):
            # Roll the drop back: a rejected action must change nothing, and
            # losing the dropped player would be silent.
            slot.player = action.player
            if drop_slot is not None:
                self.state.free_agents = [
                    card for card in self.state.free_agents if card.id != action.drop
                ]
                self._fa_index.pop(action.drop, None)
                drop_slot.player = action.drop
            return ("rejected", "no compatible non-IR slot")
        return ("applied", None)

    def _release(self, team: TeamState, slot: Slot) -> None:
        player_id = slot.player
        slot.player = None
        if player_id is not None and player_id in self.data.players:
            card = self._card(player_id)
            self.state.free_agents.append(card)
            self._fa_index[player_id] = card

    def _queue_drop(self, team_id: str, player_id: int) -> tuple[str, str | None]:
        team = self.state.teams[team_id]
        trade = Trade(
            id=uuid.uuid4().hex[:12],
            frm=team_id,
            to="",
            give=[player_id],
            get=[],
            kind="drop",
            status=TradeStatus.accepted_pending,
            created_week=self.state.week,
            created_date=self.state.current_date,
        )
        self.state.trades.append(trade)
        team.pending_out.append(player_id)
        return ("queued", "accepted, applies at week rollover")

    # ------------------------------------------------------------------ #
    # Trades
    # ------------------------------------------------------------------ #

    def _place(self, team: TeamState, player_id: int) -> bool:
        slot = self._find_slot(team, self._card(player_id))
        if slot is None:
            return False
        slot.player = player_id
        return True

    def _restore(self, team: TeamState, snapshot: list[tuple[str, int | None]]) -> None:
        by_slot = {slot.slot: slot for slot in team.roster}
        for slot_id, player_id in snapshot:
            by_slot[slot_id].player = player_id

    def _apply_transaction(self, trade: Trade) -> bool:
        frm = self.state.teams[trade.frm]
        to = self.state.teams[trade.to]
        snap_frm = [(slot.slot, slot.player) for slot in frm.roster]
        snap_to = [(slot.slot, slot.player) for slot in to.roster]
        released: list[int] = []
        try:
            for player_id in trade.drop_frm:
                slot = self._owned(frm, player_id)
                if slot is None:
                    raise ValueError("proposer lost a drop player")
                slot.player = None
                released.append(player_id)
            for player_id in trade.drop_to:
                slot = self._owned(to, player_id)
                if slot is None:
                    raise ValueError("counterparty lost a drop player")
                slot.player = None
                released.append(player_id)
            for player_id in trade.give:
                slot = self._owned(frm, player_id)
                if slot is None:
                    raise ValueError("proposer lost a player")
                slot.player = None
            for player_id in trade.get:
                slot = self._owned(to, player_id)
                if slot is None:
                    raise ValueError("counterparty lost a player")
                slot.player = None
            for player_id in trade.give:
                if not self._place(to, player_id):
                    raise ValueError("counterparty has no slot")
            for player_id in trade.get:
                if not self._place(frm, player_id):
                    raise ValueError("proposer has no slot")
            capacity = self._non_ir_capacity()
            if self._non_ir_count(frm) > capacity or self._non_ir_count(to) > capacity:
                raise ValueError("roster overflow")
            for player_id in released:
                if player_id in self.data.players:
                    card = self._card(player_id)
                    self.state.free_agents.append(card)
                    self._fa_index[player_id] = card
            return True
        except ValueError:
            self._restore(frm, snap_frm)
            self._restore(to, snap_to)
            return False

    def _non_ir_ids(self, team: TeamState, player_ids: list[int]) -> int:
        count = 0
        for player_id in player_ids:
            slot = self._owned(team, player_id)
            if slot is not None and slot_position(slot.slot) != "IR":
                count += 1
        return count

    def _mark_pending(self, trade: Trade) -> None:
        frm = self.state.teams[trade.frm]
        to = self.state.teams[trade.to]
        frm.pending_out.extend(trade.give + trade.drop_frm)
        frm.pending_in.extend(trade.get)
        to.pending_in.extend(trade.give)
        to.pending_out.extend(trade.get + trade.drop_to)

    def _clear_pending(self, trade: Trade) -> None:
        frm = self.state.teams[trade.frm]
        leaving_frm = set(trade.give) | set(trade.drop_frm)
        arriving_frm = set(trade.get)
        leaving_to = set(trade.get) | set(trade.drop_to)
        arriving_to = set(trade.give)
        frm.pending_out = [p for p in frm.pending_out if p not in leaving_frm]
        frm.pending_in = [p for p in frm.pending_in if p not in arriving_frm]
        to = self.state.teams.get(trade.to)
        if to is not None:
            to.pending_in = [p for p in to.pending_in if p not in arriving_to]
            to.pending_out = [p for p in to.pending_out if p not in leaving_to]

    def _apply_propose_trade(self, team_id: str, action: ProposeTrade) -> tuple[str, str | None]:
        frm = self.state.teams.get(team_id)
        to = self.state.teams.get(action.to)
        if frm is None or to is None:
            return ("rejected", "unknown team")
        if action.to == team_id:
            return ("rejected", "cannot trade with yourself")
        if not action.give or not action.get:
            return ("rejected", "empty trade")
        involved = action.give + action.get
        if len(set(involved)) != len(involved):
            return ("rejected", "duplicate player")
        if self.state.trades_today.get(team_id, 0) >= 1:
            return ("rejected", "one proposal per team per day")
        if (
            self.rules.trade_deadline_week is not None
            and self.state.week > self.rules.trade_deadline_week
        ):
            return ("rejected", "trade deadline passed")
        if self.state.week >= len(self.schedule):
            return ("rejected", "no rollover left (final week)")
        for player_id in action.give:
            if self._owned(frm, player_id) is None:
                return ("rejected", "proposer does not own a player")
            if player_id in frm.pending_in or player_id in frm.pending_out:
                return ("rejected", "player is frozen in a pending trade")
        for player_id in action.get:
            if self._owned(to, player_id) is None:
                return ("rejected", "counterparty does not own a player")
            if player_id in to.pending_in or player_id in to.pending_out:
                return ("rejected", "player is frozen in a pending trade")
        for player_id in action.drop:
            if player_id in action.give or player_id in action.get:
                return ("rejected", "a dropped player is part of the trade")
            if self._owned(frm, player_id) is None:
                return ("rejected", "proposer does not own a drop player")
            if player_id in frm.pending_in or player_id in frm.pending_out:
                return ("rejected", "player is frozen in a pending trade")

        capacity = self._non_ir_capacity()
        frm_after = (
            self._non_ir_count(frm)
            - self._non_ir_ids(frm, action.give + action.drop)
            + self._non_ir_ids(to, action.get)
        )
        if frm_after > capacity:
            return ("rejected", f"proposer must drop {frm_after - capacity} player(s)")

        self.state.trades_today[team_id] = self.state.trades_today.get(team_id, 0) + 1
        offer = TradeOffer(
            id=uuid.uuid4().hex[:12],
            frm=team_id,
            to=action.to,
            give=list(action.give),
            get=list(action.get),
            expires=datetime.now() + timedelta(seconds=self.rules.turn_timeout_s),
        )
        ctx = TradeContext(offer=offer, **self._ctx(action.to, self.rules.turn_timeout_s))
        response = self.runner.call(
            self._method(self.bots[action.to], "respond_trade", None),
            ctx,
            self.rules.turn_timeout_s,
            None,
        )
        accepted = (
            isinstance(response, RespondTrade)
            and response.accept
            and response.offer_id == offer.id
        )

        trade = Trade(
            id=offer.id,
            frm=team_id,
            to=action.to,
            give=list(action.give),
            get=list(action.get),
            drop_frm=list(action.drop),
            drop_to=[],
            status=TradeStatus.proposed,
            created_week=self.state.week,
            created_date=self.state.current_date,
        )

        decline_reason = "counterparty declined"
        responder_drops: list[int] = []
        if accepted:
            for player_id in list(getattr(response, "drop", []) or []):
                if player_id in action.give or player_id in action.get:
                    accepted = False
                    decline_reason = "counterparty drop conflicts with the trade"
                    break
                if self._owned(to, player_id) is None:
                    accepted = False
                    decline_reason = "counterparty does not own a drop player"
                    break
                if player_id in to.pending_in or player_id in to.pending_out:
                    accepted = False
                    decline_reason = "player is frozen in a pending trade"
                    break
                responder_drops.append(player_id)

        if not accepted:
            trade.status = TradeStatus.cancelled
            self.state.trades.append(trade)
            return ("rejected", decline_reason)

        trade.drop_to = responder_drops
        to_after = (
            self._non_ir_count(to)
            - self._non_ir_ids(to, action.get + responder_drops)
            + self._non_ir_ids(frm, action.give)
        )
        if to_after > capacity:
            trade.status = TradeStatus.cancelled
            self.state.trades.append(trade)
            return ("rejected", f"counterparty must drop {to_after - capacity} player(s)")

        locked = any(
            self._is_locked(frm, pid) for pid in action.give + action.drop
        ) or any(self._is_locked(to, pid) for pid in action.get + responder_drops)
        if locked:
            trade.status = TradeStatus.accepted_pending
            self.state.trades.append(trade)
            self._mark_pending(trade)
            return ("queued", "accepted, applies at week rollover")

        if self._apply_transaction(trade):
            trade.status = TradeStatus.applied
            self.state.trades.append(trade)
            return ("applied", None)
        trade.status = TradeStatus.cancelled
        self.state.trades.append(trade)
        return ("rejected", "roster cannot accommodate the trade")

    # ------------------------------------------------------------------ #
    # Lineup
    # ------------------------------------------------------------------ #

    def set_lineup(self, week_index: int) -> None:
        for team_id, team in self.state.teams.items():
            ctx = LineupContext(week=week_index + 1, **self._ctx(team_id, 30))
            result = self.runner.call(
                self._method(self.bots[team_id], "set_lineup", None), ctx, 300, None
            )
            slots = result.slots if isinstance(result, SetLineup) else None
            if not slots or not self._validate_lineup(team, slots):
                slots = self._fallback_lineup(team)
                self.log.append(
                    {"event": "lineup_fallback", "week": week_index + 1, "team": team_id}
                )
            team.lineup = {slot: pid for slot, pid in slots.items() if pid is not None}
            self.lineups_log.append(
                {"week": week_index + 1, "team": team_id, "slots": dict(team.lineup)}
            )

    def _validate_lineup(self, team: TeamState, slots: dict[str, int | None]) -> bool:
        required = active_slots(self.rules.roster)
        seen: set[int] = set()
        for slot_id in required:
            player_id = slots.get(slot_id)
            if player_id is None:
                return False
            if player_id in seen:
                return False
            if self._owned(team, player_id) is None:
                return False
            info = self.data.players.get(player_id)
            if info is None or not slot_accepts(slot_id, info.positions, "ok"):
                return False
            seen.add(player_id)
        if set(slots) - set(required):
            return False
        return True

    def _fallback_lineup(self, team: TeamState) -> dict[str, int]:
        owned = [slot.player for slot in team.roster if slot.player is not None]
        ranked = sorted(owned, key=lambda pid: self._prior_fp(pid), reverse=True)
        lineup: dict[str, int] = {}
        used: set[int] = set()
        for slot_id in active_slots(self.rules.roster):
            position = slot_position(slot_id)
            for player_id in ranked:
                if player_id in used:
                    continue
                info = self.data.players.get(player_id)
                if info and position in info.positions:
                    lineup[slot_id] = player_id
                    used.add(player_id)
                    break
        return lineup

    # ------------------------------------------------------------------ #
    # Règlement quotidien
    # ------------------------------------------------------------------ #

    def update_models(self, day: date) -> None:
        for team_id, bot in self.bots.items():
            update = getattr(bot, "update_model", None)
            if update is None:
                continue
            workspace = self.workspace_root / team_id
            workspace.mkdir(parents=True, exist_ok=True)
            ctx = ModelUpdateContext(
                **self._ctx(team_id, self.rules.model_update_timeout_s),
            )
            self.runner.call(update, ctx, self.rules.model_update_timeout_s, None)

    def settle_day(self, day: date) -> None:
        scoring = self.rules.scoring
        skater_day = self.data.skater_day.get(day, {})
        goalie_day = self.data.goalie_day.get(day, {})
        apps_day = self.data.goalie_day_apps.get(day, {})
        for team in self.state.teams.values():
            for slot, player_id in team.lineup.items():
                if slot.startswith("G"):
                    stats = goalie_day.get(player_id)
                    if stats:
                        team.week_goalie_points += goalie_points(stats, scoring)
                    team.week_goalie_apps += int(apps_day.get(player_id, 0))
                else:
                    stats = skater_day.get(player_id)
                    if stats:
                        team.week_skater_points += skater_points(stats, scoring)

    def close_week(self) -> list[dict[str, Any]]:
        scores: dict[str, float] = {}
        for team_id, team in self.state.teams.items():
            points = team.week_skater_points
            if team.week_goalie_apps >= self.rules.goalie_min_appearances:
                points += team.week_goalie_points
            team.week_points = points
            team.points_for += points
            scores[team_id] = points

        results: list[dict[str, Any]] = []
        for team_a, team_b in self.state.matchups:
            fp_a, fp_b = scores[team_a], scores[team_b]
            if fp_a > fp_b:
                self._record(team_a, win=True)
                self._record(team_b, win=False)
            elif fp_b > fp_a:
                self._record(team_b, win=True)
                self._record(team_a, win=False)
            else:
                self._record(team_a, tie=True)
                self._record(team_b, tie=True)
            results.append(
                {
                    "week": self.state.week,
                    "team_a": team_a,
                    "team_b": team_b,
                    "fp_a": round(fp_a, 2),
                    "fp_b": round(fp_b, 2),
                }
            )
        self.state.week_results.extend(results)
        self._update_standings()
        for result in results:
            self.log.append(
                {"event": "week_closed", "week": self.state.week, "result": result}
            )
        for team in self.state.teams.values():
            team.week_skater_points = 0.0
            team.week_goalie_points = 0.0
            team.week_goalie_apps = 0
        return results

    def apply_queued(self) -> None:
        """Applique les trades acceptés en attente (titulaires impliqués)."""
        for trade in self.state.trades:
            if trade.status != TradeStatus.accepted_pending:
                continue
            self._clear_pending(trade)
            if trade.kind == "drop":
                team = self.state.teams[trade.frm]
                slot = self._owned(team, trade.give[0]) if trade.give else None
                if slot is not None:
                    self._release(team, slot)
                    trade.status = TradeStatus.applied
                    self.log.append(
                        {"event": "drop_applied", "week": self.state.week, "trade": trade.id}
                    )
                else:
                    trade.status = TradeStatus.cancelled
                continue
            if self._apply_transaction(trade):
                trade.status = TradeStatus.applied
                self.log.append(
                    {"event": "trade_applied", "week": self.state.week, "trade": trade.id}
                )
            else:
                trade.status = TradeStatus.cancelled
                self.log.append(
                    {
                        "event": "trade_cancelled",
                        "week": self.state.week,
                        "trade": trade.id,
                        "status": "rejected",
                        "reason": "roster cannot accommodate the trade at rollover",
                    }
                )

    def cancel_pending_season_end(self) -> None:
        """Annule les transactions encore en attente à la fin de la saison."""
        for trade in self.state.trades:
            if trade.status != TradeStatus.accepted_pending:
                continue
            self._clear_pending(trade)
            trade.status = TradeStatus.cancelled
            self.log.append(
                {
                    "event": "trade_cancelled",
                    "week": self.state.week,
                    "trade": trade.id,
                    "status": "rejected",
                    "reason": "season ended before rollover",
                }
            )

    def _record(self, team_id: str, *, win: bool | None = None, tie: bool = False) -> None:
        team = self.state.teams[team_id]
        w, l, t = team.record
        if tie:
            t += 1
        elif win:
            w += 1
        else:
            l += 1
        team.record = (w, l, t)

    def _update_standings(self) -> None:
        def key(team_id: str):
            team = self.state.teams[team_id]
            w, _l, t = team.record
            return (2 * w + t, team.points_for)

        self.state.standings = sorted(self.state.teams, key=key, reverse=True)

    # ------------------------------------------------------------------ #
    # Statuts / IR
    # ------------------------------------------------------------------ #

    def refresh_statuses(self) -> None:
        if not self.data_path or not self.data_path.exists():
            return
        if self.availability == "history":
            day = self.state.current_date
            for info in self.data.players.values():
                info.status = "ok"
            statuses = (
                load_historical_availability(self.data_path, day.isoformat()) if day else {}
            )
        else:
            statuses = load_availability(self.data_path)
            if not statuses:
                return
        for player_id, status in statuses.items():
            info = self.data.players.get(player_id)
            if info is not None:
                info.status = status
        for card in self.state.free_agents:
            info = self.data.players.get(card.id)
            if info is not None:
                card.status = info.status

    # ------------------------------------------------------------------ #
    # Tick
    # ------------------------------------------------------------------ #

    def tick(self) -> dict[str, Any]:
        """Traite le jour suivant : règlement, tours, clôture éventuelle."""
        if self.state.phase == "preseason":
            self.draft()
        if self.state.phase == "final":
            return {
                "date": self.state.current_date.isoformat() if self.state.current_date else None,
                "week": self.state.week,
                "closed_week": None,
                "phase": "final",
            }

        self.refresh_statuses()

        game_dates = self.data.game_dates
        if not game_dates:
            self.state.phase = "final"
            return {"date": None, "week": self.state.week, "closed_week": None, "phase": "final"}

        last = game_dates[-1]
        current = self.state.current_date
        day = (current + timedelta(days=1)) if current else game_dates[0]

        if self.state.trades_date != day:
            self.state.trades_today = {}
            self.state.trades_date = day

        if day > last:
            closed = self.state.week
            self.close_week()
            self.state.phase = "final"
            return {
                "date": last.isoformat(),
                "week": self.state.week,
                "closed_week": closed,
                "phase": "final",
            }

        closed_week: int | None = None
        next_start = (
            self.data.weeks[self.state.week][0]
            if self.state.week < len(self.data.weeks)
            else None
        )
        if next_start is not None and day == next_start:
            closed_week = self.state.week
            self.close_week()
            for team in self.state.teams.values():
                team.lineup = {}
            self.state.week += 1
            self.apply_queued()
            if self.state.week - 1 < len(self.schedule):
                self.state.matchups = self.schedule[self.state.week - 1]
            self.update_models(day)
            self.turns(self.state.week - 1, day)
            self.set_lineup(self.state.week - 1)
        else:
            self.update_models(day)
            self.turns(self.state.week - 1, day)

        self.settle_day(day)
        self.state.current_date = day

        if day == last:
            closed_week = self.state.week
            self.close_week()
            self.cancel_pending_season_end()
            self.state.phase = "final"

        return {
            "date": day.isoformat(),
            "week": self.state.week,
            "closed_week": closed_week,
            "phase": self.state.phase,
        }

    def run(self) -> dict[str, Any]:
        guard = 0
        while self.state.phase != "final" and guard < 5000:
            self.tick()
            guard += 1
        return self.results()

    def results(self) -> dict[str, Any]:
        return state_results(self.state, self.log)


def state_results(state: LeagueState, log: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    weeks = len(state.week_results) // max(1, len(state.teams) // 2)
    return {
        "season": state.season,
        "week": state.week,
        "current_date": state.current_date.isoformat() if state.current_date else None,
        "phase": state.phase,
        "weeks": weeks,
        "standings": state.standings,
        "teams": {
            team_id: {
                "name": team.name,
                "record": list(team.record),
                "points_for": round(team.points_for, 2),
                "roster": [
                    {"slot": slot.slot, "player": slot.player} for slot in team.roster
                ],
                "lineup": team.lineup,
            }
            for team_id, team in state.teams.items()
        },
        "week_results": state.week_results,
        "trades": [trade.model_dump(mode="json") for trade in state.trades],
        "log": log or [],
    }
