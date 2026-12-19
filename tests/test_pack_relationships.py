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
    sections = {s.id: s.body for s in _pack().sections}
    assert "not therapy" in sections["intro"]
    assert "no legal or financial advice" in sections["intro"]
    assert "manipulation" in sections["conversations"]
    assert "Do not suggest medicines" in sections["wellbeing"]
    for key in ("intro", "conversations", "wellbeing"):
        assert "safety_check" in sections[key]


def test_pack_has_no_links_emails_or_long_numbers() -> None:
    for section in _pack().sections:
        assert not _PERSONAL.search(section.body), section.id


# Guidance text may mention words like "diagnose" (it says it does not), so only crisis is barred.
def test_pack_text_does_not_trip_the_crisis_screen() -> None:
    for section in _pack().sections:
        assert check_text(section.body, "relationships").level.name != "CRISIS"
