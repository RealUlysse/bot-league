"""Bot qui refuse tout échange, même valide.

Sert à exercer le chemin de refus côté moteur et le statut `refusé` du journal.
"""

from __future__ import annotations

from bot_league.models import RespondTrade, TradeContext

from .naive import NaiveBot


class RefusingBot(NaiveBot):
    def respond_trade(self, ctx: TradeContext) -> RespondTrade:
        return RespondTrade(offer_id=ctx.offer.id, accept=False)
