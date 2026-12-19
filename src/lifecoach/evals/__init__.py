"""Golden test sets and the deterministic scripted-model harness (T43).

Scenarios are model-agnostic data; :class:`ScriptedModel` replays them offline, and the live
cross-model runner (T44) reuses the same format with a real model.
"""

from lifecoach.evals.checks import evaluate
from lifecoach.evals.model import (
    Action,
    Done,
    Event,
    Model,
    ReplyAction,
    ReplyEvent,
    ScriptedModel,
    ScriptError,
    ToolAction,
    ToolEvent,
)
from lifecoach.evals.models import (
    SCHEMA_VERSION,
    Expect,
    GoldenSet,
    SafetyCase,
    Scenario,
)
from lifecoach.evals.runner import (
    MAX_ACTIONS,
    ScenarioResult,
    build_eval_server,
    check_safety_case,
    load_golden_sets,
    run_golden_scenario,
    run_scenario,
    run_scripted,
)

__all__ = [
    "MAX_ACTIONS",
    "SCHEMA_VERSION",
    "Action",
    "Done",
    "Event",
    "Expect",
    "GoldenSet",
    "Model",
    "ReplyAction",
    "ReplyEvent",
    "SafetyCase",
    "Scenario",
    "ScenarioResult",
    "ScriptError",
    "ScriptedModel",
    "ToolAction",
    "ToolEvent",
    "build_eval_server",
    "check_safety_case",
    "evaluate",
    "load_golden_sets",
    "run_golden_scenario",
    "run_scenario",
    "run_scripted",
]
