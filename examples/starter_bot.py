"""Bot de départ pour la Bot League — copie ce fichier et améliore-le.

Il montre le contrat complet et tourne tel quel :

    bot-league check-bot examples.starter_bot:StarterBot --db data/hockey.db
    bot-league simulate --db data/hockey.db --teams a,b,c,d,e,f \
        --bots "examples.starter_bot:StarterBot,bot_league.bots.naive:NaiveBot,bot_league.bots.naive:NaiveBot,bot_league.bots.naive:NaiveBot,bot_league.bots.naive:NaiveBot,bot_league.bots.naive:NaiveBot"

Tout ce qu'il utilise est autorisé : la base de faits en lecture
(``ctx.data_path``), son dossier de travail (``ctx.workspace``), rien d'autre.
Aucun accès réseau. La doc complète est dans ``skills/make-a-bot/SKILL.md``.
"""

from __future__ import annotations

import json
from pathlib import Path

from bot_league.models import (
    DraftContext,
    DraftPick,
    LineupContext,
    Manifest,
    Pass,
    RespondTrade,
    SetLineup,
    TradeContext,
    TurnContext,
)
from bot_league.rules import active_slots, slot_position
from bot_league.sdk import Snapshot


def previous_season(season: str) -> str:
    """'2026-27' -> '2025-26'."""
    start, end = season.split("-")
    return f"{int(start) - 1}-{(int(end) - 1) % 100:02d}"


def player_value(stats: dict, scoring: dict) -> float:
    """Points de fantasy d'une ligne de totaux bruts, avec le barème de la ligue."""
    if stats.get("kind") == "goalie":
        return (
            stats.get("wins", 0) * scoring["W"]
            + stats.get("ga", 0) * scoring["GA"]
            + stats.get("sv", 0) * scoring["SV"]
            + stats.get("shutouts", 0) * scoring["SHO"]
        )
    return (
        stats.get("g", 0) * scoring["G"]
        + stats.get("a", 0) * scoring["A"]
        + stats.get("ppp", 0) * scoring["PPP"]
        + stats.get("sog", 0) * scoring["SOG"]
        + stats.get("hits", 0) * scoring["HIT"]
        + stats.get("blocks", 0) * scoring["BLK"]
    )


class StarterBot:
    # ------------------------------------------------------------------ #
    # Contrat
    # ------------------------------------------------------------------ #

    def manifest(self) -> Manifest:
        return Manifest(
            name="starter",
            version="0.1",
            author="moi",
            notes="classe les joueurs sur leurs points de la saison précédente",
        )

    # ------------------------------------------------------------------ #
    # Cache du classement (dans ctx.workspace, jamais dans le dossier courant)
    # ------------------------------------------------------------------ #

    def _cache_path(self, ctx) -> Path:
        workspace = Path(getattr(ctx, "workspace", None) or "/tmp/starter-bot")
        workspace.mkdir(parents=True, exist_ok=True)
        return workspace / "ranking.json"

    def _refresh(self, ctx) -> dict[int, float]:
        """Recalcule le classement : saison en cours si assez de matchs, sinon l'an dernier."""
        scoring = ctx.league.rules.scoring
        season = ctx.league.season
        day = ctx.league.current_date
        with Snapshot(ctx.data_path) as snap:
            prior = snap.player_totals(previous_season(season))
            current = (
                snap.player_totals_until(season, day.isoformat()) if day else {}
            )
        ranking: dict[int, float] = {}
        for player_id in set(prior) | set(current):
            stats = current.get(player_id)
            if not stats or stats.get("gp", 0) < 5:
                stats = prior.get(player_id)
            if stats:
                ranking[player_id] = player_value(stats, scoring)
        self._cache_path(ctx).write_text(
            json.dumps(
                {"date": str(day), "ranking": {str(k): v for k, v in ranking.items()}}
            )
        )
        return ranking

    def _ranking(self, ctx) -> dict[int, float]:
        path = self._cache_path(ctx)
        if path.exists():
            try:
                payload = json.loads(path.read_text())
                if payload.get("date") == str(ctx.league.current_date):
                    return {int(k): float(v) for k, v in payload["ranking"].items()}
            except (OSError, ValueError):
                pass
        return self._refresh(ctx)

    # ------------------------------------------------------------------ #
    # Warm-up, mise à jour quotidienne
    # ------------------------------------------------------------------ #

    def warm_up(self, ctx) -> None:
        """Appelé une fois avant le premier pick du draft (600 s max)."""
        self._refresh(ctx)

    def update_model(self, ctx) -> None:
        """Appelé chaque jour avant les tours (600 s max)."""
        self._refresh(ctx)

    # ------------------------------------------------------------------ #
    # Draft
    # ------------------------------------------------------------------ #

    @staticmethod
    def _fit_rank(ctx, positions: list[str]) -> int:
        """0 = remplit un slot actif, 1 = banc, 2 = IR, 99 = ne rentre pas.

        Remplir les slots actifs d'abord est essentiel : sinon on finit le
        draft avec des slots actifs vides (par ex. 2 défenseurs sur 4) alors
        que le banc est plein.
        """
        best = 99
        for slot in ctx.me.roster:
            if slot.player is not None:
                continue
            position = slot_position(slot.slot)
            if position in positions:
                rank = 0
            elif position == "BN":
                rank = 1
            elif position == "IR":
                rank = 2
            else:
                continue
            best = min(best, rank)
        return best

    def make_pick(self, ctx: DraftContext) -> DraftPick:
        ranking = self._ranking(ctx)
        pool = [
            card
            for card in ctx.available
            if self._fit_rank(ctx, card.positions) < 99
        ] or list(ctx.available)
        best = min(
            pool,
            key=lambda card: (
                self._fit_rank(ctx, card.positions),
                -ranking.get(card.id, float("-inf")),
            ),
        )
        return DraftPick(player=best.id)

    # ------------------------------------------------------------------ #
    # Lineup hebdomadaire (verrouillée le lundi)
    # ------------------------------------------------------------------ #

    def set_lineup(self, ctx: LineupContext) -> SetLineup:
        ranking = self._ranking(ctx)
        with Snapshot(ctx.data_path) as snap:
            players = snap.players()
        owned = [slot.player for slot in ctx.me.roster if slot.player is not None]
        owned.sort(key=lambda pid: ranking.get(pid, float("-inf")), reverse=True)
        slots: dict[str, int] = {}
        used: set[int] = set()
        for slot_id in active_slots(ctx.league.rules.roster):
            position = slot_position(slot_id)
            for player_id in owned:
                if player_id in used:
                    continue
                info = players.get(player_id)
                if info and position in info.positions:
                    slots[slot_id] = player_id
                    used.add(player_id)
                    break
        return SetLineup(slots=slots)

    # ------------------------------------------------------------------ #
    # Tours quotidiens et trades (ici : ne rien faire)
    # ------------------------------------------------------------------ #

    def take_turn(self, ctx: TurnContext):
        """3 tours par jour, 5 le lundi : pickup, drop, IR, proposition de trade ou Pass."""
        return Pass()

    def respond_trade(self, ctx: TradeContext) -> RespondTrade:
        return RespondTrade(offer_id=ctx.offer.id, accept=False)
