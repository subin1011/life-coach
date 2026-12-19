"""Command-line interface (thin: parse, call the service, print)."""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable, Sequence
from datetime import date
from pathlib import Path

from lifecoach.auth import local_principal, principal_scope
from lifecoach.config import data_dir
from lifecoach.delivery.run import deliver_reminders
from lifecoach.domains import DomainRegistry
from lifecoach.dto import ProgressOut
from lifecoach.errors import CoachError, ValidationFailedError
from lifecoach.routing import SourcePreferenceStore, resolve_source, routed_service_factory
from lifecoach.service import ERASE_CONFIRMATION, CoachService, GoalSpec
from lifecoach.storage import StoreRegistry
from lifecoach.storage.local_store import LOCAL_USER_ID

# Commands that read or write goal data: they accept --source (ADR-0004).
SOURCE_OPTION = argparse.ArgumentParser(add_help=False)
SOURCE_OPTION.add_argument(
    "--source",
    default=None,
    help="Store to use for this call: local or cloud (default: the saved default source)",
)


def build_parser() -> argparse.ArgumentParser:
    """Define the command tree."""
    parser = argparse.ArgumentParser(prog="lifecoach", description="Your life coach.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("domains", help="List life domains")
    source = sub.add_parser("source", help="Show or set the default goal source")
    source_sub = source.add_subparsers(dest="source_command", required=True)
    source_sub.add_parser("show", help="Show the saved default and what calls will use")
    source_set = source_sub.add_parser("set", help="Save the default source")
    source_set.add_argument("kind", help="local or cloud")
    source_sub.add_parser("clear", help="Remove the saved default source")
    add = sub.add_parser("add-goal", help="Add a SMART goal", parents=[SOURCE_OPTION])
    add.add_argument("--domain", default="career")
    add.add_argument("--title", required=True)
    add.add_argument("--unit", required=True)
    add.add_argument("--start", type=float, default=0.0)
    add.add_argument("--target", type=float, required=True)
    add.add_argument("--deadline", type=date.fromisoformat, required=True, help="YYYY-MM-DD")
    add.add_argument("--why", default="")
    sub.add_parser("goals", help="Show active goals and pace", parents=[SOURCE_OPTION])
    check = sub.add_parser("checkin", help="Record progress", parents=[SOURCE_OPTION])
    check.add_argument("goal_id")
    check.add_argument("value", type=float)
    check.add_argument("--note", default="")
    deliver = sub.add_parser(
        "deliver-reminders", help="Run the push delivery worker (email and webhook reminders)"
    )
    deliver.add_argument("--once", action="store_true", help="Do one pass and exit")
    review = sub.add_parser("review", help="Weekly accountability review", parents=[SOURCE_OPTION])
    review.add_argument("--domain")
    export = sub.add_parser(
        "export",
        help="Write all your data as JSON (stdout, or --out FILE)",
        parents=[SOURCE_OPTION],
    )
    export.add_argument("--out", type=Path, help="Write to this file (owner-only) instead")
    erase = sub.add_parser(
        "erase",
        help="PERMANENTLY delete all goals and check-ins in one store (see --source)",
        parents=[SOURCE_OPTION],
    )
    erase.add_argument("--confirm", default="", help=f'Must be exactly "{ERASE_CONFIRMATION}"')
    return parser


def _format_report(report: ProgressOut) -> str:
    goal = report.goal
    line = (
        f"[{goal.id}] {goal.title}: {report.current:g}/{goal.target_value:g} {goal.unit} "
        f"({report.percent:g}%, {report.pace.value})"
    )
    if report.next_milestone:
        ms = report.next_milestone
        line += f" next: {ms.value:g} by {ms.on.isoformat()}"
    return line


def main(argv: Sequence[str] | None = None, service: CoachService | None = None) -> int:
    """Run the CLI. ``service`` is injectable for tests (then ``--source`` is refused)."""
    args = build_parser().parse_args(argv)
    try:
        if args.command == "deliver-reminders":
            return deliver_reminders(once=args.once)
        root = data_dir()
        if args.command == "source":
            return _cmd_source(args, root)
        if service is None:
            service = _local_service(root, getattr(args, "source", None))
        elif getattr(args, "source", None) is not None:
            raise ValidationFailedError(["--source cannot be used with an injected service."])
        return _dispatch(args, service)
    except CoachError as error:
        print(f"Error: {error.message}")
        return 1


def _local_service(root: Path, source: str | None) -> CoachService:
    """The service for this machine's stores, routed by ``source`` or the saved default."""
    factory = routed_service_factory(
        StoreRegistry.for_local(root),
        DomainRegistry(root / "domains"),
        SourcePreferenceStore(root),
    )
    # The CLI is the single local user: its repository is built for that fixed principal.
    with principal_scope(local_principal(LOCAL_USER_ID)):
        return factory(source)


def _cmd_source(args: argparse.Namespace, root: Path) -> int:
    """Show, set or clear the saved default source. Never reads goal content."""
    preference = SourcePreferenceStore(root)
    configured = StoreRegistry.for_local(root).configured()
    if args.source_command == "set":
        kind = preference.set(args.kind)
        print(f"Default source set to {kind.value}.")
        if kind not in configured:
            print(
                f"Note: this machine has no {kind.value} store, so calls will fail until you "
                "run `lifecoach source clear`."
            )
        return 0
    if args.source_command == "clear":
        preference.clear()
        print("Default source cleared.")
        return 0
    saved = preference.get()
    print(f"Saved default: {saved.value if saved else 'none'}")
    print(f"Configured stores: {', '.join(sorted(kind.value for kind in configured)) or 'none'}")
    try:
        effective = resolve_source(None, saved, configured).value
        print(f"Calls without --source use: {effective}")
    except CoachError as error:
        print(f"Calls without --source: {error.message}")
    return 0


def _cmd_domains(args: argparse.Namespace, service: CoachService) -> None:
    for domain in service.domains():
        print(f"{domain.key}: {domain.description}")


def _cmd_add_goal(args: argparse.Namespace, service: CoachService) -> None:
    spec = GoalSpec(
        domain=args.domain,
        title=args.title,
        unit=args.unit,
        target_value=args.target,
        deadline=args.deadline,
        start_value=args.start,
        why=args.why,
    )
    print(f"Added goal {service.add_goal(spec).id}")


def _cmd_goals(args: argparse.Namespace, service: CoachService) -> None:
    for report in service.reports():
        print(_format_report(report))


def _cmd_checkin(args: argparse.Namespace, service: CoachService) -> None:
    service.check_in(args.goal_id, args.value, args.note)
    print("Check-in recorded")


def _cmd_review(args: argparse.Namespace, service: CoachService) -> None:
    review = service.weekly_review(args.domain)
    print(f"Streak: {review.streak_weeks} week(s)")
    for report in review.reports:
        print(_format_report(report))
    for prompt in review.prompts:
        print(f"? {prompt}")


def _cmd_export(args: argparse.Namespace, service: CoachService) -> None:
    document = service.export_data().model_dump_json(indent=2)
    if args.out is None:
        print(document)
        return
    # Owner-only from creation (and enforced again below for a file that already existed).
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(args.out, flags, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)  # also tightens a file that already existed
            handle.write(document + "\n")
    except OSError as error:
        raise ValidationFailedError([f"Cannot write {args.out}: {error.strerror}."]) from error
    print(f"Exported to {args.out}")


def _cmd_erase(args: argparse.Namespace, service: CoachService) -> None:
    result = service.delete_all_data(args.confirm)
    print(
        f"Erased {result.goals_deleted} goal(s), {result.drafts_deleted} draft(s) and "
        f"{result.check_ins_deleted} check-in(s)."
    )


COMMANDS: dict[str, Callable[[argparse.Namespace, CoachService], None]] = {
    "domains": _cmd_domains,
    "add-goal": _cmd_add_goal,
    "goals": _cmd_goals,
    "checkin": _cmd_checkin,
    "review": _cmd_review,
    "export": _cmd_export,
    "erase": _cmd_erase,
}


def _dispatch(args: argparse.Namespace, service: CoachService) -> int:
    COMMANDS[args.command](args, service)
    return 0
