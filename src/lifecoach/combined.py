"""Combined local and cloud goal view (T28, D3, ADR-0004).

Every active, formatted goal from both stores, once each. A copy (a goal whose ``origin_id`` names
a goal in the other store) is dropped from the list; its original lists the copy's store in
``also_in``. The view is read-only and says per store whether it was read, so a cloud failure
shows local goals and an honest status instead of an empty or silently partial list.

Only the cloud side leaves the machine, and only with the user's own token and goal ids. Local
goal text is never sent to the cloud (T29 is where a user chooses to copy goal text).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from typing import Literal, Protocol

from lifecoach.dto import ProgressOut, _Out
from lifecoach.storage.registry import StoreKind

SourceStatus = Literal["ok", "not_configured", "unavailable"]
CLOUD_UNAVAILABLE_MESSAGE = "The cloud store could not be read; showing local goals only."
CLOUD_NOT_CONFIGURED_MESSAGE = "No cloud store is configured on this machine."


class CloudReader(Protocol):
    """Reads the user's active goal progress from the cloud store."""

    async def reports(self) -> list[ProgressOut]:
        """Progress of every active, formatted cloud goal.

        Raises :class:`CloudUnavailableError` when the cloud cannot be read.
        """
        ...


class CloudUnavailableError(Exception):
    """The cloud store could not be read; the message is a short, secret-free reason."""


class CombinedSource(_Out):
    """How one store fared in the combined view."""

    kind: StoreKind
    status: SourceStatus
    message: str


class CombinedGoal(_Out):
    """One goal in the combined view, with the other stores that hold a copy of it."""

    report: ProgressOut
    also_in: tuple[StoreKind, ...]


class CombinedViewOut(_Out):
    """The combined goals plus the status of each store."""

    goals: tuple[CombinedGoal, ...]
    sources: tuple[CombinedSource, ...]


def merge_reports(
    local: Sequence[ProgressOut], cloud: Sequence[ProgressOut]
) -> tuple[CombinedGoal, ...]:
    """Each goal once: copies are dropped and recorded on their original (ADR-0004).

    A copy whose original is not in either list (for example, the original is paused) stays
    visible on its own. The result is ordered by deadline, then id, so it is stable.
    """
    everything = [*local, *cloud]
    present = {report.goal.id for report in everything}
    copies = [
        (report, origin)
        for report in everything
        if (origin := report.goal.source.origin_id) is not None and origin in present
    ]
    copy_ids = {copy.goal.id for copy, _ in copies}
    also_in: dict[str, list[StoreKind]] = defaultdict(list)
    for copy, origin in copies:
        also_in[origin].append(StoreKind(copy.goal.source.kind.value))
    visible = sorted(
        (report for report in everything if report.goal.id not in copy_ids),
        key=lambda report: (report.goal.deadline, report.goal.id),
    )
    return tuple(
        CombinedGoal(report=report, also_in=tuple(also_in.get(report.goal.id, ())))
        for report in visible
    )


async def combined_view(local: Sequence[ProgressOut], cloud: CloudReader | None) -> CombinedViewOut:
    """The combined view of ``local`` goals and the cloud store (``None`` when not configured)."""
    local_source = CombinedSource(
        kind=StoreKind.LOCAL, status="ok", message="Read from this machine."
    )
    if cloud is None:
        return CombinedViewOut(
            goals=merge_reports(local, []),
            sources=(
                local_source,
                CombinedSource(
                    kind=StoreKind.CLOUD,
                    status="not_configured",
                    message=CLOUD_NOT_CONFIGURED_MESSAGE,
                ),
            ),
        )
    try:
        remote = await cloud.reports()
    except CloudUnavailableError:
        return CombinedViewOut(
            goals=merge_reports(local, []),
            sources=(
                local_source,
                CombinedSource(
                    kind=StoreKind.CLOUD, status="unavailable", message=CLOUD_UNAVAILABLE_MESSAGE
                ),
            ),
        )
    return CombinedViewOut(
        goals=merge_reports(local, remote),
        sources=(
            local_source,
            CombinedSource(kind=StoreKind.CLOUD, status="ok", message="Read from the cloud."),
        ),
    )
