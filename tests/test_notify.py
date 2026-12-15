"""Résumé hebdomadaire Discord : contenu, dédup, pas de webhook = pas d'envoi."""

from __future__ import annotations

import bot_league.notify as notify
from bot_league.bots.naive import NaiveBot
from bot_league.data import load_season
from bot_league.engine import Engine
from bot_league.rules import LeagueRules
from bot_league.store import LeagueStore

from helpers import make_db


def build(tmp_path):
    db = make_db(tmp_path / "facts.db")
    store = LeagueStore(tmp_path / "league.db")
    data = load_season(db, "2025-26", "2024-25")
    engine = Engine(
        data=data,
        rules=LeagueRules(roster={"C": 1, "D": 1, "G": 1, "BN": 1}, teams=2, season_weeks=2),
        teams={"alpha": "Alpha", "beta": "Beta"},
        bots={"alpha": NaiveBot(), "beta": NaiveBot()},
        seed=5,
        data_path=db,
    )
    engine.run()
    store.save(engine.state)
    return store, engine


def test_week_message_lists_matchups_and_standings(tmp_path):
    store, engine = build(tmp_path)
    text = notify.week_message(engine.state, 1)
    assert "semaine 1" in text
    assert "Alpha" in text and "Beta" in text
    assert "Classement" in text
    assert "1." in text
    assert notify.week_message(engine.state, 99) == ""


def test_notify_week_dry_run_post_and_dedup(tmp_path, monkeypatch):
    store, _ = build(tmp_path)
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        notify, "post", lambda url, content, timeout=10.0: calls.append((url, content))
    )
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)

    dry = notify.notify_week(store, 1, dry_run=True)
    assert dry["sent"] is False and "semaine 1" in dry["content"]
    assert calls == []

    sent = notify.notify_week(store, 1, webhook="https://example.test/hook")
    assert sent["sent"] is True
    assert len(calls) == 1 and calls[0][0] == "https://example.test/hook"

    again = notify.notify_week(store, 1, webhook="https://example.test/hook")
    assert again["sent"] is False and "already" in again["reason"]
    assert len(calls) == 1

    forced = notify.notify_week(store, 1, webhook="https://example.test/hook", force=True)
    assert forced["sent"] is True and len(calls) == 2


def test_no_webhook_means_no_post(tmp_path, monkeypatch):
    store, _ = build(tmp_path)
    calls = []
    monkeypatch.setattr(notify, "post", lambda *a, **k: calls.append(1))
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)
    outcome = notify.notify_week(store, 1)
    assert outcome["sent"] is False
    assert outcome["reason"] == "no webhook configured"
    assert calls == []


def test_default_week_is_the_last_closed(tmp_path, monkeypatch):
    store, _ = build(tmp_path)
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://example.test/hook")
    calls = []
    monkeypatch.setattr(notify, "post", lambda url, content, timeout=10.0: calls.append(content))
    outcome = notify.notify_week(store)
    assert outcome["sent"] is True
    assert outcome["week"] == 2
    assert "semaine 2" in calls[0]


def _store_with_moves(tmp_path):
    from datetime import date

    from bot_league.data import load_player_info

    db = make_db(tmp_path / "facts.db")
    store = LeagueStore(tmp_path / "league.db")
    data = load_season(db, "2025-26", "2024-25")
    engine = Engine(
        data=data,
        rules=LeagueRules(roster={"C": 1, "D": 1, "G": 1, "BN": 1}, teams=2),
        teams={"alpha": "Alpha", "beta": "Beta"},
        bots={"alpha": NaiveBot(), "beta": NaiveBot()},
        seed=5,
        data_path=db,
    )
    engine.draft()
    state = engine.state
    state.current_date = date(2025, 10, 7)
    store.save(state)
    store.append_log(
        [
            {
                "event": "turn", "week": 1, "day": "2025-10-07", "round": 1,
                "team": "alpha", "status": "applied",
                "action": {"type": "pickup", "add": 1001, "drop": None},
            },
            {
                "event": "turn", "week": 1, "day": "2025-10-07", "round": 1,
                "team": "beta", "status": "rejected",
                "action": {"type": "propose_trade", "to": "alpha", "give": [1002], "get": [1001]},
            },
            {
                "event": "turn", "week": 1, "day": "2025-10-08", "round": 1,
                "team": "alpha", "status": "applied",
                "action": {"type": "drop", "player": 1003},
            },
        ],
        1,
    )
    return store, load_player_info(db)


def test_day_moves_and_message(tmp_path, monkeypatch):
    store, players = _store_with_moves(tmp_path)
    moves = notify.day_moves(store, "2025-10-07")
    assert len(moves) == 2
    text = notify.moves_message(store.load(), "2025-10-07", moves, players)
    assert "moves du 2025-10-07" in text
    assert "pickup C0" in text
    assert "trade C1 ↔ C0 à Alpha" in text
    assert "refusé" in text
    assert notify.day_moves(store, "2025-10-06") == []


def test_notify_moves_dry_run_post_dedup(tmp_path, monkeypatch):
    store, players = _store_with_moves(tmp_path)
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        notify, "post", lambda url, content, timeout=10.0: calls.append((url, content))
    )
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)

    dry = notify.notify_moves(store, "2025-10-07", players=players, dry_run=True)
    assert dry["sent"] is False and "moves du 2025-10-07" in dry["content"]
    assert calls == []

    sent = notify.notify_moves(store, "2025-10-07", players=players, webhook="https://x.test/h")
    assert sent["sent"] is True and len(calls) == 1

    again = notify.notify_moves(store, "2025-10-07", players=players, webhook="https://x.test/h")
    assert again["sent"] is False and "already" in again["reason"]
    assert len(calls) == 1

    # Aucun move ce jour-là : rien à poster.
    empty = notify.notify_moves(store, "2025-10-06", players=players, webhook="https://x.test/h")
    assert empty["sent"] is False and empty["reason"] == "no moves"
    assert len(calls) == 1
