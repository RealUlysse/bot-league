"""Vérifie un bot avant soumission : import, appel sans argument, erreurs, temps.

``simulate`` avale les exceptions d'un bot (le moteur doit continuer), donc un
bot cassé peut perdre une saison en silence. Ce contrôle appelle les méthodes du
bot avec le même protocole que le moteur mais note chaque durée et chaque
exception, et s'arrête au premier problème bloquant (import, constructeur).
"""

from __future__ import annotations

import importlib
import importlib.util
import signal
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .bots.naive import NaiveBot
from .data import load_season, slice_weeks
from .engine import Engine
from .network import block_network
from .rules import LeagueRules

TEAM_IDS = ("alpha", "beta", "gamma", "delta", "epsilon", "zeta")


@dataclass
class Call:
    phase: str
    method: str
    seconds: float
    error: str | None = None


class RecordingRunner:
    """Comme InProcessRunner, mais garde la trace des appels du bot contrôlé.

    Les adversaires (NaiveBot) passent par le même runner : on ne compte que
    les appels dont le ``self`` est le bot contrôlé (ou l'appel par défaut d'une
    méthode absente).
    """

    def __init__(self, target: Any = None) -> None:
        self.target = target
        self.calls: list[Call] = []

    def call(self, fn, ctx, timeout_s: int, default: Any = None) -> Any:
        owner = getattr(fn, "__self__", None)
        tracked = self.target is None or owner is self.target or owner is None
        method = getattr(fn, "__name__", "?")
        phase = str(getattr(ctx, "phase", "?"))
        started = time.monotonic()

        def _handler(_signum, _frame):
            raise TimeoutError(f"{method} did not answer within {timeout_s}s")

        previous = signal.signal(signal.SIGALRM, _handler)
        signal.setitimer(signal.ITIMER_REAL, timeout_s)
        try:
            result = fn(ctx)
            if tracked:
                self.calls.append(Call(phase, method, time.monotonic() - started))
            return result
        except Exception as exc:  # le bot ne doit pas tuer le contrôle
            if tracked:
                self.calls.append(
                    Call(
                        phase,
                        method,
                        time.monotonic() - started,
                        f"{type(exc).__name__}: {exc}",
                    )
                )
            return default
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)


@dataclass
class CheckResult:
    spec: str
    ok: bool
    manifest: Any = None
    error: str | None = None
    calls: list[Call] = field(default_factory=list)
    days: int = 0
    phase: str = ""
    standings: list[dict[str, Any]] = field(default_factory=list)
    roster_size: int = 0
    lineup_slots: int = 0


def load_bot(spec: str) -> tuple[Any | None, str | None]:
    """Charge ``module:Classe`` ou ``chemin/vers/bot.py:Classe``."""
    module_name, _, class_name = spec.partition(":")
    class_name = class_name or "Bot"
    path = Path(module_name)
    try:
        if module_name.endswith(".py") or path.exists():
            loader = importlib.util.spec_from_file_location(path.stem, path)
            if loader is None or loader.loader is None:
                return None, f"fichier illisible : {module_name}"
            module = importlib.util.module_from_spec(loader)
            loader.loader.exec_module(module)
        else:
            module = importlib.import_module(module_name)
    except Exception as exc:
        return None, f"import impossible ({module_name}) : {type(exc).__name__}: {exc}"
    cls = getattr(module, class_name, None)
    if cls is None:
        return None, f"classe {class_name} introuvable dans {module_name}"
    try:
        return cls(), None
    except Exception as exc:
        return None, (
            f"{class_name}() doit se construire sans argument : "
            f"{type(exc).__name__}: {exc}"
        )


def check_bot(
    spec: str,
    *,
    db: str | Path,
    season: str = "2025-26",
    prior: str = "2024-25",
    start_week: int = 1,
    days: int = 10,
    full: bool = False,
    seed: int = 42,
    teams: int = 6,
    roster: dict[str, int] | None = None,
    block_network_access: bool = True,
) -> CheckResult:
    bot, error = load_bot(spec)
    if bot is None:
        return CheckResult(spec=spec, ok=False, error=error)
    manifest = None
    if hasattr(bot, "manifest"):
        try:
            manifest = bot.manifest()
        except Exception as exc:
            return CheckResult(
                spec=spec,
                ok=False,
                error=f"manifest() a levé {type(exc).__name__}: {exc}",
            )

    data = load_season(db, season, prior)
    if start_week and start_week > 1:
        slice_weeks(data, start_week)
    team_ids = TEAM_IDS[: max(2, min(len(TEAM_IDS), teams))]
    team_names = {name: name.capitalize() for name in team_ids}
    bots: dict[str, Any] = {name: NaiveBot() for name in team_ids}
    bots[team_ids[0]] = bot
    runner = RecordingRunner(bot)
    if block_network_access:
        block_network()
    engine = Engine(
        data=data,
        rules=LeagueRules(
            teams=len(team_names),
            **({"roster": roster} if roster is not None else {}),
        ),
        teams=team_names,
        bots=bots,
        seed=seed,
        data_path=db,
        runner=runner,
    )
    engine.draft()
    ticks = 0
    limit = 100000 if full else max(1, days)
    while ticks < limit and engine.state.phase != "final":
        engine.tick()
        ticks += 1

    mine = engine.state.teams[team_ids[0]]
    standings = []
    for rank, team_id in enumerate(engine.state.standings, start=1):
        team = engine.state.teams[team_id]
        wins, losses, ties = team.record
        standings.append(
            {
                "rank": rank,
                "team": team.name,
                "record": f"{wins}-{losses}-{ties}",
                "points": round(team.points_for, 1),
                "mine": team_id == team_ids[0],
            }
        )
    errors = [call for call in runner.calls if call.error]
    return CheckResult(
        spec=spec,
        ok=not errors,
        manifest=manifest,
        calls=runner.calls,
        days=ticks,
        phase=engine.state.phase,
        standings=standings,
        roster_size=sum(1 for slot in mine.roster if slot.player is not None),
        lineup_slots=sum(1 for slot in mine.lineup.values() if slot is not None),
    )


def format_report(result: CheckResult) -> str:
    lines = [f"Bot : {result.spec}"]
    if result.manifest is not None:
        name = getattr(result.manifest, "name", "?")
        version = getattr(result.manifest, "version", "?")
        notes = getattr(result.manifest, "notes", "") or ""
        lines.append(f"Manifest : {name} v{version}" + (f" — {notes}" if notes else ""))
    if result.error:
        lines.append(f"ÉCHEC : {result.error}")
        return "\n".join(lines)
    by_method: dict[str, list[Call]] = {}
    for call in result.calls:
        by_method.setdefault(call.method, []).append(call)
    lines.append("")
    lines.append(f"{'méthode':<20}{'appels':>7}{'max':>9}{'moyenne':>9}{'erreurs':>8}")
    for method, calls in sorted(by_method.items()):
        seconds = [call.seconds for call in calls]
        errors = sum(1 for call in calls if call.error)
        lines.append(
            f"{method:<20}{len(calls):>7}{max(seconds):>8.2f}s"
            f"{sum(seconds) / len(seconds):>8.2f}s{errors:>8}"
        )
    errors = [call for call in result.calls if call.error]
    if errors:
        lines.append("")
        lines.append("Erreurs :")
        for call in errors[:8]:
            lines.append(f"  [{call.phase}] {call.method} : {call.error}")
        if len(errors) > 8:
            lines.append(f"  … et {len(errors) - 8} autres")
    lines.append("")
    lines.append(
        f"Jours simulés : {result.days} (phase {result.phase}) · "
        f"roster {result.roster_size} joueurs · lineup {result.lineup_slots} slots"
    )
    if result.standings:
        lines.append("")
        lines.append(f"{'#':<3}{'équipe':<18}{'V-D-N':>8}{'points':>9}")
        for row in result.standings:
            mark = " ←" if row["mine"] else ""
            lines.append(
                f"{row['rank']:<3}{row['team']:<18}{row['record']:>8}{row['points']:>9.1f}{mark}"
            )
    lines.append("")
    lines.append("OK" if result.ok else "ÉCHEC — au moins une méthode a levé une exception")
    return "\n".join(lines)
