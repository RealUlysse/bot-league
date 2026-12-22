"""CLI du moteur de ligue."""

from __future__ import annotations

import argparse
import importlib
import os
import secrets
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Any

from .availability import build_history
from .check import check_bot, format_report
from .data import connect_ro, load_player_info, load_season, slice_weeks, truncate_weeks
from .engine import Engine, state_results
from .history import verify_results
from .models import LeagueState
from .notify import notify_moves, notify_week, webhook_url
from .report import write_report
from .rules import LeagueRules
from .runner import SubprocessRunner
from .static_export import export_static, watch_static
from .store import LeagueStore

# A player who only cloned this repo gets the facts via `fetch-data`, which
# writes into `data/`. The sibling checkout is the fallback for development.
_LOCAL_DB = Path(__file__).resolve().parents[2] / "data" / "hockey.db"
_SIBLING_DB = Path(__file__).resolve().parents[3] / "hockey-data" / "data" / "hockey.db"
DEFAULT_DB = _LOCAL_DB if _LOCAL_DB.exists() else _SIBLING_DB
DEFAULT_BOT = "bot_league.bots.naive:NaiveBot"
DEFAULT_LEAGUE = "league.db"


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def load_bot_class(spec: str) -> type:
    module, _, cls = spec.partition(":")
    if not cls:
        cls = "Bot"
    return getattr(importlib.import_module(module), cls)


def _parse_teams(value: str) -> dict[str, str]:
    names = [name.strip() for name in value.split(",") if name.strip()]
    if len(names) < 2:
        raise SystemExit("need at least two teams")
    return {name.lower().replace(" ", "-"): name for name in names}


def _parse_bot_config(value: str, team_ids: list[str]) -> dict[str, str]:
    """Parse ``alpha=mod:Bot,...`` ou ``mod:Bot,mod:Bot,...`` (ordre des équipes)."""
    parts = [part.strip() for part in value.split(",") if part.strip()]
    if not parts:
        raise SystemExit("empty bot config")
    if all("=" in part for part in parts):
        config = {}
        for part in parts:
            team_id, _, spec = part.partition("=")
            config[team_id.strip()] = spec.strip()
        missing = set(team_ids) - set(config)
        extra = set(config) - set(team_ids)
        if missing or extra:
            raise SystemExit(f"bot config mismatch: missing={sorted(missing)} extra={sorted(extra)}")
        return config
    if len(parts) != len(team_ids):
        raise SystemExit(
            f"need {len(team_ids)} bot specs (one per team) or team=spec pairs; got {len(parts)}"
        )
    return dict(zip(team_ids, parts))


def _bots_from_config(
    config: dict[str, str], teams: dict[str, str], prior: str | None
) -> dict[str, Any]:
    classes: dict[str, type] = {}
    bots: dict[str, Any] = {}
    for team_id in teams:
        spec = config.get(team_id) or DEFAULT_BOT
        cls = classes.get(spec)
        if cls is None:
            cls = load_bot_class(spec)
            classes[spec] = cls
        bot = cls()
        if prior is not None and hasattr(bot, "prior"):
            bot.prior = prior
        bots[team_id] = bot
    return bots


def _build_bots(specs: list[str], teams: dict[str, str], prior: str | None) -> dict[str, Any]:
    classes = [load_bot_class(spec) for spec in specs]
    bots: dict[str, Any] = {}
    for index, team_id in enumerate(teams):
        bot = classes[index % len(classes)]()
        if prior is not None and hasattr(bot, "prior"):
            bot.prior = prior
        bots[team_id] = bot
    return bots


def _print_standings(results: dict[str, Any]) -> None:
    for rank, team_id in enumerate(results["standings"], start=1):
        team = results["teams"][team_id]
        w, l, t = team["record"]
        print(f"{rank}. {team['name']:<12} {w}-{l}-{t}  {team['points_for']:.1f}")


def _open(args: argparse.Namespace) -> tuple[LeagueStore, LeagueState, Any, dict[str, str]]:
    store = LeagueStore(args.league)
    state = store.load()
    meta = store.meta()
    data = load_season(meta["db"], state.season, meta.get("prior"))
    start_week = int(meta.get("start_week") or 1)
    if start_week > 1:
        slice_weeks(data, start_week)
    teams = {team_id: team.name for team_id, team in state.teams.items()}
    config = meta.get("bots") or {}
    if getattr(args, "bots", None):
        config = _parse_bot_config(args.bots, list(teams))
    bots = _bots_from_config(config, teams, meta.get("prior"))
    engine = Engine(
        data=data,
        rules=state.rules,
        teams=teams,
        bots=bots,
        seed=int(meta["seed"]),
        data_path=meta["db"],
        state=state,
        availability=meta.get("availability", "current"),
        runner=(
            SubprocessRunner()
            if getattr(args, "runner", "inprocess") == "subprocess"
            else None
        ),
    )
    return store, state, engine, teams


# --------------------------------------------------------------------------- #
# Commandes
# --------------------------------------------------------------------------- #


def cmd_init(args: argparse.Namespace) -> int:
    db = Path(args.db)
    if not db.exists():
        raise SystemExit(f"database not found: {db}")

    store = LeagueStore(args.league)
    if store.exists() and not args.force:
        raise SystemExit(f"{args.league} already initialised; use --force to overwrite")

    data = load_season(db, args.season, args.prior)
    start_week = max(1, int(args.start_week or 1))
    if start_week > 1:
        slice_weeks(data, start_week)
    teams = _parse_teams(args.teams)
    seed = args.seed if args.seed is not None else secrets.randbelow(2**31 - 1)
    rules = LeagueRules(teams=len(teams), season_weeks=len(data.weeks))
    engine = Engine(
        data=data,
        rules=rules,
        teams=teams,
        bots={},
        seed=seed,
        data_path=db,
    )
    store.save(engine.state)
    store.set_meta("db", str(db.resolve()))
    store.set_meta("prior", args.prior)
    store.set_meta("seed", seed)
    store.set_meta("season", args.season)
    store.set_meta("start_week", start_week)
    store.set_meta("availability", args.availability)
    config = (
        _parse_bot_config(args.bots, list(teams))
        if args.bots
        else {team_id: DEFAULT_BOT for team_id in teams}
    )
    store.set_meta("bots", config)
    print(f"league initialised: {args.league}")
    print(
        f"season={args.season} prior={args.prior} teams={len(teams)} seed={seed}"
        f" weeks={len(data.weeks)} start_week={start_week}"
    )
    for team_id, spec in config.items():
        print(f"  {team_id}: {spec}")
    return 0


def cmd_draft(args: argparse.Namespace) -> int:
    store, state, engine, _ = _open(args)
    if state.phase != "preseason":
        raise SystemExit(f"draft already done (phase={state.phase})")
    min_pick = float(getattr(args, "min_pick_seconds", 0.0) or 0.0)

    def on_event(event: dict[str, Any]) -> None:
        # Chaque événement est journalisé ; l'état et le log avancent pick par
        # pick pour que le viewer live suive sans attendre la fin.
        store.append_draft_event(event)
        if event.get("event") == "draft_start":
            # l'état passe en phase draft avant le premier pick
            store.save(state)
        elif event.get("event") == "pick":
            store.save(state)
            if engine.log:
                store.append_log([engine.log[-1]], 0)
        elif event.get("event") == "draft_end":
            store.save(state)

    engine.draft(on_event=on_event, min_pick_seconds=min_pick)
    store.save(state)
    store.save_lineups(state.season, engine.lineups_log)

    print(f"draft complete, {len(engine.log)} picks")
    for team_id, team in state.teams.items():
        picks = [slot.player for slot in team.roster if slot.player is not None]
        warm = engine.warm_up_timings.get(team_id)
        suffix = f"  warm-up {warm:.1f}s" if warm is not None else ""
        print(f"  {team.name:<12} {len(picks)} players{suffix}")
    return 0


def cmd_tick(args: argparse.Namespace) -> int:
    if args.ingest:
        subprocess.run(args.ingest, shell=True, check=True)
    store, state, engine, _ = _open(args)
    if state.phase == "final":
        print("season already final")
        return 0

    until = date.fromisoformat(args.until) if args.until else None
    if until and state.current_date and state.current_date >= until:
        print(f"already processed through {state.current_date.isoformat()}")
        return 0
    limit = 100000 if until else max(1, args.days)
    done = 0
    last: dict[str, Any] | None = None
    closed_weeks: list[int] = []
    while done < limit and state.phase != "final":
        last = engine.tick()
        done += 1
        if last["closed_week"] is not None:
            closed_weeks.append(int(last["closed_week"]))
            print(f"day={last['date']} week {last['closed_week']} closed")
            for item in state.week_results:
                if item["week"] == last["closed_week"]:
                    print(
                        f"  W{item['week']}: {item['team_a']} {item['fp_a']:.1f}"
                        f"  vs  {item['team_b']} {item['fp_b']:.1f}"
                    )
        if until and state.current_date and state.current_date >= until:
            break

    store.save(state)
    store.append_log(engine.log, last["week"] if last else state.week)
    store.save_lineups(state.season, engine.lineups_log)
    if last:
        print(f"processed {done} day(s): day={last['date']} week={last['week']} phase={last['phase']}")
    _print_standings(state_results(state))
    # Discord : le résumé part au moment où la semaine se ferme (lundi), une
    # seule fois par semaine, et un échec réseau ne casse pas le tick.
    if webhook_url():
        for week in closed_weeks:
            try:
                outcome = notify_week(store, week)
                if outcome.get("sent"):
                    print(f"discord: semaine {week} notifiée")
            except Exception as exc:  # pragma: no cover - dépend du réseau
                print(f"discord: échec semaine {week}: {exc}", file=sys.stderr)
        if state.current_date is not None:
            try:
                db = store.get_meta("db")
                players = load_player_info(db) if db and Path(db).exists() else {}
                outcome = notify_moves(
                    store, state.current_date.isoformat(), players=players
                )
                if outcome.get("sent"):
                    print(f"discord: moves du {outcome['day']} notifiés")
            except Exception as exc:  # pragma: no cover - dépend du réseau
                print(f"discord: échec moves du jour: {exc}", file=sys.stderr)
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    store = LeagueStore(args.league)
    state = store.load()
    results = state_results(state)
    week = results["weeks"] if state.phase == "final" else state.week
    print(
        f"season={state.season} phase={state.phase} week={week} "
        f"date={results['current_date']}"
    )
    _print_standings(results)
    bots = store.get_meta("bots") or {}
    print("bots:")
    for team_id in state.teams:
        print(f"  {team_id}: {bots.get(team_id, DEFAULT_BOT)}")
    return 0


def cmd_notify(args: argparse.Namespace) -> int:
    store = LeagueStore(args.league)
    if getattr(args, "moves", False):
        players = {}
        db = store.get_meta("db")
        if db and Path(db).exists():
            players = load_player_info(db)
        outcome = notify_moves(
            store,
            args.day,
            webhook=args.webhook,
            players=players,
            force=args.force,
            dry_run=args.dry_run,
        )
        if outcome.get("sent"):
            print(f"discord: moves du {outcome['day']} notifiés")
            return 0
        if args.dry_run and outcome.get("content"):
            print(f"--- moves du {outcome['day']} (dry run) ---")
            print(outcome["content"])
            return 0
        print(f"discord: rien envoyé ({outcome.get('reason')})")
        return 0 if outcome.get("reason") == "no moves" or outcome.get("day") else 1
    outcome = notify_week(
        store,
        args.week,
        webhook=args.webhook,
        force=args.force,
        dry_run=args.dry_run,
    )
    if outcome.get("sent"):
        print(f"discord: semaine {outcome['week']} notifiée")
        return 0
    reason = outcome.get("reason")
    if args.dry_run and outcome.get("content"):
        print(f"--- semaine {outcome['week']} (dry run) ---")
        print(outcome["content"])
        return 0
    print(f"discord: rien envoyé ({reason})")
    return 0 if outcome.get("week") is not None else 1


def cmd_configure(args: argparse.Namespace) -> int:
    if not args.bots and not args.availability and not args.db:
        raise SystemExit(
            "nothing to configure: provide --bots, --availability and/or --db"
        )
    store = LeagueStore(args.league)
    state = store.load()
    if args.bots:
        config = _parse_bot_config(args.bots, list(state.teams))
        store.set_meta("bots", config)
        print("bots configured:")
        for team_id in state.teams:
            print(f"  {team_id}: {config[team_id]}")
    if args.availability:
        store.set_meta("availability", args.availability)
        print(f"availability: {args.availability}")
    if args.db:
        store.set_meta("db", str(Path(args.db).resolve()))
        print(f"data db: {Path(args.db).resolve()}")
    return 0


def cmd_build_availability(args: argparse.Namespace) -> int:
    store = LeagueStore(args.league)
    state = store.load()
    meta = store.meta()
    db = meta["db"]
    conn = connect_ro(db)
    try:
        row = conn.execute(
            "SELECT MIN(game_date), MAX(game_date) FROM team_games WHERE season = ?",
            (state.season,),
        ).fetchone()
    finally:
        conn.close()
    if not row or not row[0]:
        raise SystemExit(f"no games for season {state.season}")
    start = date.fromisoformat(args.start or row[0])
    end = date.fromisoformat(args.end or row[1])
    print(f"season {state.season}: {start} -> {end}")
    rows = build_history(
        db,
        state.season,
        start,
        end,
        args.cache,
        refresh=args.refresh,
        progress=lambda message: print(message),
    )
    print(f"{rows} intervals written to player_availability_history")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    store = LeagueStore(args.league)
    state = store.load()
    meta = store.meta()
    players = load_player_info(meta["db"])
    results = state_results(state)
    path = write_report(args.out, results, players)
    print(f"report: {path}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from .viewer import serve

    serve(args.league, host=args.host, port=args.port)
    return 0


def cmd_export_static(args: argparse.Namespace) -> int:
    if args.interval and args.interval > 0:
        try:
            watch_static(
                args.league,
                args.out,
                draft_only=args.draft_only,
                interval=args.interval,
            )
        except KeyboardInterrupt:
            pass
        return 0
    files = export_static(args.league, args.out, draft_only=args.draft_only)
    print(f"static: {args.out} ({len(files)} fichiers)")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    store = LeagueStore(args.league)
    state = store.load()
    meta = store.meta()
    data = load_season(meta["db"], state.season)
    start_week = int(meta.get("start_week") or 1)
    if start_week > 1:
        slice_weeks(data, start_week)
    lineups = store.load_lineups(state.season)
    problems = verify_results(
        data,
        state.rules.scoring,
        state.rules.goalie_min_appearances,
        state.week_results,
        lineups,
    )
    expected = len(state.week_results) * 2
    if not problems:
        print(f"OK — {expected} scores recalculés depuis les lineups, aucun écart")
        return 0
    for problem in problems:
        print(problem)
    print(f"{len(problems)} écart(s) sur {expected} scores")
    return 1



DATA_RELEASES = {
    "2025-26": (
        "https://github.com/RealUlysse/bot-league/releases/download/"
        "data-2025-26/bot-league-2025-26.db.gz"
    ),
}


def cmd_check_bot(args: argparse.Namespace) -> int:
    result = check_bot(
        args.spec,
        db=args.db,
        season=args.season,
        prior=args.prior,
        start_week=args.start_week,
        days=args.days,
        full=args.full,
        seed=args.seed,
        teams=args.teams,
    )
    print(format_report(result))
    return 0 if result.ok else 1


def cmd_fetch_data(args: argparse.Namespace) -> int:
    """Download the facts snapshot for a season (release asset)."""
    import gzip
    import hashlib
    import shutil
    import urllib.request

    url = args.url or DATA_RELEASES.get(args.season)
    if not url:
        raise SystemExit(f"no snapshot published for {args.season}; pass --url")
    target = Path(args.out or f"data/bot-league-{args.season}.db")
    target.parent.mkdir(parents=True, exist_ok=True)
    archive = target.with_suffix(target.suffix + ".gz")
    print(f"downloading {url}")
    with urllib.request.urlopen(url, timeout=120) as response, archive.open("wb") as handle:
        shutil.copyfileobj(response, handle)
    if args.sha256:
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        if digest != args.sha256:
            archive.unlink()
            raise SystemExit(f"checksum mismatch: got {digest}")
        print("checksum ok")
    with gzip.open(archive, "rb") as source, target.open("wb") as handle:
        shutil.copyfileobj(source, handle)
    archive.unlink()
    print(f"wrote {target} ({target.stat().st_size / 1e6:.1f} MB)")
    return 0


def cmd_simulate(args: argparse.Namespace) -> int:
    db = Path(args.db)
    if not db.exists():
        raise SystemExit(f"database not found: {db}")

    data = load_season(db, args.season, args.prior)
    if getattr(args, "start_week", 1) and args.start_week > 1:
        slice_weeks(data, args.start_week)
    if args.weeks:
        truncate_weeks(data, args.weeks)

    teams = _parse_teams(args.teams)
    specs = [spec.strip() for spec in args.bots.split(",") if spec.strip()]
    bots = _build_bots(specs, teams, args.prior)

    engine = Engine(
        data=data,
        rules=LeagueRules(teams=len(teams), season_weeks=len(data.weeks)),
        teams=teams,
        bots=bots,
        seed=args.seed,
        data_path=db,
        weeks=len(data.weeks),
        availability=args.availability,
        runner=(
            SubprocessRunner()
            if getattr(args, "runner", "inprocess") == "subprocess"
            else None
        ),
    )
    results = engine.run()
    path = write_report(args.out, results, data.players)

    print(f"season={results['season']} weeks={results['weeks']}")
    _print_standings(results)
    print(f"report: {path}")
    return 0


# --------------------------------------------------------------------------- #
# Parser
# --------------------------------------------------------------------------- #


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bot-league")
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init", help="create the league database")
    init.add_argument("--league", default=DEFAULT_LEAGUE)
    init.add_argument("--db", default=os.environ.get("HOCKEY_DB", str(DEFAULT_DB)))
    init.add_argument("--season", default="2025-26")
    init.add_argument("--prior", default="2024-25")
    init.add_argument("--teams", default="alpha,beta,gamma,delta,epsilon,zeta")
    init.add_argument(
        "--seed",
        type=int,
        default=None,
        help="draft order seed; drawn at random and printed when omitted",
    )
    init.add_argument(
        "--start-week",
        type=int,
        default=1,
        help="first week of the season to play (1-based); a mid-season draft "
        "starts on the weeks that remain",
    )
    init.add_argument(
        "--bots",
        default=None,
        help="specs par équipe: 'mod:Bot,...' ou 'alpha=mod:Bot,...' (defaut NaiveBot)",
    )
    init.add_argument(
        "--availability", choices=["current", "history"], default="current"
    )
    init.add_argument("--force", action="store_true")
    init.set_defaults(func=cmd_init)

    draft = sub.add_parser("draft", help="run the snake draft")
    draft.add_argument("--league", default=DEFAULT_LEAGUE)
    draft.add_argument(
        "--min-pick-seconds",
        type=float,
        default=0.0,
        help="durée minimale par pick (le temps que ça se voie)",
    )
    draft.add_argument("--bots", default=None, help="override the configured bots")
    draft.add_argument(
        "--runner", choices=["inprocess", "subprocess"], default="inprocess"
    )
    draft.set_defaults(func=cmd_draft)

    tick = sub.add_parser("tick", help="process the next day(s)")
    tick.add_argument("--league", default=DEFAULT_LEAGUE)
    tick.add_argument("--bots", default=None, help="override the configured bots")
    tick.add_argument(
        "--runner", choices=["inprocess", "subprocess"], default="inprocess"
    )
    tick.add_argument("--days", type=int, default=1)
    tick.add_argument("--until", default=None, help="process until YYYY-MM-DD inclusive")
    tick.add_argument(
        "--ingest",
        default=None,
        help="shell command run before loading data (e.g. sync yesterday's NHL games)",
    )
    tick.set_defaults(func=cmd_tick)

    status = sub.add_parser("status", help="show phase, week and standings")
    status.add_argument("--league", default=DEFAULT_LEAGUE)
    status.set_defaults(func=cmd_status)

    configure = sub.add_parser("configure", help="set bots and/or availability source")
    configure.add_argument("--league", default=DEFAULT_LEAGUE)
    configure.add_argument(
        "--bots",
        default=None,
        help="'mod:Bot,...' (ordre des équipes) ou 'alpha=mod:Bot,...'",
    )
    configure.add_argument(
        "--availability", choices=["current", "history"], default=None
    )
    configure.add_argument("--db", default=None, help="nouveau chemin de la base data")
    configure.set_defaults(func=cmd_configure)

    availability = sub.add_parser(
        "build-availability", help="rebuild injury history from Wayback/ESPN"
    )
    availability.add_argument("--league", default=DEFAULT_LEAGUE)
    availability.add_argument("--cache", default="data/wayback")
    availability.add_argument("--start", default=None)
    availability.add_argument("--end", default=None)
    availability.add_argument("--refresh", action="store_true")
    availability.set_defaults(func=cmd_build_availability)

    report = sub.add_parser("report", help="write the static HTML report")
    report.add_argument("--league", default=DEFAULT_LEAGUE)
    report.add_argument("--out", default="reports")
    report.set_defaults(func=cmd_report)

    serve = sub.add_parser("serve", help="read-only web viewer")
    serve.add_argument("--league", default=DEFAULT_LEAGUE)
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.set_defaults(func=cmd_serve)

    export = sub.add_parser(
        "export-static", help="write the viewer as static HTML/JSON files"
    )
    export.add_argument("--league", default=DEFAULT_LEAGUE)
    export.add_argument("--out", default="site")
    export.add_argument(
        "--draft-only",
        action="store_true",
        help="only write draft/index.html and draft/draft.json",
    )
    export.add_argument(
        "--interval",
        type=float,
        default=0.0,
        help="watch league.db and regenerate on change (seconds between checks)",
    )
    export.set_defaults(func=cmd_export_static)

    check = sub.add_parser(
        "check-bot", help="run a bot for a few days and report errors and timings"
    )
    check.add_argument("spec", help="module:Class (constructed without argument)")
    check.add_argument(
        "--db", default=os.environ.get("HOCKEY_DB", str(DEFAULT_DB))
    )
    check.add_argument("--season", default="2025-26")
    check.add_argument("--prior", default="2024-25")
    check.add_argument("--start-week", type=int, default=1)
    check.add_argument("--days", type=int, default=10)
    check.add_argument("--full", action="store_true", help="play the whole season")
    check.add_argument("--seed", type=int, default=42)
    check.add_argument("--teams", type=int, default=6)
    check.set_defaults(func=cmd_check_bot)

    notify = sub.add_parser("notify", help="post a weekly summary to a Discord webhook")
    notify.add_argument("--league", default=DEFAULT_LEAGUE)
    notify.add_argument("--week", type=int, default=None, help="week to post (default: last closed)")
    notify.add_argument("--moves", action="store_true", help="post the day's moves instead of the weekly summary")
    notify.add_argument("--day", default=None, help="day for --moves (YYYY-MM-DD; default: current date)")
    notify.add_argument("--webhook", default=None, help="Discord webhook URL (default: $DISCORD_WEBHOOK_URL)")
    notify.add_argument("--dry-run", action="store_true", help="print the message, do not post")
    notify.add_argument("--force", action="store_true", help="re-post an already notified week")
    notify.set_defaults(func=cmd_notify)

    verify = sub.add_parser("verify", help="recompute every week from stored lineups")
    verify.add_argument("--league", default=DEFAULT_LEAGUE)
    verify.set_defaults(func=cmd_verify)

    fetch = sub.add_parser(
        "fetch-data", help="download the facts snapshot for a season"
    )
    fetch.add_argument("--season", default="2025-26")
    fetch.add_argument("--url", default=None)
    fetch.add_argument("--out", default=None)
    fetch.add_argument("--sha256", default=None)
    fetch.set_defaults(func=cmd_fetch_data)

    sim = sub.add_parser("simulate", help="simulate a full season in memory")
    sim.add_argument("--db", default=os.environ.get("HOCKEY_DB", str(DEFAULT_DB)))
    sim.add_argument("--season", default="2025-26")
    sim.add_argument("--prior", default="2024-25")
    sim.add_argument("--teams", default="alpha,beta,gamma,delta,epsilon,zeta")
    sim.add_argument("--weeks", type=int, default=None)
    sim.add_argument("--start-week", type=int, default=1)
    sim.add_argument("--seed", type=int, default=42)
    sim.add_argument("--bots", default=DEFAULT_BOT)
    sim.add_argument(
        "--availability", choices=["current", "history"], default="current"
    )
    sim.add_argument(
        "--runner", choices=["inprocess", "subprocess"], default="inprocess"
    )
    sim.add_argument("--out", default="reports")
    sim.set_defaults(func=cmd_simulate)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
