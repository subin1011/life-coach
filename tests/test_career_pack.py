"""The built-in career pack (T38): content checks for accuracy, tone and privacy."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest

from lifecoach.domains import DomainRegistry
from lifecoach.mcp import build_server
from lifecoach.mcp.goal_tools import service_factory_for
from lifecoach.skillpacks.pack import SkillPack
from lifecoach.skillpacks.registry import BUILTIN_DIR, PackRegistry
from lifecoach.storage import StoreKind, StoreRegistry

REQUIRED_SECTIONS = {
    "intro",
    "goals",
    "obstacles",
    "skills",
    "job-search",
    "interviews",
    "pay-and-offers",
    "network",
    "weekly-review",
}


@pytest.fixture(scope="module")
def career() -> SkillPack:
    registry = PackRegistry()
    assert registry.problems == []
    return next(p for p in registry.all() if p.key == "career")


def body(pack: SkillPack, section_id: str) -> str:
    return next(s.body for s in pack.sections if s.id == section_id)


def test_career_pack_is_valid_and_covers_career_domain(career: SkillPack) -> None:
    assert career.domains == ("career",)
    assert all(DomainRegistry().get(key) for key in career.domains)
    assert {s.id for s in career.sections} == REQUIRED_SECTIONS


def test_frameworks_are_named_with_their_parts(career: SkillPack) -> None:
    goals = body(career, "goals")
    for word in ("Specific", "Measurable", "Achievable", "Relevant", "Time-bound", "OKR"):
        assert word in goals
    woop = body(career, "obstacles")
    for word in ("Wish", "Outcome", "Obstacle", "Plan"):
        assert f"**{word}**" in woop
    star = body(career, "interviews")
    for word in ("Situation", "Task", "Action", "Result"):
        assert f"**{word}**" in star


def test_pack_points_at_real_tools_and_safety(career: SkillPack) -> None:
    assert "check_smart" in body(career, "goals")
    assert "safety_check" in body(career, "intro")


def test_pay_section_defers_to_professionals(career: SkillPack) -> None:
    pay = body(career, "pay-and-offers")
    assert "not a financial or legal advisor" in pay
    assert "qualified professional" in pay


def test_pack_text_has_no_contact_details_or_urls(career: SkillPack) -> None:
    text = "\n".join(s.body for s in career.sections)
    assert not re.search(r"https?://|@\w+\.\w+|\b\d{10}\b", text)


def test_every_section_file_is_listed() -> None:
    files = {p.name for p in (BUILTIN_DIR / "career").glob("*.md")}
    manifest = json.loads((BUILTIN_DIR / "career" / "pack.json").read_text(encoding="utf-8"))
    assert files == {section["file"] for section in manifest["sections"]}


def test_pack_names_real_tools_and_never_promises_results(
    career: SkillPack, tmp_path: Path
) -> None:
    factory = service_factory_for(
        StoreRegistry.for_local(tmp_path), StoreKind.LOCAL, DomainRegistry()
    )
    names = {t.name for t in asyncio.run(build_server(service_factory=factory).list_tools())}
    assert {"check_smart", "safety_check", "get_progress", "weekly_review"} <= names
    text = "\n".join(s.body for s in career.sections)
    for tool in ("check_smart", "safety_check", "get_progress", "weekly_review"):
        assert f"`{tool}`" in text
    assert "Never promise a result" in text
