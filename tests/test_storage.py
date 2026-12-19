import json
from dataclasses import replace
from datetime import date, datetime, timezone

import pytest

from lifecoach.config import data_dir
from lifecoach.errors import ConflictError, NotFoundError
from lifecoach.models import CheckIn, GoalSource
from lifecoach.storage import JsonFileRepository
from lifecoach.storage.base import Attempt
from storage_contract import FIXED, RepositoryContract


class TestJsonFileRepositoryContract(RepositoryContract):
    store_source = GoalSource.LOCAL

    @pytest.fixture
    def make_repo(self, tmp_path):
        def build(user_key, clock=None):
            return JsonFileRepository(tmp_path, user_key, **({"clock": clock} if clock else {}))

        return build


def test_data_dir_env_and_default(monkeypatch):
    assert str(data_dir({"LIFECOACH_DATA_DIR": "/tmp/x"})) == "/tmp/x"
    assert str(data_dir({})) == "userdata"
    monkeypatch.setenv("LIFECOACH_DATA_DIR", "/tmp/y")
    assert str(data_dir()) == "/tmp/y"


def test_legacy_goals_file_without_new_fields_loads(tmp_path, goal):
    legacy = goal.to_dict()
    for key in ("source", "state", "schema_version", "origin_id", "updated_at"):
        del legacy[key]
    folder = tmp_path / "users" / "local"
    folder.mkdir(parents=True)
    (folder / "goals.json").write_text(json.dumps([legacy]), encoding="utf-8")
    assert JsonFileRepository(tmp_path).list_goals() == [goal]


def test_legacy_goal_is_upgraded_when_saved_again(tmp_path, goal):
    repo = JsonFileRepository(tmp_path)
    repo.save_goal(goal)
    path = tmp_path / "users" / "local" / "goals.json"
    legacy = json.loads(path.read_text(encoding="utf-8"))
    for row in legacy:
        for key in ("source", "state", "schema_version", "origin_id", "updated_at"):
            del row[key]
    path.write_text(json.dumps(legacy), encoding="utf-8")
    repo.save_goal(replace(goal, title="Renamed"))
    assert json.loads(path.read_text(encoding="utf-8"))[0]["schema_version"] == 1
    assert repo.list_goals()[0].title == "Renamed"


# --- T18: idempotency in the file store ----------------------------------------------------------


def _keys(tmp_path):
    return json.loads((tmp_path / "users" / "local" / "idempotency.json").read_text("utf-8"))


def test_idempotency_records_hold_fingerprint_response_and_time_in_the_user_folder(tmp_path):
    repo = JsonFileRepository(tmp_path, clock=lambda: FIXED)
    repo.run_idempotent("create_goal", "k1", "fp", lambda unit, attempt: {"a": 1}, ref="r1")
    (record,) = _keys(tmp_path)
    assert record == {
        "tool": "create_goal",
        "key": "k1",
        "fingerprint": "fp",
        "ref": "r1",
        "response": {"a": 1},
        "created_at": FIXED.isoformat(),
    }


def test_the_key_is_reserved_before_the_operation_runs(tmp_path):
    repo = JsonFileRepository(tmp_path)
    seen = []

    def operation(unit, attempt):
        seen.append(_keys(tmp_path))
        return {"done": True}

    repo.run_idempotent("create_goal", "k1", "fp", operation, ref="r1")
    assert [(r["ref"], r.get("response")) for r in seen[0]] == [("r1", None)]


def test_a_crash_after_reserving_is_resumed_with_the_same_ref(tmp_path):
    repo = JsonFileRepository(tmp_path)

    def crashing(unit, attempt):
        raise OSError("disk went away")

    with pytest.raises(OSError, match="disk"):
        repo.run_idempotent("create_goal", "k1", "fp", crashing, ref="r1")
    attempts = []

    def retry(unit, attempt):
        attempts.append(attempt)
        return {"ok": True}

    assert repo.run_idempotent("create_goal", "k1", "fp", retry, ref="ignored") == {"ok": True}
    assert attempts == [Attempt(ref="r1", resumed=True)]
    assert repo.run_idempotent("create_goal", "k1", "fp", crashing) == {"ok": True}  # now stored


def test_a_reserved_key_still_rejects_other_arguments(tmp_path):
    repo = JsonFileRepository(tmp_path)
    with pytest.raises(OSError, match="disk"):
        repo.run_idempotent("t", "k1", "fp", _raise(OSError("disk")), ref="r1")
    with pytest.raises(ConflictError, match="different arguments"):
        repo.run_idempotent("t", "k1", "other", lambda unit, attempt: {})


def test_a_failed_operation_releases_the_reservation_and_keeps_other_keys(tmp_path):
    repo = JsonFileRepository(tmp_path)
    repo.run_idempotent("t", "other", "fp", lambda unit, attempt: {"x": 1})
    with pytest.raises(NotFoundError):
        repo.run_idempotent("t", "k1", "fp", _raise(NotFoundError("nope")))
    assert [r["key"] for r in _keys(tmp_path)] == ["other"]


def _raise(error):
    def operation(unit, attempt):
        raise error

    return operation


def test_check_ins_without_a_key_keep_their_legacy_shape(tmp_path, goal):
    repo = JsonFileRepository(tmp_path)
    repo.save_goal(goal)
    repo.add_check_in(CheckIn(goal.id, date(2026, 1, 2), 1.0))
    repo.add_check_in(CheckIn(goal.id, date(2026, 1, 3), 2.0, "", "k1"))
    rows = json.loads((tmp_path / "users" / "local" / "checkins.json").read_text("utf-8"))
    assert ["idempotency_key" in row for row in rows] == [False, True]
    assert [c.idempotency_key for c in repo.list_check_ins()] == [None, "k1"]


def test_created_at_is_stamped_at_reservation_and_kept_on_completion(tmp_path):
    times = iter(datetime(2026, 1, 1, 0, 0, n, tzinfo=timezone.utc) for n in range(10))
    repo = JsonFileRepository(tmp_path, clock=lambda: next(times))
    seen = []
    repo.run_idempotent(
        "create_goal", "k1", "fp", lambda unit, attempt: seen.extend(_keys(tmp_path)) or {"a": 1}
    )
    (reserved,) = seen
    (done,) = _keys(tmp_path)
    assert done["created_at"] == reserved["created_at"]
