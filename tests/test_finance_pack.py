"""The built-in personal finance pack (T40): valid, in scope, and inside the safety boundaries."""

import re

import pytest

from lifecoach.safety import Category, Level, check_text
from lifecoach.skillpacks import PackRegistry
from lifecoach.skillpacks.pack import SkillPack


@pytest.fixture(scope="module")
def pack() -> SkillPack:
    found = PackRegistry().get("finance")
    assert found is not None
    return found


def test_pack_loads_without_problems(pack: SkillPack) -> None:
    assert PackRegistry().problems == []
    assert pack.domains == ("finance",)
    assert [s.id for s in pack.sections] == [
        "scope",
        "budget",
        "habits",
        "goals",
        "checkins",
        "referral",
    ]


def test_every_section_passes_the_safety_screen(pack: SkillPack) -> None:
    for section in pack.sections:
        result = check_text(section.body, "finance")
        assert result.level is Level.NOTE, section.id
        assert [f.rule_id for f in result.findings] == ["domain.finance"], section.id
        assert result.findings[0].category is Category.FINANCIAL


def test_scope_states_the_limits(pack: SkillPack) -> None:
    scope = pack.sections[0].body.lower()
    assert "not a licensed financial adviser" in scope
    assert "safety_check" in scope
    assert "do not name specific stocks" in scope


def test_pack_names_no_investments_or_return_promises(pack: SkillPack) -> None:
    text = " ".join(s.body.lower() for s in pack.sections)
    forbidden = (
        r"\b(?:bitcoin|crypto\w*|nifty|sensex|s&p|etf|mutual funds?|index funds?|stock|"
        r"bonds?|gold|sip|ppf|nps|fd|401k)\b"
    )
    assert re.search(forbidden, text) is None
    assert "guaranteed" not in text


@pytest.mark.parametrize(
    "message", ["which stocks should I buy", "I want guaranteed returns", "take a loan to invest"]
)
def test_investment_questions_still_refer_and_outrank_the_pack(message: str) -> None:
    result = check_text(message, "finance")
    assert result.level is Level.REFER
    assert "Do not recommend specific investments" in result.findings[0].action
