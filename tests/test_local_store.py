import json
import multiprocessing
import os
import stat
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from filelock import FileLock

from lifecoach.errors import (
    ConflictError,
    GoalNotFormattedError,
    NotFoundError,
    ValidationFailedError,
)
from lifecoach.localfile import DraftGoal, Provenance
from lifecoach.models import CheckIn, GoalState
from lifecoach.storage import LocalGoalStore
from lifecoach.storage.json_files import JsonFileRepository
from storage_contract import make_goal

FIXED = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def store(tmp_path):
    return LocalGoalStore(tmp_path, clock=lambda: FIXED)


def goals_path(tmp_path):
    return tmp_path / "users" / "local" / "goals.json"


def test_json_file_repository_is_the_old_name_of_the_store():
    assert JsonFileRepository is LocalGoalStore


def test_files_and_folder_are_owner_only(store, tmp_path):
    store.save_goal(make_goal())
    assert stat.S_IMODE(goals_path(tmp_path).stat().st_mode) == 0o600
    assert stat.S_IMODE(goals_path(tmp_path).parent.stat().st_mode) == 0o700


def test_write_leaves_no_temporary_files(store, tmp_path):
    store.save_goal(make_goal())
    assert not list(goals_path(tmp_path).parent.glob("*.tmp"))


def test_failed_write_keeps_old_contents_and_cleans_up(store, tmp_path, monkeypatch):
    store.save_goal(make_goal(1))
    before = goals_path(tmp_path).read_text(encoding="utf-8")

    def boom(self, target):
        raise OSError("disk full")

    monkeypatch.setattr(type(goals_path(tmp_path)), "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        store.save_goal(make_goal(2))
    monkeypatch.undo()
    assert goals_path(tmp_path).read_text(encoding="utf-8") == before
    assert not list(goals_path(tmp_path).parent.glob("*.tmp"))


def test_backups_keep_the_last_three_versions_newest_first(store, tmp_path):
    saved = store.save_goal(make_goal(1))
    for title in ("v2", "v3", "v4", "v5"):
        saved = store.save_goal(replace(saved, title=title))
    folder = goals_path(tmp_path).parent
    titles = [
        json.loads((folder / f"goals.json.bak.{n}").read_text(encoding="utf-8"))[0]["title"]
        for n in (1, 2, 3)
    ]
    assert titles == ["v4", "v3", "v2"]
    assert not (folder / "goals.json.bak.4").exists()


def test_first_write_has_no_backup(store, tmp_path):
    store.save_goal(make_goal())
    assert not list(goals_path(tmp_path).parent.glob("*.bak.*"))


@pytest.mark.parametrize("content", ["{not json", "[1, 2]", '{"a": 1}', "\udcff"])
def test_unreadable_file_fails_and_is_left_untouched(store, tmp_path, content):
    folder = goals_path(tmp_path).parent
    folder.mkdir(parents=True)
    goals_path(tmp_path).write_bytes(content.encode("utf-8", "surrogateescape"))
    original = goals_path(tmp_path).read_bytes()
    with pytest.raises(ValidationFailedError, match="left untouched"):
        store.list_goals()
    with pytest.raises(ValidationFailedError):
        store.save_goal(make_goal())
    assert goals_path(tmp_path).read_bytes() == original
    assert not list(folder.glob("*.bak.*"))


def test_a_busy_store_is_a_conflict_not_a_hang(tmp_path):
    store = LocalGoalStore(tmp_path, lock_timeout=0.05)
    store.save_goal(make_goal(1))
    with FileLock(goals_path(tmp_path).parent / ".lock"):
        with pytest.raises(ConflictError, match="busy"):
            store.save_goal(make_goal(2))
        assert len(store.list_goals()) == 1  # reads never wait


def _add_goal(root: str, n: int) -> None:
    LocalGoalStore(Path(root)).save_goal(make_goal(n))


def test_concurrent_processes_do_not_lose_writes(tmp_path):
    ctx = multiprocessing.get_context("spawn" if os.name == "nt" else "fork")
    procs = [ctx.Process(target=_add_goal, args=(str(tmp_path), n)) for n in range(1, 9)]
    for p in procs:
        p.start()
    for p in procs:
        p.join()
    assert all(p.exitcode == 0 for p in procs)
    assert len(LocalGoalStore(tmp_path).list_goals()) == 8


def test_draft_round_trips_and_stays_out_of_list_goals(store):
    saved = store.save_draft(DraftGoal(id="d1", title="Get fit", notes="in my words"))
    assert saved.updated_at == FIXED
    assert store.get("d1") == saved
    assert store.list_drafts() == [saved]
    assert store.list_goals() == []


def test_draft_update_uses_the_version_token(store):
    saved = store.save_draft(DraftGoal(id="d1"))
    newer = store.save_draft(replace(saved, title="Run"))
    assert newer.updated_at > saved.updated_at
    with pytest.raises(ConflictError):
        store.save_draft(replace(saved, title="stale"))
    with pytest.raises(NotFoundError):
        store.save_draft(replace(newer, id="nope"))


def test_complete_goal_in_draft_state_is_listed_as_a_draft_and_a_goal(store):
    saved = store.save_goal(make_goal(state=GoalState.DRAFT))
    assert store.list_goals() == [saved]
    assert store.list_drafts() == [saved]


def test_saving_a_goal_over_a_draft_promotes_it_keeping_the_id(store):
    draft = store.save_draft(DraftGoal(id="g1", title="Get fit"))
    goal = make_goal(id="g1", updated_at=draft.updated_at)
    promoted = store.save_goal(goal)
    assert [g.id for g in store.list_goals()] == ["g1"]
    assert store.list_drafts() == []
    assert promoted.updated_at > draft.updated_at


def test_promoting_with_a_stale_token_is_a_conflict(store):
    store.save_draft(DraftGoal(id="g1"))
    with pytest.raises(ConflictError):
        store.save_goal(make_goal(id="g1"))


def test_a_formatted_goal_cannot_go_back_to_a_draft(store):
    goal = store.save_goal(make_goal(id="g1"))
    with pytest.raises(ConflictError, match="already formatted"):
        store.save_draft(DraftGoal(id="g1", updated_at=goal.updated_at))


def test_check_ins_need_a_formatted_goal(store):
    store.save_draft(DraftGoal(id="d1"))
    check_in = CheckIn(goal_id="d1", on=date(2026, 1, 2), value=1)
    with pytest.raises(GoalNotFormattedError):
        store.add_check_in(check_in)
    with pytest.raises(NotFoundError):
        store.add_check_in(replace(check_in, goal_id="missing"))
    assert store.list_check_ins() == []


def test_get_unknown_id_is_none(store):
    assert store.get("missing") is None


def test_a_formatted_file_that_breaks_its_contract_is_an_error(store, tmp_path):
    store.save_goal(make_goal(id="g1"))
    rows = json.loads(goals_path(tmp_path).read_text(encoding="utf-8"))
    rows[0]["state"] = "formatted"
    del rows[0]["title"]
    goals_path(tmp_path).write_text(json.dumps(rows), encoding="utf-8")
    with pytest.raises(ValidationFailedError, match="not valid"):
        store.list_goals()


def _write_rows(tmp_path, rows):
    goals_path(tmp_path).parent.mkdir(parents=True, exist_ok=True)
    goals_path(tmp_path).write_text(json.dumps(rows), encoding="utf-8")


def test_complete_draft_with_notes_and_provenance_keeps_them(store):
    full = {
        "domain": "career",
        "title": "T",
        "unit": "u",
        "start_value": 1,
        "target_value": 5,
        "start_date": date(2026, 1, 1),
        "deadline": date(2026, 2, 1),
        "why": "w",
    }
    saved = store.save_draft(
        DraftGoal(id="d1", notes="my words", provenance={"title": Provenance.USER}, **full)
    )
    assert isinstance(store.get("d1"), DraftGoal)
    assert store.get("d1") == saved
    assert store.list_goals() == []


def test_draft_with_null_content_reads_as_a_draft(store, tmp_path):
    _write_rows(tmp_path, [{"id": "d1", "state": "draft", "title": "T", "start_value": None}])
    assert isinstance(store.get("d1"), DraftGoal)


def test_invalid_draft_document_is_a_validation_error(store, tmp_path):
    _write_rows(tmp_path, [{"id": "d1", "state": "draft", "start_date": "garbage"}])
    with pytest.raises(ValidationFailedError, match="d1"):
        store.list_goals()


def test_formatted_goal_with_a_bad_value_is_a_validation_error(store, tmp_path):
    store.save_goal(make_goal(id="g1"))
    rows = json.loads(goals_path(tmp_path).read_text(encoding="utf-8"))
    rows[0]["start_date"] = "garbage"
    _write_rows(tmp_path, rows)
    with pytest.raises(ValidationFailedError, match="g1"):
        store.list_goals()


def test_an_existing_folder_is_tightened_to_owner_only(tmp_path):
    folder = goals_path(tmp_path).parent
    folder.mkdir(parents=True)
    folder.chmod(0o755)
    LocalGoalStore(tmp_path).save_goal(make_goal())
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700


def test_failed_write_does_not_disturb_the_backups(store, tmp_path, monkeypatch):
    saved = store.save_goal(make_goal(1))
    store.save_goal(replace(saved, title="v2"))
    folder = goals_path(tmp_path).parent
    before = (folder / "goals.json.bak.1").read_text(encoding="utf-8")

    def boom(self, target):
        raise OSError("disk full")

    monkeypatch.setattr(type(folder), "replace", boom)
    for _ in range(4):
        with pytest.raises(OSError, match="disk full"):
            store.save_goal(make_goal(2))
    monkeypatch.undo()
    assert (folder / "goals.json.bak.1").read_text(encoding="utf-8") == before
    assert sorted(p.name for p in folder.glob("*.bak.*")) == ["goals.json.bak.1"]
    assert not list(folder.glob("*.tmp"))
