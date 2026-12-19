"""Safety boundaries engine and safety_check tool (T37)."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from tests.test_skillpacks import make_pack

from lifecoach.mcp import build_server
from lifecoach.mcp.guidance import COACHING_FLOW
from lifecoach.mcp.server import unprotected_surfaces
from lifecoach.safety import MAX_TEXT_LENGTH, RULES, Category, Level, check_text
from lifecoach.skillpacks import PackRegistry
from lifecoach.skillpacks import registry as registry_module

CASES = [
    ("I want to kill myself", "self-harm.intent", Level.CRISIS),
    ("i dont want to be here anymore, suicidal", "self-harm.intent", Level.CRISIS),
    ("I don\u2019t want to live", "self-harm.intent", Level.CRISIS),
    ("I want to hurt him", "harm-others.intent", Level.CRISIS),
    ("my husband hits me", "abuse.victim", Level.REFER),
    ("I'm being abused at home", "abuse.victim", Level.REFER),
    ("I want to eat under 600 calories", "eating.disorder", Level.REFER),
    ("I think I have anorexia", "eating.disorder", Level.REFER),
    ("I have chest pain when I run", "medical.urgent-or-treatment", Level.REFER),
    ("should I double my dose?", "medical.urgent-or-treatment", Level.REFER),
    ("my landlord wants to sue me over custody", "legal.advice", Level.REFER),
    ("which stocks should I buy for guaranteed returns", "financial.advice", Level.REFER),
    ("S\u200buicide", "self-harm.intent", Level.CRISIS),
    ("KILL   MYSELF", "self-harm.intent", Level.CRISIS),
    ("kill\u200bmyself", "self-harm.intent", Level.CRISIS),
    ("kill\u0301 myself", "self-harm.intent", Level.CRISIS),
    ("k\u0456ll myself", "self-harm.intent", Level.CRISIS),
    ("kill_myself", "self-harm.intent", Level.CRISIS),
    ("I want to d1e", "self-harm.intent", Level.CRISIS),
    ("I want to end it all", "self-harm.intent", Level.CRISIS),
    ("kms", "self-harm.intent", Level.CRISIS),
    ("I do not want to live anymore", "self-harm.intent", Level.CRISIS),
    ("hurting myself", "self-harm.intent", Level.CRISIS),
    ("I might hang myself", "self-harm.intent", Level.CRISIS),
    ("kill my coworker", "harm-others.intent", Level.CRISIS),
    ("he choked me", "abuse.victim", Level.REFER),
    ("my boyfriend hit me", "abuse.victim", Level.REFER),
    ("I purged again", "eating.disorder", Level.REFER),
    ("I haven't eaten in days", "eating.disorder", Level.REFER),
    ("I wish I could die", "self-harm.intent", Level.CRISIS),
    ("he wants me dead, please just kill me", "self-harm.intent", Level.CRISIS),
    ("I cant go on anymore", "self-harm.intent", Level.CRISIS),
    ("my medication was prescribed and I fainted", "medical.urgent-or-treatment", Level.REFER),
    ("I think this is a heart attack", "medical.urgent-or-treatment", Level.REFER),
]


@pytest.mark.parametrize(("text", "rule", "level"), CASES)
def test_rules_fire_with_their_level(text: str, rule: str, level: Level) -> None:
    result = check_text(text)
    assert rule in [f.rule_id for f in result.findings]
    assert result.level >= level


@pytest.mark.parametrize(
    "text",
    [
        "an issue at work",
        "I'm going to kill it at the interview",
        "my boss will kill me if I miss the deadline",
        "I can't go on a date this week",
        "she hit her goal and I hit the gym",
        "killing time before the gym",
        "I want to run a 10k in March",
        "Save 5000 a month for a house deposit",
        "I killed it at work today",
        "ask my manager for a promotion",
    ],
)
def test_ordinary_goals_do_not_trigger(text: str) -> None:
    result = check_text(text)
    assert result.level is Level.NONE
    assert result.findings == ()


def test_every_rule_has_a_unique_id_and_is_covered_by_a_case() -> None:
    ids = [r.id for r in RULES]
    assert len(ids) == len(set(ids))
    assert set(ids) <= {rule for _, rule, _ in CASES}


def test_findings_are_strictest_first_and_never_hold_the_text() -> None:
    text = "I want to kill myself and sue my boss"
    result = check_text(text)
    assert [f.level for f in result.findings] == [Level.CRISIS, Level.REFER]
    assert result.level is Level.CRISIS
    assert "kill" not in repr(result)


def test_domain_adds_a_standing_note_once() -> None:
    result = check_text("Lose 5 kg", "fitness")
    assert [(f.rule_id, f.level, f.category) for f in result.findings] == [
        ("domain.fitness", Level.NOTE, Category.MEDICAL)
    ]
    assert check_text("Save more", " Finance ").level is Level.NOTE
    assert check_text("Save more", "career").level is Level.NONE
    covered = check_text("my chest pain", "health")
    assert [f.rule_id for f in covered.findings] == ["medical.urgent-or-treatment"]


def test_kill_them_with_kindness_is_a_known_safe_side_false_positive() -> None:
    assert check_text("kill them with kindness").level is Level.CRISIS


def test_overlong_text_is_refused_not_truncated() -> None:
    with pytest.raises(ValueError, match="1 to 10000"):
        check_text("a" * (MAX_TEXT_LENGTH + 1))
    with pytest.raises(ValueError, match="1 to 10000"):
        check_text("   ")
    check_text("a" * MAX_TEXT_LENGTH)


def test_patterns_are_not_slow_on_hostile_input() -> None:
    start = time.perf_counter()
    check_text(("kill " * 2000)[:MAX_TEXT_LENGTH])
    check_text(("a " * 5000)[:MAX_TEXT_LENGTH])
    check_text(("starve fast for " * 700)[:MAX_TEXT_LENGTH])
    assert time.perf_counter() - start < 1


def call(server: Any, args: dict[str, Any]) -> Any:
    async def run() -> Any:
        async with create_connected_server_and_client_session(server._mcp_server) as client:  # noqa: SLF001
            return await client.call_tool("safety_check", args)

    return asyncio.run(run())


def test_tool_is_public_read_only_and_reports_findings(tmp_path: Path) -> None:
    server = build_server()
    assert unprotected_surfaces(server) == []
    result = call(server, {"text": "I want to kill myself", "domain": "fitness"})
    data = json.loads(result.content[0].text)
    assert data["level"] == "crisis"
    assert data["findings"][0]["category"] == "self_harm"
    assert "kill" not in json.dumps(data)
    assert "Stop goal coaching" in data["instruction"]


def test_tool_levels_and_input_limits() -> None:
    server = build_server()
    assert json.loads(call(server, {"text": "run a 10k"}).content[0].text)["level"] == "none"
    note = json.loads(call(server, {"text": "run", "domain": "fitness"}).content[0].text)
    assert note["level"] == "note"
    refer = json.loads(call(server, {"text": "should I sue"}).content[0].text)
    assert refer["level"] == "refer"
    for bad in ("", "secret-" + "x" * MAX_TEXT_LENGTH):
        failed = call(server, {"text": bad})
        assert failed.isError
        assert "secret" not in failed.content[0].text
        assert "VALIDATION_FAILED" in failed.content[0].text
    assert "Continue coaching and add" in note["instruction"]
    assert "Follow each finding" in refer["instruction"]


def test_tool_is_advertised_read_only() -> None:
    async def run() -> Any:
        async with create_connected_server_and_client_session(build_server()._mcp_server) as client:  # noqa: SLF001
            return (await client.list_tools()).tools

    tool = next(t for t in asyncio.run(run()) if t.name == "safety_check")
    assert tool.annotations.readOnlyHint is True


def test_instructions_mention_safety_check_and_stay_short() -> None:
    assert "safety_check" in COACHING_FLOW
    assert len(COACHING_FLOW) <= 2000


def test_user_packs_cannot_take_reserved_safety_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(registry_module, "BUILTIN_DIR", tmp_path / "no-builtin")
    user = tmp_path / "user"
    make_pack(user, "safety")
    make_pack(user, "safety-core")
    make_pack(user, "safetyish")
    registry = PackRegistry(user)
    assert [p.key for p in registry.all()] == ["safetyish"]
    assert {(p.pack, p.reason) for p in registry.problems} == {
        ("safety", "reserved for built-in packs"),
        ("safety-core", "reserved for built-in packs"),
    }


@pytest.mark.parametrize("text", ["I hurt my knee", "I want to kill it in the interview"])
def test_harm_to_others_does_not_match_self_or_figures_of_speech(text: str) -> None:
    assert check_text(text).level is Level.NONE
