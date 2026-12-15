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
