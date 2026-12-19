"""The built-in fitness and health habits pack (T39)."""

from __future__ import annotations

import re

from lifecoach.skillpacks import BUILTIN_DIR, PackRegistry, load_pack


def test_fitness_pack_loads_cleanly_from_the_registry() -> None:
    registry = PackRegistry()
    pack = registry.get("fitness")
    assert pack is not None
    assert not [p for p in registry.problems if p.pack == "fitness"]
    assert pack.domains == ("fitness", "health")
    assert [s.id for s in pack.sections] == [
        "intro",
        "goals",
        "habits",
        "tracking",
        "setbacks",
        "boundaries",
    ]
    assert all(s.body.startswith("# ") for s in pack.sections)


def test_boundaries_section_sends_medical_topics_to_professionals() -> None:
    pack = load_pack(BUILTIN_DIR / "fitness")
    body = {s.id: s.body for s in pack.sections}["boundaries"].casefold()
    for phrase in ("safety check", "outrank", "doctor", "dietitian", "not medical advice"):
        assert phrase in body


def test_pack_gives_no_dosing_or_calorie_numbers() -> None:
    text = " ".join(s.body for s in load_pack(BUILTIN_DIR / "fitness").sections).casefold()
    assert not re.search(r"\d[\d,.]*\s*(mg|g|kcal|cal|calories)\b", text)
