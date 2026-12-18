from datetime import date

import pytest

from lifecoach.domains import DomainRegistry
from lifecoach.models import Goal
from lifecoach.service import CoachService
from lifecoach.storage import JsonFileRepository

TODAY = date(2026, 1, 15)


@pytest.fixture
def goal() -> Goal:
    return Goal(
        id="g1",
        domain="career",
        title="Land a senior role",
        unit="interviews",
        start_value=0,
        target_value=10,
        start_date=date(2026, 1, 1),
        deadline=date(2026, 4, 1),
        why="Growth",
    )


@pytest.fixture
def service(tmp_path) -> CoachService:
    ids = iter(f"id{n}" for n in range(100))
    return CoachService(
        JsonFileRepository(tmp_path),
        DomainRegistry(tmp_path / "domains"),
        today=lambda: TODAY,
        new_id=lambda: next(ids),
    )
