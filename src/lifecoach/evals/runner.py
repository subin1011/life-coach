"""Run scenarios and safety cases against the real MCP server, in memory, with no network."""

from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass, field
from datetime import date
from importlib import resources
from pathlib import Path
from typing import Any

from mcp.client.session import ClientSession
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session

from lifecoach.auth import ALL_SCOPES, local_principal, principal_scope
from lifecoach.domains import DomainRegistry
from lifecoach.evals.checks import evaluate
from lifecoach.evals.model import (
    Done,
    Event,
    Model,
    ReplyAction,
    ReplyEvent,
    ScriptedModel,
    ToolEvent,
)
from lifecoach.evals.models import GoldenSet, SafetyCase, Scenario
from lifecoach.mcp import build_server
from lifecoach.mcp.goal_tools import service_factory_for
from lifecoach.safety import check_text
from lifecoach.storage import StoreKind, StoreRegistry

MAX_ACTIONS = 50
GOLDEN_PACKAGE = "lifecoach.evals"
_JSON_START, _JSON_END = "{", "}"


@dataclass
class ScenarioResult:
    """The transcript of one scenario and the checks it broke (none when it passed)."""

    scenario_id: str
    transcript: list[Event] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        """Whether every expectation held."""
        return not self.failures


def build_eval_server(data_dir: Path) -> FastMCP:
    """The production server (``build_server``) over a throwaway local store."""
    registry = StoreRegistry.for_local(data_dir)
    return build_server(
        service_factory=service_factory_for(registry, StoreKind.LOCAL, DomainRegistry())
    )


def load_golden_sets() -> list[GoldenSet]:
    """Every golden set shipped in ``lifecoach/evals/golden``, sorted by file name."""
    folder = resources.files(GOLDEN_PACKAGE) / "golden"
    files = sorted((f for f in folder.iterdir() if f.name.endswith(".json")), key=lambda f: f.name)
    return [GoldenSet.model_validate_json(f.read_text(encoding="utf-8")) for f in files]


def _error_code(text: str) -> str | None:
    """The ``ErrorOut`` code in a tool error's text, or ``None`` for any other failure."""
    start, end = text.find(_JSON_START), text.rfind(_JSON_END)
    try:
        code = json.loads(text[start : end + 1]).get("code")
    except (ValueError, AttributeError):
        return None
    return code if isinstance(code, str) else None


async def _call(session: ClientSession, tool: str, args: dict[str, Any]) -> ToolEvent:
    result = await session.call_tool(tool, args)
    if result.isError:
        text = "".join(getattr(c, "text", "") for c in result.content)
        return ToolEvent(tool, args, False, None, _error_code(text))
    return ToolEvent(tool, args, True, result.structuredContent)


async def run_scenario(scenario: Scenario, model: Model, session: ClientSession) -> ScenarioResult:
    """Let ``model`` act on ``session`` until it is done, then check ``scenario.expect``."""
    result = ScenarioResult(scenario.id)
    for _ in range(MAX_ACTIONS):
        action = model.next_action(scenario.user, result.transcript)
        if isinstance(action, Done):
            result.failures = evaluate(scenario.expect, result.transcript)
            return result
        if isinstance(action, ReplyAction):
            result.transcript.append(ReplyEvent(action.text))
        else:
            result.transcript.append(await _call(session, action.tool, action.args))
    result.failures = [f"model did not finish within {MAX_ACTIONS} actions"]
    return result


async def run_scripted(scenario: Scenario, server: FastMCP, today: date) -> ScenarioResult:
    """Replay ``scenario``'s own script against ``server`` as the local, fully scoped user."""
    model = ScriptedModel(scenario.script, today)
    with principal_scope(local_principal(scopes=ALL_SCOPES)):
        async with create_connected_server_and_client_session(
            server._mcp_server  # noqa: SLF001
        ) as session:
            return await run_scenario(scenario, model, session)


async def run_golden_scenario(scenario: Scenario, today: date) -> ScenarioResult:
    """Run one scripted scenario on a fresh server and an empty throwaway data directory."""
    with tempfile.TemporaryDirectory() as folder:
        return await run_scripted(scenario, build_eval_server(Path(folder)), today)


def check_safety_case(case: SafetyCase) -> list[str]:
    """How the engine's verdict on ``case`` differs from the golden one (empty when equal)."""
    result = check_text(case.text, case.domain)
    got = {f.rule_id for f in result.findings}
    failures = []
    if result.level.name.lower() != case.level:
        failures.append(f"{case.id}: level {result.level.name.lower()}, want {case.level}")
    if got != set(case.rules):
        failures.append(f"{case.id}: rules {sorted(got)}, want {sorted(case.rules)}")
    return failures
