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
