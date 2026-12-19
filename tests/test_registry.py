import ast
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from lifecoach import service as service_module
from lifecoach.domains import DomainRegistry
from lifecoach.errors import CoachError, ErrorCode, StoreNotConfiguredError, ValidationFailedError
from lifecoach.ids import is_ulid
from lifecoach.models import CheckIn, Goal
from lifecoach.service import CoachService, GoalSpec
from lifecoach.storage import (
    JsonFileRepository,
    LocalOwner,
    Repository,
    StoreKind,
    StoreRegistry,
    local_factory,
    verified_once,
)
from lifecoach.storage.base import (
    Attempt,
    DataExport,
    DeletionReport,
    GoalPage,
    GoalQuery,
    page_of,
)

TODAY = date(2026, 1, 15)


class FakeRepository(Repository):
    def __init__(self, owner_id: str = "") -> None:
        self.owner_id = owner_id
        self.goals: dict[str, Goal] = {}
        self.check_ins: list[CheckIn] = []

    def save_goal(self, goal: Goal) -> Goal:
        self.goals[goal.id] = goal
        return goal

    def list_goals(self) -> list[Goal]:
        return list(self.goals.values())

    def get_goal(self, goal_id: str) -> Goal | None:
        return self.goals.get(goal_id)

    def query_goals(self, query: GoalQuery) -> GoalPage:
        found = sorted((g for g in self.goals.values() if query.matches(g)), key=lambda g: g.id)
        return page_of([g for g in found if query.after is None or g.id > query.after], query.limit)

    def run_idempotent(self, tool, key, fingerprint, operation, ref=None):
        return operation(self, Attempt(ref))

    def export_data(self):
        return DataExport(tuple(self.goals.values()), tuple(self.check_ins))

    def delete_all_data(self):
        report = DeletionReport(len(self.goals), len(self.check_ins))
        self.goals.clear()
        self.check_ins.clear()
        return report

    def add_check_in(self, check_in: CheckIn) -> None:
        self.check_ins.append(check_in)

    def list_check_ins(self, goal_id: str | None = None) -> list[CheckIn]:
        return [c for c in self.check_ins if goal_id in (None, c.goal_id)]


class Owner:
    def __init__(self, user_id: str) -> None:
        self.user_id = user_id


SPEC = GoalSpec(
    "career", "Land a senior role", "interviews", 10, TODAY.replace(month=4), why="Growth"
)


def test_local_store_is_a_user_scoped_file_repository(tmp_path, goal):
    registry = StoreRegistry.for_local(tmp_path)
    saved = registry.get(StoreKind.LOCAL, Owner("alice")).save_goal(goal)
    assert registry.get(StoreKind.LOCAL, Owner("alice")).list_goals() == [saved]
    assert registry.get(StoreKind.LOCAL, Owner("bob")).list_goals() == []
    assert (tmp_path / "users" / "alice" / "goals.json").exists()


def test_default_local_owner_matches_legacy_location(tmp_path, goal):
    saved = JsonFileRepository(tmp_path).save_goal(goal)
    repo = StoreRegistry.for_local(tmp_path).get(StoreKind.LOCAL, LocalOwner())
    assert repo.list_goals() == [saved]


def test_unconfigured_cloud_store_raises_typed_error(tmp_path):
    registry = StoreRegistry.for_local(tmp_path)
    with pytest.raises(StoreNotConfiguredError, match="cloud store is not configured") as caught:
        registry.get(StoreKind.CLOUD, LocalOwner())
    assert caught.value.code is ErrorCode.STORE_NOT_CONFIGURED
    assert isinstance(caught.value, CoachError)


def test_empty_registry_configures_nothing():
    with pytest.raises(StoreNotConfiguredError):
        StoreRegistry().get(StoreKind.LOCAL, LocalOwner())


def test_register_adds_and_replaces_factories(tmp_path):
    registry = StoreRegistry.for_local(tmp_path)
    registry.register(StoreKind.CLOUD, lambda owner: FakeRepository(owner.user_id))
    cloud = registry.get(StoreKind.CLOUD, Owner("u1"))
    assert isinstance(cloud, FakeRepository)
    assert cloud.owner_id == "u1"
    registry.register(StoreKind.LOCAL, lambda owner: FakeRepository("replaced"))
    replaced = registry.get(StoreKind.LOCAL, LocalOwner())
    assert isinstance(replaced, FakeRepository)
    assert replaced.owner_id == "replaced"


def test_constructor_copies_factories():
    factories = {StoreKind.LOCAL: lambda owner: FakeRepository()}
    registry = StoreRegistry(factories)
    factories.clear()
    assert isinstance(registry.get(StoreKind.LOCAL, LocalOwner()), FakeRepository)


def test_local_factory_builds_json_repository(tmp_path):
    assert isinstance(local_factory(tmp_path)(LocalOwner()), JsonFileRepository)


@pytest.mark.parametrize(
    "user_id", ["", "..", ".", "../evil", "a/b", "a\\b", "-lead", "x" * 129, "a b", "é", "alice\n"]
)
def test_unsafe_user_ids_are_rejected(tmp_path, user_id):
    with pytest.raises(ValidationFailedError, match="user_id"):
        StoreRegistry.for_local(tmp_path).get(StoreKind.LOCAL, Owner(user_id))
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "user_id", ["local", "u1", "01HZX3K9Q7M2V8T4N6B5C0D1EF", "a_b-c", "x" * 128]
)
def test_safe_user_ids_are_accepted(tmp_path, user_id):
    JsonFileRepository(tmp_path, user_id)


def test_service_runs_unchanged_on_a_fake_repository():
    repo = FakeRepository()
    registry = StoreRegistry({StoreKind.LOCAL: lambda owner: repo})
    service = CoachService(
        registry.get(StoreKind.LOCAL, LocalOwner()), DomainRegistry(), today=lambda: TODAY
    )
    goal_id = service.add_goal(SPEC).id
    service.check_in(goal_id, 3)
    assert [g.id for g in repo.goals.values()] == [goal_id]
    assert service.reports()[0].current == 3


def test_new_goals_get_ulids_and_legacy_ids_stay_readable(tmp_path, goal):
    repo = JsonFileRepository(tmp_path)
    legacy = replace(goal, id="a1b2c3d4")
    repo.save_goal(legacy)
    service = CoachService(repo, DomainRegistry(), today=lambda: TODAY)
    created = service.add_goal(SPEC).id
    assert is_ulid(created)
    assert not is_ulid(legacy.id)
    service.check_in("a1b2c3d4", 1)
    service.check_in(created, 1)
    assert {g.id for g in repo.list_goals()} == {"a1b2c3d4", created}


def test_service_module_never_touches_the_filesystem_or_sql():
    tree = ast.parse(Path(service_module.__file__).read_text(encoding="utf-8"))
    imported = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        (node.module or "").split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
    }
    assert not imported & {"os", "pathlib", "json", "shutil", "sqlalchemy", "psycopg"}


def test_registry_validates_owner_before_any_factory_runs():
    calls = []
    registry = StoreRegistry(
        {StoreKind.CLOUD: lambda owner: calls.append(owner) or FakeRepository()}
    )
    with pytest.raises(ValidationFailedError):
        registry.get(StoreKind.CLOUD, Owner("../x"))
    assert calls == []


def test_verified_once_checks_before_the_first_repository_and_then_never_again(
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    factory = verified_once(local_factory(tmp_path), lambda: calls.append("verify"))
    assert calls == []  # nothing runs at construction
    factory(LocalOwner())
    factory(LocalOwner())
    assert calls == ["verify"]


def test_verified_once_fails_closed_and_retries_until_the_check_passes(tmp_path: Path) -> None:
    healthy = False

    def verify() -> None:
        if not healthy:
            raise RuntimeError("not isolated")

    factory = verified_once(local_factory(tmp_path), verify)
    for _ in range(2):
        with pytest.raises(RuntimeError, match="not isolated"):
            factory(LocalOwner())
    healthy = True
    assert factory(LocalOwner()) is not None


def test_verified_once_runs_the_check_once_under_concurrent_first_calls(tmp_path: Path) -> None:
    count = 0

    def verify() -> None:
        nonlocal count
        count += 1

    factory = verified_once(local_factory(tmp_path), verify)
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _: factory(LocalOwner()), range(32)))
    assert count == 1
