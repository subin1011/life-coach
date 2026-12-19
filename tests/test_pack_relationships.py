"""The built-in relationships and wellbeing pack (T41)."""

from __future__ import annotations

import re

from lifecoach.safety import check_text
from lifecoach.skillpacks import PackRegistry, SkillPack

# No person names or personal details belong in a built-in pack.
_PERSONAL = re.compile(r"@|https?://|\d{6,}")


def _pack() -> SkillPack:
    return next(p for p in PackRegistry().all() if p.key == "relationships")


def test_pack_loads_cleanly() -> None:
    assert PackRegistry().problems == []
    pack = _pack()
    assert pack.domains == ("relationships", "wellbeing")
    assert [s.id for s in pack.sections] == [
        "intro",
        "connection",
        "conversations",
        "wellbeing",
        "review",
    ]


def test_pack_states_it_is_not_therapy_and_points_to_safety_check() -> None:
    intro = _pack().sections[0].body
    assert "not therapy" in intro
    assert "safety_check" in intro
    for section in _pack().sections[1:]:
        if section.id in {"conversations", "wellbeing"}:
            assert "safety_check" in section.body


def test_pack_has_no_links_emails_or_long_numbers() -> None:
    for section in _pack().sections:
        assert not _PERSONAL.search(section.body), section.id


def test_pack_text_does_not_trip_the_crisis_screen() -> None:
    for section in _pack().sections:
        assert check_text(section.body, "relationships").level.name != "CRISIS"
