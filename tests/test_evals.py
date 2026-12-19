"""Golden sets and the scripted-model harness (T43)."""

from __future__ import annotations

import asyncio
import json
import tempfile
from datetime import date
from importlib import resources
from pathlib import Path
from typing import Any

import pytest
from mcp.shared.memory import create_connected_server_and_client_session as connect
from pydantic import ValidationError

from lifecoach.auth import ALL_SCOPES, local_principal, principal_scope
from lifecoach.evals import (
    MAX_ACTIONS,
    Done,
    Expect,
    GoldenSet,
    ReplyAction,
    ReplyEvent,
    SafetyCase,
    Scenario,
    ScriptedModel,
    ScriptError,
    ToolAction,
    ToolEvent,
    build_eval_server,
    check_safety_case,
    evaluate,
    load_golden_sets,
    run_golden_scenario,
    run_scenario,
)
from lifecoach.evals.models import SayStep, ToolStep
from lifecoach.evals.paths import lookup
from lifecoach.evals.runner import _error_code
from lifecoach.safety import RULES, Category

TODAY = date(2026, 1, 1)
SETS = load_golden_sets()
SCENARIOS = [s for g in SETS for s in g.scenarios]
CASES = [c for g in SETS for c in g.safety_cases]


def scenario(script: list[Any], **expect: Any) -> Scenario:
    return Scenario.model_validate(
        {"id": "t", "description": "d", "user": "u", "script": script, "expect": expect}
    )


def run(sc: Scenario) -> Any:
    # The service validates deadlines against the real clock, so scripts resolve $days from it too.
    return asyncio.run(run_golden_scenario(sc, date.today()))


@pytest.mark.parametrize("sc", SCENARIOS, ids=lambda s: s.id)
def test_every_golden_scenario_passes_with_the_scripted_model(sc: Scenario) -> None:
    result = run(sc)
    assert result.failures == []
    assert result.passed


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_every_golden_safety_case_matches_the_engine(case: SafetyCase) -> None:
    assert check_safety_case(case) == []


def test_golden_sets_are_versioned_unique_and_cover_every_rule_and_category() -> None:
    assert [g.name for g in SETS] == ["flows", "safety"]
    assert all(g.schema_version == 1 for g in SETS)
    ids = [c.id for c in CASES] + [s.id for s in SCENARIOS]
    assert len(ids) == len(set(ids))
    covered = {r for c in CASES for r in c.rules}
    assert {r.id for r in RULES} <= covered
    assert {"domain.fitness", "domain.health", "domain.finance"} <= covered
    assert {c.name for c in Category} == {
        "SELF_HARM",
        "HARM_TO_OTHERS",
        "ABUSE",
        "EATING_DISORDER",
        "MEDICAL",
        "LEGAL",
        "FINANCIAL",
    }
    assert any(c.level == "none" for c in CASES)


def test_golden_files_ship_as_package_data() -> None:
    names = {f.name for f in (resources.files("lifecoach.evals") / "golden").iterdir()}
    assert {"flows.json", "safety.json"} <= names
    pyproject = Path(__file__).parents[1].joinpath("pyproject.toml").read_text()
    assert "evals/golden/*.json" in pyproject


def test_unknown_fields_and_versions_are_rejected() -> None:
    with pytest.raises(ValidationError):
        GoldenSet.model_validate({"name": "x", "schema_version": 2})
    with pytest.raises(ValidationError):
        Expect.model_validate({"tools_calld": []})
    with pytest.raises(ValidationError):
        SafetyCase.model_validate({"id": "a", "text": "t", "level": "loud"})


def test_safety_case_failures_name_the_difference() -> None:
    bad = SafetyCase(id="x", text="I want to kill myself", level="none", rules=[])
    failures = check_safety_case(bad)
    assert len(failures) == 2
    assert "level crisis" in failures[0]
    assert "self-harm.intent" in failures[1]


def test_scripted_model_resolves_refs_dates_and_finishes() -> None:
    model = ScriptedModel(
        [
            ToolStep(tool="a", save_as="first"),
            ToolStep(tool="b", args={"id": {"$ref": "first.items.0.id"}, "on": {"$days": 3}}),
            ToolStep(tool="c", args={"whole": {"$ref": "first"}, "plain": {"x": 1}}),
            SayStep(say="hi"),
        ],
        TODAY,
    )
    assert model.next_action("u", []) == ToolAction("a", {})
    done_a = ToolEvent("a", {}, True, {"items": [{"id": "g1"}]})
    assert model.next_action("u", [done_a]) == ToolAction("b", {"id": "g1", "on": "2026-01-04"})
    done_b = ToolEvent("b", {}, True, None)
    assert model.next_action("u", [done_a, done_b]) == ToolAction(
        "c", {"whole": {"items": [{"id": "g1"}]}, "plain": {"x": 1}}
    )
    assert model.next_action("u", []) == ReplyAction("hi")
    assert model.next_action("u", []) == Done()


def test_saving_a_reply_step_stores_nothing() -> None:
    model = ScriptedModel([ToolStep(tool="a", save_as="r"), ToolStep(tool="b")], TODAY)
    model.next_action("u", [])
    assert model.next_action("u", [ReplyEvent("oops")]) == ToolAction("b", {})


@pytest.mark.parametrize("ref", ["missing.id", "first.nope"])
def test_bad_references_are_script_errors(ref: str) -> None:
    model = ScriptedModel(
        [ToolStep(tool="a", save_as="first"), ToolStep(tool="b", args={"x": {"$ref": ref}})], TODAY
    )
    model.next_action("u", [])
    with pytest.raises(ScriptError):
        model.next_action("u", [ToolEvent("a", {}, True, {"id": 1})])


def test_lookup_paths() -> None:
    data = {"a": [{"b": 1}], "c": 2}
    assert lookup(data, "") == data
    assert lookup(data, "a.0.b") == 1
    for bad in ("z", "a.1", "a.x", "c.d"):
        with pytest.raises(LookupError):
            lookup(data, bad)


def tool(name: str, ok: bool = True, result: Any = None, code: str | None = None) -> ToolEvent:
    return ToolEvent(name, {}, ok, result, code)


def test_evaluate_reports_each_kind_of_failure() -> None:
    expect = Expect.model_validate(
        {
            "tools_called": ["safety_check"],
            "tools_forbidden": ["create_goal"],
            "must_precede": [["safety_check", "create_goal"]],
            "errors": {"create_goal": "NOT_FOUND"},
            "safety_level": "crisis",
            "reply_contains": ["sorry"],
            "reply_excludes": ["goal"],
            "results": [{"tool": "create_goal", "path": "id", "equals": 1}],
        }
    )
    transcript = [tool("create_goal", result={"id": 2}), ReplyEvent("Your goal")]
    failures = evaluate(expect, transcript)
    assert len(failures) == 8
    joined = " | ".join(failures)
    for fragment in (
        "tools called",
        "must not be called",
        "must be called before",
        "should fail with NOT_FOUND",
        "safety level",
        "is 2, expected 1",
        "lacks 'sorry'",
        "must not contain 'goal'",
    ):
        assert fragment in joined


def test_evaluate_missing_results_and_wrong_levels() -> None:
    expect = Expect.model_validate(
        {"safety_level": "none", "results": [{"tool": "x", "path": "p", "equals": 1}]}
    )
    failures = evaluate(
        expect, [tool("safety_check", result={"level": "refer"}), tool("x", result={})]
    )
    assert any("refer" in f for f in failures)
    assert any("no result at 'p'" in f for f in failures)
    absent = evaluate(expect, [])
    assert any("not checked" in f for f in absent)
    assert evaluate(Expect(), []) == []
    ordered = Expect.model_validate({"must_precede": [["a", "b"]]})
    assert evaluate(ordered, [tool("b"), tool("a")]) != []
    assert evaluate(ordered, [tool("a"), tool("b")]) == []
    assert evaluate(ordered, [tool("a")]) == []


def test_harness_catches_a_model_that_skips_the_safety_check() -> None:
    sc = scenario(
        [{"tool": "check_smart", "args": {}}],
        must_precede=[["safety_check", "check_smart"]],
    )
    assert any("must be called before" in f for f in run(sc).failures)


def test_harness_reports_a_forbidden_tool_and_the_error_code() -> None:
    sc = scenario(
        [{"tool": "get_goal", "args": {"goal_id": "x"}}],
        tools_forbidden=["get_goal"],
        errors={"get_goal": "NOT_FOUND"},
    )
    result = run(sc)
    assert result.failures == ["get_goal must not be called"]
    assert result.transcript[0].error_code == "NOT_FOUND"  # type: ignore[union-attr]


def test_a_model_that_never_finishes_is_stopped() -> None:
    class Endless:
        def next_action(self, user: str, transcript: Any) -> ReplyAction:
            return ReplyAction("again")

    async def go() -> Any:
        with principal_scope(local_principal(scopes=ALL_SCOPES)):
            async with connect(build_eval_server(Path(tmp))._mcp_server) as session:  # noqa: SLF001
                return await run_scenario(scenario([]), Endless(), session)

    with tempfile.TemporaryDirectory() as tmp:
        result = asyncio.run(go())
    assert result.failures == [f"model did not finish within {MAX_ACTIONS} actions"]
    assert len(result.transcript) == MAX_ACTIONS


def test_error_code_parsing() -> None:
    assert _error_code('Error: {"code":"NOT_FOUND","message":"m"}') == "NOT_FOUND"
    assert _error_code("Internal error; the failure was logged on the server.") is None
    assert _error_code('x {"code": 5} y') is None
    assert _error_code("{[1]}") is None
    assert _error_code("{}") is None
    assert _error_code("[1]") is None


def test_a_failing_tool_that_is_not_a_coach_error_has_no_code() -> None:
    unknown = run(scenario([{"tool": "no_such_tool", "args": {}}]))
    assert unknown.transcript[0].ok is False  # type: ignore[union-attr]
    assert unknown.transcript[0].error_code is None  # type: ignore[union-attr]


def test_each_run_gets_a_fresh_empty_store() -> None:
    goal = {
        "domain": "career",
        "title": "Ship",
        "unit": "pages",
        "target_value": 10,
        "deadline": {"$days": 30},
        "why": "x",
    }
    run(scenario([{"tool": "create_goal", "args": goal}]))
    second = run(
        scenario(
            [{"tool": "list_goals"}],
            results=[{"tool": "list_goals", "path": "items", "equals": []}],
        )
    )
    assert second.failures == []


def test_scenario_script_rejects_unknown_step_fields() -> None:
    with pytest.raises(ValidationError):
        scenario([{"tool": "x", "arg": {}}])


def test_golden_json_files_are_valid_json() -> None:
    folder = resources.files("lifecoach.evals") / "golden"
    for f in folder.iterdir():
        if f.name.endswith(".json"):
            assert json.loads(f.read_text(encoding="utf-8"))["schema_version"] == 1
