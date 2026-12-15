"""Notifications Discord — pour l'instant le résumé hebdomadaire.

Le webhook vient de ``--webhook`` ou de ``DISCORD_WEBHOOK_URL``. Tout est
idempotent : une semaine déjà postée n'est pas repostée (état dans ``meta``),
et un échec réseau ne doit jamais casser un tick.
"""

from __future__ import annotations

import json
import os
import urllib.request
from typing import Any

DISCORD_CONTENT_LIMIT = 2000


def webhook_url(explicit: str | None = None) -> str | None:
    for value in (explicit, os.environ.get("DISCORD_WEBHOOK_URL")):
        if value and str(value).strip():
            return str(value).strip()
    return None


def _matchup_line(state: Any, result: dict[str, Any]) -> str:
    team_a = state.teams[result["team_a"]]
    team_b = state.teams[result["team_b"]]
    fp_a, fp_b = float(result["fp_a"]), float(result["fp_b"])
    if fp_a > fp_b:
        left, right = f"**{team_a.name}**", team_b.name
    elif fp_b > fp_a:
        left, right = team_a.name, f"**{team_b.name}**"
    else:
        left, right = team_a.name, team_b.name
    return f"{left} {fp_a:.1f} — {fp_b:.1f} {right}"


def week_message(state: Any, week: int) -> str:
    """Résumé texte d'une semaine : les matchups et le classement."""
    results = [r for r in state.week_results if int(r["week"]) == int(week)]
    if not results:
        return ""
    lines = [f"🏒 **Bot League {state.season} — semaine {week}**"]
    for result in results:
        lines.append(_matchup_line(state, result))
    lines.append("")
    lines.append("**Classement**")
    for rank, team_id in enumerate(state.standings, start=1):
        team = state.teams[team_id]
        wins, losses, ties = team.record
        lines.append(
            f"{rank}. {team.name} — {wins}-{losses}-{ties} ({team.points_for:.1f} pts)"
        )
    return "\n".join(lines)[:DISCORD_CONTENT_LIMIT]


def post(webhook: str, content: str, timeout: float = 10.0) -> None:
    payload = json.dumps(
        {"content": content, "allowed_mentions": {"parse": []}}
    ).encode("utf-8")
    request = urllib.request.Request(
        webhook,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "bot-league/notify",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        response.read()


def notify_week(
    store: Any,
    week: int | None = None,
    *,
    webhook: str | None = None,
    force: bool = False,
    dry_run: bool = False,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Poste le résumé d'une semaine (la dernière close par défaut)."""
    state = store.load()
    if week is None:
        weeks = sorted({int(result["week"]) for result in state.week_results})
        week = weeks[-1] if weeks else None
    if week is None:
        return {"sent": False, "reason": "no closed week"}
    content = week_message(state, int(week))
    if not content:
        return {"sent": False, "reason": f"week {week} has no results", "week": int(week)}
    posted = [int(value) for value in (store.get_meta("notified_weeks") or [])]
    if int(week) in posted and not force:
        return {"sent": False, "reason": f"week {week} already notified", "week": int(week)}
    url = webhook_url(webhook)
    if dry_run or not url:
        return {
            "sent": False,
            "reason": "dry run" if dry_run else "no webhook configured",
            "week": int(week),
            "content": content,
        }
    post(url, content, timeout=timeout)
    store.set_meta("notified_weeks", sorted(set(posted) | {int(week)}))
    return {"sent": True, "week": int(week), "content": content}


# --------------------------------------------------------------------------- #
# Moves du jour
# --------------------------------------------------------------------------- #


def day_moves(store: Any, day: str) -> list[dict[str, Any]]:
    """Actions ``turn`` enregistrées dans ``actions_log`` pour une journée."""
    moves: list[dict[str, Any]] = []
    for item in store.logs(1000):
        if item.get("event") != "turn":
            continue
        payload = item.get("payload") or {}
        if str(payload.get("day") or "") != str(day):
            continue
        moves.append(
            {
                "team": item.get("team"),
                "round": payload.get("round"),
                "action": payload.get("action") or {},
                "status": item.get("status"),
                "reason": item.get("reason"),
            }
        )
    moves.sort(key=lambda move: (move.get("round") or 0, move.get("team") or ""))
    return moves


def _status_label(status: str | None) -> str:
    return {
        "applied": "appliqué",
        "queued": "en attente (lundi)",
        "rejected": "refusé",
        "timeout": "timeout",
        "error": "erreur",
    }.get(status or "", status or "")


def _action_text(action: dict[str, Any], name_of, team_name_of) -> str:
    kind = action.get("type")
    if kind == "pickup":
        text = f"pickup {name_of(action.get('add'))}"
        drop = action.get("drop")
        if drop:
            text += f" (drop {name_of(drop)})"
        return text
    if kind == "drop":
        return f"drop {name_of(action.get('player'))}"
    if kind == "place_on_ir":
        return f"mise à l'IR de {name_of(action.get('player'))}"
    if kind == "activate_from_ir":
        return f"retour d'IR de {name_of(action.get('player'))}"
    if kind == "propose_trade":
        give = ", ".join(name_of(pid) for pid in action.get("give") or [])
        get = ", ".join(name_of(pid) for pid in action.get("get") or [])
        return f"trade {give} ↔ {get} à {team_name_of(action.get('to'))}"
    return str(kind or "action")


def moves_message(
    state: Any, day: str, moves: list[dict[str, Any]], players: dict[int, Any] | None = None
) -> str:
    """Résumé texte des moves d'une journée (vide s'il n'y en a pas)."""
    if not moves:
        return ""
    players = players or {}

    def name_of(player_id: Any) -> str:
        info = players.get(int(player_id)) if player_id is not None else None
        return getattr(info, "name", None) or str(player_id)

    def team_name_of(team_id: Any) -> str:
        team = state.teams.get(str(team_id))
        return team.name if team is not None else str(team_id)

    lines = [f"🔄 **Bot League {state.season} — moves du {day}**"]
    for move in moves:
        text = _action_text(move.get("action") or {}, name_of, team_name_of)
        status = _status_label(move.get("status"))
        suffix = f" — {status}" if status and status != "appliqué" else ""
        lines.append(f"• **{team_name_of(move.get('team'))}** : {text}{suffix}")
    return "\n".join(lines)[:DISCORD_CONTENT_LIMIT]


def notify_moves(
    store: Any,
    day: str | None = None,
    *,
    webhook: str | None = None,
    players: dict[int, Any] | None = None,
    force: bool = False,
    dry_run: bool = False,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Poste les moves d'une journée (aujourd'hui par défaut), une fois."""
    state = store.load()
    if day is None:
        if state.current_date is None:
            return {"sent": False, "reason": "no current date"}
        day = state.current_date.isoformat()
    moves = day_moves(store, day)
    if not moves:
        return {"sent": False, "reason": "no moves", "day": day}
    content = moves_message(state, day, moves, players)
    posted = [str(value) for value in (store.get_meta("notified_move_days") or [])]
    if day in posted and not force:
        return {"sent": False, "reason": f"moves of {day} already notified", "day": day}
    url = webhook_url(webhook)
    if dry_run or not url:
        return {
            "sent": False,
            "reason": "dry run" if dry_run else "no webhook configured",
            "day": day,
            "content": content,
        }
    post(url, content, timeout=timeout)
    store.set_meta("notified_move_days", sorted(set(posted) | {day}))
    return {"sent": True, "day": day, "content": content}
