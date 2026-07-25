"""Command-line interface: ``check``, ``watch``, ``report``, ``simulate``."""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path
from typing import Optional

from pydantic import ValidationError

from .alerts import ConsoleNotifier, Notifier, SmtpNotifier, TwilioNotifier
from .analyze import HISTORY_LIMIT, Event, analyze_incident
from .checks import run_check
from .config import AppConfig, ConfigError, load_config
from .models import CheckResult
from .store import ResultStore

DEFAULT_DB = "watchtower.db"

log = logging.getLogger(__name__)


def build_notifiers(config: AppConfig) -> list[Notifier]:
    """Console always; SMTP and Twilio when configured."""
    notifiers: list[Notifier] = [ConsoleNotifier()]
    if config.alerts is not None:
        if config.alerts.smtp is not None:
            notifiers.append(SmtpNotifier(config.alerts.smtp))
        if config.alerts.twilio is not None:
            notifiers.append(TwilioNotifier(config.alerts.twilio))
    return notifiers


def detect_transition(
    previous: Optional[CheckResult], current: CheckResult
) -> Optional[Event]:
    """Classify the state change between two consecutive results.

    Returns ``"failure"`` on ok -> fail (or a failure on first sight),
    ``"recovery"`` on fail -> ok, and ``None`` when nothing changed.
    """
    previously_ok = previous.ok if previous is not None else True
    if previously_ok and not current.ok:
        return "failure"
    if not previously_ok and current.ok:
        return "recovery"
    return None


def process_result(
    result: CheckResult,
    store: ResultStore,
    notifiers: list[Notifier],
    config: Optional[AppConfig] = None,
) -> None:
    """Record *result*, and on a state change run analysis and alerting."""
    previous = store.last_result(result.check)
    store.record(result)
    event = detect_transition(previous, result)
    if event is None:
        return

    check_config = None
    if config is not None:
        check_config = next(
            (c for c in config.checks if c.name == result.check), None
        )
    history = store.recent_history(result.check, limit=HISTORY_LIMIT)
    assessment = analyze_incident(event, result, history, check_config)
    for notifier in notifiers:
        notifier.send(assessment, result)


def run_cycle(
    config: AppConfig, store: ResultStore, notifiers: list[Notifier]
) -> int:
    """Run every configured check once. Returns the number of failures."""
    failures = 0
    for check in config.checks:
        result = run_check(check)
        marker = "OK  " if result.ok else "FAIL"
        print(
            f"{marker} {result.check:<24} status={result.status_code} "
            f"{result.latency_ms:.0f}ms"
        )
        process_result(result, store, notifiers, config)
        if not result.ok:
            failures += 1
    return failures


def cmd_check(args: argparse.Namespace) -> int:
    """Run all checks a single time (``--once`` is the default behaviour)."""
    config = load_config(args.config)
    store = ResultStore(args.db)
    try:
        failures = run_cycle(config, store, build_notifiers(config))
    finally:
        store.close()
    return 1 if failures else 0


def cmd_watch(args: argparse.Namespace) -> int:
    """Run checks in a loop every ``--interval`` seconds until Ctrl-C."""
    config = load_config(args.config)
    store = ResultStore(args.db)
    notifiers = build_notifiers(config)
    print(
        f"Watching {len(config.checks)} check(s) every {args.interval}s. "
        "Press Ctrl-C to stop."
    )
    try:
        while True:
            run_cycle(config, store, notifiers)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        store.close()
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    """Print uptime percentage and latency stats per check."""
    if not Path(args.db).is_file():
        print(f"No database found at {args.db}. Run some checks first.")
        return 1
    store = ResultStore(args.db)
    try:
        rows = store.summary()
    finally:
        store.close()
    if not rows:
        print("No results recorded yet.")
        return 0

    header = (
        f"{'CHECK':<24} {'RUNS':>6} {'UPTIME':>8} "
        f"{'AVG MS':>8} {'MAX MS':>8} {'LAST':>6}"
    )
    print(header)
    print("-" * len(header))
    for row in rows:
        last = "-" if row["last_ok"] is None else ("ok" if row["last_ok"] else "FAIL")
        print(
            f"{row['check']:<24} {row['total']:>6} {row['uptime_pct']:>7.1f}% "
            f"{row['avg_latency_ms']:>8.0f} {row['max_latency_ms']:>8.0f} {last:>6}"
        )
    return 0


def cmd_simulate(args: argparse.Namespace) -> int:
    """Replay canned results through the incident pipeline (console only).

    Uses an in-memory store, so simulations never pollute real history.
    """
    path = Path(args.file)
    if not path.is_file():
        print(f"Simulation file not found: {path}", file=sys.stderr)
        return 1
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        results = [CheckResult.model_validate(item) for item in raw]
    except (json.JSONDecodeError, ValidationError, TypeError) as exc:
        print(f"Invalid simulation file {path}: {exc}", file=sys.stderr)
        return 1

    store = ResultStore(":memory:")
    notifiers: list[Notifier] = [ConsoleNotifier()]
    try:
        for result in results:
            marker = "OK  " if result.ok else "FAIL"
            print(
                f"{marker} {result.check:<24} status={result.status_code} "
                f"{result.latency_ms:.0f}ms"
            )
            process_result(result, store, notifiers)
    finally:
        store.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Construct the argument parser for ``python -m watchtower``."""
    parser = argparse.ArgumentParser(
        prog="watchtower",
        description=(
            "AI-powered uptime monitor: runs health checks, detects state "
            "changes, and sends alerts that explain what broke."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    check = sub.add_parser("check", help="Run all configured checks once.")
    check.add_argument("--config", required=True, help="Path to the YAML config.")
    check.add_argument(
        "--once",
        action="store_true",
        help="Run a single pass (the default; use 'watch' for a loop).",
    )
    check.add_argument("--db", default=DEFAULT_DB, help="SQLite history file.")
    check.set_defaults(func=cmd_check)

    watch = sub.add_parser("watch", help="Run checks continuously.")
    watch.add_argument("--config", required=True, help="Path to the YAML config.")
    watch.add_argument(
        "--interval", type=float, default=60.0, help="Seconds between cycles."
    )
    watch.add_argument("--db", default=DEFAULT_DB, help="SQLite history file.")
    watch.set_defaults(func=cmd_watch)

    report = sub.add_parser("report", help="Show uptime and latency stats.")
    report.add_argument("--db", default=DEFAULT_DB, help="SQLite history file.")
    report.set_defaults(func=cmd_report)

    simulate = sub.add_parser(
        "simulate",
        help="Replay canned results through the incident pipeline.",
    )
    simulate.add_argument(
        "--file", required=True, help="JSON file of CheckResult objects."
    )
    simulate.set_defaults(func=cmd_simulate)

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    """Entry point used by ``python -m watchtower``."""
    logging.basicConfig(
        level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s"
    )
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
