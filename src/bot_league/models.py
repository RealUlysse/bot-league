"""Modèles publics : état, contexte et actions.

Ces objets traversent la frontière bot/engine. Ils sont volontairement
neutres : le moteur n'y expose aucune métrique de valeur, seulement les faits.
"""

from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, Field

from .rules import LeagueRules


class PlayerCard(BaseModel):
    id: int
    name: str
    nhl_team: str | None = None
    positions: list[str] = Field(default_factory=list)
    status: Literal["ok", "dtd", "injured", "ir", "suspended"] = "ok"
    games_this_week: int = 0


class Slot(BaseModel):
    slot: str
    player: int | None = None
    pending_out: bool = False


class TeamState(BaseModel):
    id: str
    name: str
    roster: list[Slot] = Field(default_factory=list)
    lineup: dict[str, int] = Field(default_factory=dict)
    pending_in: list[int] = Field(default_factory=list)
    pending_out: list[int] = Field(default_factory=list)
    week_points: float = 0.0
    week_skater_points: float = 0.0
    week_goalie_points: float = 0.0
    week_goalie_apps: int = 0
    points_for: float = 0.0
    record: tuple[int, int, int] = (0, 0, 0)


class TradeStatus(str, Enum):
    proposed = "proposed"
    accepted_pending = "accepted_pending"
    applied = "applied"
    cancelled = "cancelled"


class Trade(BaseModel):
    id: str
    frm: str
    to: str = ""
    give: list[int] = Field(default_factory=list)
    get: list[int] = Field(default_factory=list)
    drop_frm: list[int] = Field(default_factory=list)
    drop_to: list[int] = Field(default_factory=list)
    kind: Literal["trade", "drop"] = "trade"
    status: TradeStatus = TradeStatus.proposed
    created_week: int = 0
    created_date: date | None = None


class LeagueState(BaseModel):
    season: str
    week: int = 0
    current_date: date | None = None
    phase: Literal["preseason", "draft", "season", "final"] = "preseason"
    draft_order: list[str] = Field(default_factory=list)
    rules: LeagueRules
    teams: dict[str, TeamState] = Field(default_factory=dict)
    free_agents: list[PlayerCard] = Field(default_factory=list)
    standings: list[str] = Field(default_factory=list)
    schedule: dict[str, int] = Field(default_factory=dict)
    matchups: list[tuple[str, str]] = Field(default_factory=list)
    week_results: list[dict[str, Any]] = Field(default_factory=list)
    trades: list[Trade] = Field(default_factory=list)
    trades_today: dict[str, int] = Field(default_factory=dict)
    trades_date: date | None = None


class TradeOffer(BaseModel):
    id: str
    frm: str
    to: str
    give: list[int] = Field(default_factory=list)
    get: list[int] = Field(default_factory=list)
    expires: datetime | None = None


class Manifest(BaseModel):
    name: str
    version: str = "0.1"
    author: str | None = None
    notes: str | None = None


# --------------------------------------------------------------------------- #
# Contextes
# --------------------------------------------------------------------------- #


class BaseContext(BaseModel):
    league: LeagueState
    me: TeamState
    now: datetime
    deadline: datetime
    seed: int
    data_path: Path
    snapshot_id: str
    statuses: dict[int, str] = Field(default_factory=dict)  # joueurs du roster
    # Dossier persistant du bot (caches, modèles). Le même pour tous ses appels.
    workspace: Path | None = None


class WarmUpContext(BaseContext):
    """Appelé une fois avant le premier pick du draft (timeout large)."""

    phase: Literal["warm_up"] = "warm_up"
    workspace: Path


class ModelUpdateContext(BaseContext):
    phase: Literal["model_update"] = "model_update"
    workspace: Path


class DraftContext(BaseContext):
    phase: Literal["draft"] = "draft"
    round: int
    pick_number: int
    available: list[PlayerCard] = Field(default_factory=list)
    board: list[int] = Field(default_factory=list)


class TurnContext(BaseContext):
    phase: Literal["turn"] = "turn"
    day: date
    round: int
    order: list[str] = Field(default_factory=list)
    turn_index: int = 0
    today_moves: int = 0


class TradeContext(BaseContext):
    phase: Literal["trade_response"] = "trade_response"
    offer: TradeOffer


class LineupContext(BaseContext):
    phase: Literal["lineup"] = "lineup"
    week: int


# --------------------------------------------------------------------------- #
# Actions
# --------------------------------------------------------------------------- #


class Pass(BaseModel):
    type: Literal["pass"] = "pass"


class Pickup(BaseModel):
    type: Literal["pickup"] = "pickup"
    add: int
    drop: int | None = None


class Drop(BaseModel):
    type: Literal["drop"] = "drop"
    player: int


class PlaceOnIR(BaseModel):
    type: Literal["place_on_ir"] = "place_on_ir"
    player: int
    drop: int | None = None   # occupant IR à libérer pour prendre sa place


class ActivateFromIR(BaseModel):
    type: Literal["activate_from_ir"] = "activate_from_ir"
    player: int
    drop: int | None = None   # joueur retiré pour libérer un slot non-IR


class ProposeTrade(BaseModel):
    type: Literal["propose_trade"] = "propose_trade"
    to: str
    give: list[int] = Field(default_factory=list)
    get: list[int] = Field(default_factory=list)
    drop: list[int] = Field(default_factory=list)  # joueurs retirés par le proposeur


class RespondTrade(BaseModel):
    type: Literal["respond_trade"] = "respond_trade"
    offer_id: str
    accept: bool = False
    drop: list[int] = Field(default_factory=list)  # joueurs retirés par le répondant


class DraftPick(BaseModel):
    type: Literal["draft_pick"] = "draft_pick"
    player: int


class SetLineup(BaseModel):
    type: Literal["set_lineup"] = "set_lineup"
    slots: dict[str, int | None] = Field(default_factory=dict)


Action = Annotated[
    Union[
        Pass,
        Pickup,
        Drop,
        PlaceOnIR,
        ActivateFromIR,
        ProposeTrade,
        RespondTrade,
        DraftPick,
        SetLineup,
    ],
    Field(discriminator="type"),
]

ACTION_TYPES = (
    Pass,
    Pickup,
    Drop,
    PlaceOnIR,
    ActivateFromIR,
    ProposeTrade,
    RespondTrade,
    DraftPick,
    SetLineup,
)


class ActionResult(BaseModel):
    action: Action
    status: Literal["applied", "queued", "rejected", "timeout", "error"]
    reason: str | None = None
    state_hash: str = ""
