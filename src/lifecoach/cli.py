"""Command-line interface (thin: parse, call the service, print)."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from datetime import date

from lifecoach.config import data_dir
from lifecoach.domains import DomainRegistry
from lifecoach.dto import ProgressOut
from lifecoach.errors import CoachError
from lifecoach.service import CoachService, GoalSpec
from lifecoach.storage import LocalOwner, StoreKind, StoreRegistry


def build_parser() -> argparse.ArgumentParser:
    """Define the command tree."""
    parser = argparse.ArgumentParser(prog="lifecoach", description="Your life coach.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("domains", help="List life domains")
    add = sub.add_parser("add-goal", help="Add a SMART goal")
    add.add_argument("--domain", default="career")
    add.add_argument("--title", required=True)
    add.add_argument("--unit", required=True)
    add.add_argument("--start", type=float, default=0.0)
    add.add_argument("--target", type=float, required=True)
    add.add_argument("--deadline", type=date.fromisoformat, required=True, help="YYYY-MM-DD")
    add.add_argument("--why", default="")
    sub.add_parser("goals", help="Show active goals and pace")
    check = sub.add_parser("checkin", help="Record progress")
    check.add_argument("goal_id")
    check.add_argument("value", type=float)
    check.add_argument("--note", default="")
    review = sub.add_parser("review", help="Weekly accountability review")
    review.add_argument("--domain")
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
    """Run the CLI. ``service`` is injectable for tests."""
    args = build_parser().parse_args(argv)
    if service is None:
        root = data_dir()
        repo = StoreRegistry.for_local(root).get(StoreKind.LOCAL, LocalOwner())
        service = CoachService(repo, DomainRegistry(root / "domains"))
    try:
        return _dispatch(args, service)
    except CoachError as error:
        print(f"Error: {error.message}")
        return 1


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


COMMANDS: dict[str, Callable[[argparse.Namespace, CoachService], None]] = {
    "domains": _cmd_domains,
    "add-goal": _cmd_add_goal,
    "goals": _cmd_goals,
    "checkin": _cmd_checkin,
    "review": _cmd_review,
}


def _dispatch(args: argparse.Namespace, service: CoachService) -> int:
    COMMANDS[args.command](args, service)
    return 0
