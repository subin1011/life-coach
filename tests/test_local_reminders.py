"""LocalReminderStore: reminders for local-only goals, kept on this machine (T34)."""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

import pytest

from lifecoach.errors import (
    ConflictError,
    GoalNotFormattedError,
    NotFoundError,
    ValidationFailedError,
)
from lifecoach.localfile import DraftGoal
from lifecoach.reminders import (
    Cadence,
    Frequency,
    Reminder,
    ReminderChannel,
    mark_sent,
    new_reminder,
)
from lifecoach.storage import LocalGoalStore, LocalReminderStore, local_reminder_factory
from lifecoach.storage.local_reminders import system_timezone
from storage_contract import make_goal

NOW = datetime(2026, 3, 1, 8, 0, tzinfo=timezone.utc)
CADENCE = Cadence(Frequency.WEEKLY, time(9, 0), "Asia/Kolkata", date(2026, 1, 5), weekdays=(0, 2))
SECRET_TITLE = "Zebra-unique-private-title"


@dataclass(frozen=True)
class Owner:
    user_id: str


@pytest.fixture
def goals(tmp_path: Path) -> LocalGoalStore:
    return LocalGoalStore(tmp_path, clock=lambda: NOW)


@pytest.fixture
def store(goals: LocalGoalStore) -> LocalReminderStore:
    return LocalReminderStore(goals, clock=lambda: NOW)


def path(tmp_path: Path) -> Path:
    return tmp_path / "users" / "local" / "reminders.json"


def make(goal_id: str | None = None, channel: ReminderChannel = ReminderChannel.PULL) -> Reminder:
    return new_reminder(CADENCE, channel, NOW, goal_id=goal_id)


def test_create_get_and_list(store, goals):
    goal = goals.save_goal(make_goal(1, title=SECRET_TITLE))
    saved = store.save_reminder(make(goal.id))
    assert saved.created_at == NOW
    assert saved.updated_at == NOW
    assert store.get_reminder(saved.id) == saved
    assert store.list_reminders() == [saved]
    assert store.list_reminders(goal.id) == [saved]
    assert store.list_reminders("other") == []
    assert store.get_reminder(str(uuid.uuid4())) is None


def test_persists_across_instances_without_goal_content(store, goals, tmp_path):
    goal = goals.save_goal(make_goal(1, title=SECRET_TITLE, why="private why"))
    saved = store.save_reminder(make(goal.id))
    again = LocalReminderStore(LocalGoalStore(tmp_path))
    assert again.get_reminder(saved.id) == saved
    raw = path(tmp_path).read_text(encoding="utf-8")
    assert SECRET_TITLE not in raw
    assert "private why" not in raw
    assert goal.id in raw


def test_reminder_without_goal_is_allowed(store):
    assert store.save_reminder(make()).goal_id is None


def test_ids_must_be_uuids(store):
    with pytest.raises(ValidationFailedError):
        store.save_reminder(replace(make(), id="nope"))
    with pytest.raises(ValidationFailedError):
        store.get_reminder("nope")
    with pytest.raises(ValidationFailedError):
        store.delete_reminder("nope")


@pytest.mark.parametrize("channel", [ReminderChannel.EMAIL, ReminderChannel.WEBHOOK])
def test_push_channels_are_refused(store, tmp_path, channel):
    with pytest.raises(ValidationFailedError, match="pull"):
        store.save_reminder(make(channel=channel))
    assert not path(tmp_path).exists()


def test_ics_channel_is_accepted(store):
    assert store.save_reminder(make(channel=ReminderChannel.ICS)).channel is ReminderChannel.ICS


def test_goal_link_rules(store, goals):
    with pytest.raises(NotFoundError):
        store.save_reminder(make("missing"))
    draft = goals.save_draft(DraftGoal(id=make_goal(2).id, title="draft"))
    with pytest.raises(GoalNotFormattedError):
        store.save_reminder(make(draft.id))
    assert store.list_reminders() == []


def test_update_keeps_working_after_the_goal_is_archived_or_gone(store, goals, tmp_path):
    goal = goals.save_goal(make_goal(1))
    saved = store.save_reminder(make(goal.id))
    goals_file = path(tmp_path).with_name("goals.json")
    goals_file.write_text("[]", encoding="utf-8")  # the goal vanished
    updated = store.save_reminder(mark_sent(saved, NOW + timedelta(days=1)))
    assert updated.goal_id == goal.id
    assert updated.last_sent_at is not None


def test_changing_goal_rechecks_it(store, goals):
    goal = goals.save_goal(make_goal(1))
    saved = store.save_reminder(make(goal.id))
    with pytest.raises(NotFoundError):
        store.save_reminder(replace(saved, goal_id="missing"))


def test_version_token_contract(store):
    saved = store.save_reminder(make())
    with pytest.raises(ConflictError):  # id taken, no token
        store.save_reminder(replace(saved, updated_at=None))
    newer = store.save_reminder(replace(saved, enabled=False, next_due_at=None))
    assert newer.updated_at > saved.updated_at
    assert newer.created_at == saved.created_at
    with pytest.raises(ConflictError):  # stale token
        store.save_reminder(saved)
    with pytest.raises(NotFoundError):  # token for a reminder that does not exist
        store.save_reminder(replace(make(), updated_at=NOW))


def test_delete(store):
    saved = store.save_reminder(make())
    store.delete_reminder(saved.id)
    assert store.list_reminders() == []
    with pytest.raises(NotFoundError):
        store.delete_reminder(saved.id)


def test_list_orders_newest_update_first(goals):
    clock = iter(NOW + timedelta(minutes=n) for n in range(10))
    store = LocalReminderStore(goals, clock=lambda: next(clock))
    first = store.save_reminder(make())
    second = store.save_reminder(make())
    assert store.list_reminders() == [second, first]


def test_list_due(store):
    due = store.save_reminder(replace(make(), next_due_at=NOW - timedelta(hours=1)))
    later = store.save_reminder(replace(make(), next_due_at=NOW - timedelta(minutes=5)))
    store.save_reminder(replace(make(), next_due_at=NOW + timedelta(hours=1)))
    store.save_reminder(replace(make(), enabled=False, next_due_at=None))
    assert store.list_due(NOW) == [due, later]
    assert store.list_due(NOW, limit=1) == [due]


def test_list_due_validates_arguments(store):
    with pytest.raises(ValidationFailedError):
        store.list_due(datetime(2026, 3, 1))
    for bad in (0, 101):
        with pytest.raises(ValidationFailedError):
            store.list_due(NOW, limit=bad)


def test_unreadable_and_non_local_rows_are_skipped_and_logged_by_id(store, tmp_path, caplog):
    good = store.save_reminder(make())
    rows = json.loads(path(tmp_path).read_text(encoding="utf-8"))
    bad_cadence = {**rows[0], "id": str(uuid.uuid4()), "cadence": {"v": 9}}
    pushy = {**rows[0], "id": str(uuid.uuid4()), "channel": "email"}
    broken = {"id": str(uuid.uuid4())}
    path(tmp_path).write_text(json.dumps([*rows, bad_cadence, pushy, broken]), encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert store.list_reminders() == [good]
        assert store.list_due(NOW + timedelta(days=30)) == [good]
    assert bad_cadence["id"] in caplog.text
    assert rows[0]["message_template"] not in caplog.text
    with pytest.raises(ValidationFailedError):
        store.get_reminder(pushy["id"])
    with pytest.raises(ConflictError):  # an unreadable row is never silently overwritten
        store.save_reminder(replace(make(), id=bad_cadence["id"]))


def test_corrupt_file_is_left_untouched(store, tmp_path):
    store.save_reminder(make())
    path(tmp_path).write_text("not json", encoding="utf-8")
    with pytest.raises(ValidationFailedError, match="left untouched"):
        store.save_reminder(make())
    assert path(tmp_path).read_text(encoding="utf-8") == "not json"


def test_writes_keep_backups(store, tmp_path):
    store.save_reminder(make())
    store.save_reminder(make())
    assert path(tmp_path).with_name("reminders.json.bak.1").exists()


def test_save_under_the_lock_does_not_deadlock(goals, tmp_path):
    goal = goals.save_goal(make_goal(1))
    # the goal check runs inside save_reminder's lock; a second lock acquisition would time out
    assert LocalReminderStore(LocalGoalStore(tmp_path, lock_timeout=0.2)).save_reminder(
        make(goal.id)
    )


def test_companion_files_are_allow_listed(goals):
    with pytest.raises(ValidationFailedError):
        goals.write_file_rows("goals.json", [])
    with pytest.raises(ValidationFailedError):
        goals.read_file_rows("../x")


def test_factory_scopes_by_owner_and_validates(tmp_path):
    build = local_reminder_factory(tmp_path)
    alice, bob = build(Owner("alice")), build(Owner("bob"))
    saved = alice.save_reminder(make())
    assert bob.list_reminders() == []
    assert alice.list_reminders() == [saved]
    with pytest.raises(ValidationFailedError):
        build(Owner("../evil"))


@pytest.mark.parametrize(
    "damage",
    [
        {"next_due_at": "2026-03-01T08:00:00"},  # naive time
        {"enabled": "yes"},
        {"id": 7},
        {"goal_id": 7},
        {"updated_at": None},
        {"created_at": None},
        {"id": "ABCDEF12-3456-7890-ABCD-EF1234567890"},
        {"id": "private note text"},
    ],
)
def test_hand_edited_rows_with_bad_values_are_skipped(store, tmp_path, damage):
    good = store.save_reminder(make())
    rows = json.loads(path(tmp_path).read_text(encoding="utf-8"))
    bad = {**rows[0], "id": str(uuid.uuid4()), **damage}
    path(tmp_path).write_text(json.dumps([*rows, bad]), encoding="utf-8")
    assert store.list_reminders() == [good]
    assert store.list_due(NOW + timedelta(days=30)) == [good]


def test_the_local_timezone_comes_from_tz_then_the_localtime_link_then_utc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    link = tmp_path / "localtime"
    link.symlink_to(tmp_path / "usr" / "share" / "zoneinfo" / "Asia" / "Kolkata")
    assert system_timezone("Europe/Paris", link) == "Europe/Paris"
    assert system_timezone("not/a-zone", link) == "Asia/Kolkata"
    assert system_timezone("", tmp_path / "missing") == "UTC"
    monkeypatch.setenv("TZ", "America/New_York")
    assert system_timezone(None, link) == "America/New_York"
    monkeypatch.delenv("TZ")
    assert LocalReminderStore(LocalGoalStore(tmp_path, "me")).user_timezone() in {
        system_timezone(),
        "UTC",
    }
