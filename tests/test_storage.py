import json
from dataclasses import replace
from datetime import date

from lifecoach.config import data_dir
from lifecoach.models import CheckIn
from lifecoach.storage import JsonFileRepository


def test_goal_save_and_update(tmp_path, goal):
    repo = JsonFileRepository(tmp_path)
    assert repo.list_goals() == []
    repo.save_goal(goal)
    repo.save_goal(replace(goal, title="Renamed"))
    assert [g.title for g in repo.list_goals()] == ["Renamed"]


def test_check_ins_sorted_and_filtered(tmp_path):
    repo = JsonFileRepository(tmp_path)
    repo.add_check_in(CheckIn("a", date(2026, 1, 5), 2))
    repo.add_check_in(CheckIn("b", date(2026, 1, 1), 1))
    repo.add_check_in(CheckIn("a", date(2026, 1, 2), 1))
    assert [c.on.day for c in repo.list_check_ins()] == [1, 2, 5]
    assert [c.value for c in repo.list_check_ins("a")] == [1, 2]


def test_users_are_isolated(tmp_path, goal):
    JsonFileRepository(tmp_path, "alice").save_goal(goal)
    assert JsonFileRepository(tmp_path, "bob").list_goals() == []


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
