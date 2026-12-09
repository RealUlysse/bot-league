"""Rapport HTML statique."""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

from .data import PlayerInfo


def _esc(value: Any) -> str:
    return html.escape(str(value))


def render(results: dict[str, Any], players: dict[int, PlayerInfo]) -> str:
    def name(player_id: int | None) -> str:
        if player_id is None:
            return "—"
        info = players.get(player_id)
        return _esc(info.name) if info else str(player_id)

    teams = results["teams"]
    standings = results["standings"]

    rows = []
    for rank, team_id in enumerate(standings, start=1):
        team = teams[team_id]
        w, l, t = team["record"]
        rows.append(
            f"<tr><td>{rank}</td><td>{_esc(team['name'])}</td>"
            f"<td>{w}-{l}-{t}</td><td>{team['points_for']:.1f}</td></tr>"
        )

    weekly = []
    for item in results["week_results"]:
        weekly.append(
            f"<tr><td>{item['week']}</td>"
            f"<td>{_esc(item['team_a'])}</td><td>{item['fp_a']:.1f}</td>"
            f"<td>{_esc(item['team_b'])}</td><td>{item['fp_b']:.1f}</td></tr>"
        )

    rosters = []
    for team_id in standings:
        team = teams[team_id]
        lines = "".join(
            f"<tr><td>{_esc(slot['slot'])}</td><td>{name(slot['player'])}</td></tr>"
            for slot in team["roster"]
            if slot["player"] is not None
        )
        rosters.append(
            f"<h3>{_esc(team['name'])}</h3>"
            f"<table><tr><th>Slot</th><th>Joueur</th></tr>{lines}</table>"
        )

    trades = []
    for trade in results.get("trades", []):
        give = ", ".join(name(pid) for pid in trade["give"])
        if trade.get("drop_frm"):
            give += " (drop " + ", ".join(name(pid) for pid in trade["drop_frm"]) + ")"
        if trade.get("kind") == "drop":
            trades.append(
                f"<tr><td>W{trade['created_week']}</td>"
                f"<td>{_esc(trade['frm'])}</td><td>{give}</td>"
                f"<td>—</td><td>drop</td>"
                f"<td>{_esc(trade['status'])}</td></tr>"
            )
            continue
        get = ", ".join(name(pid) for pid in trade["get"])
        if trade.get("drop_to"):
            get += " (drop " + ", ".join(name(pid) for pid in trade["drop_to"]) + ")"
        trades.append(
            f"<tr><td>W{trade['created_week']}</td>"
            f"<td>{_esc(trade['frm'])}</td><td>{give}</td>"
            f"<td>{_esc(trade['to'])}</td><td>{get}</td>"
            f"<td>{_esc(trade['status'])}</td></tr>"
        )
    trades_section = (
        "<h2>Trades</h2>"
        "<table><tr><th>Sem.</th><th>De</th><th>Donne</th>"
        "<th>À</th><th>Reçoit</th><th>Statut</th></tr>"
        f"{''.join(trades)}</table>"
        if trades
        else ""
    )

    return f"""<!doctype html>
<html lang="fr"><head><meta charset="utf-8">
<title>Bot League — {_esc(results['season'])}</title>
<style>
  body {{ font-family: system-ui, sans-serif; margin: 2rem auto; max-width: 60rem; }}
  table {{ border-collapse: collapse; margin: 0.5rem 0 1.5rem; }}
  th, td {{ border: 1px solid #ccc; padding: 0.25rem 0.75rem; text-align: left; }}
  th {{ background: #f2f2f2; }}
  h2 {{ margin-top: 2rem; }}
</style></head><body>
<h1>Bot League — {_esc(results['season'])}</h1>
<p>{results['weeks']} semaines simulées.</p>
<h2>Classement</h2>
<table><tr><th>#</th><th>Équipe</th><th>V-D-N</th><th>Points pour</th></tr>
{''.join(rows)}
</table>
<h2>Résultats hebdomadaires</h2>
<table><tr><th>Sem.</th><th>Équipe A</th><th>FP</th><th>Équipe B</th><th>FP</th></tr>
{''.join(weekly)}
</table>
{trades_section}
<h2>Rosters</h2>
{''.join(rosters)}
</body></html>
"""


def write_report(out_dir: str | Path, results: dict[str, Any], players: dict[int, PlayerInfo]) -> Path:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps(results, indent=2, ensure_ascii=False))
    path = out / "index.html"
    path.write_text(render(results, players), encoding="utf-8")
    return path
