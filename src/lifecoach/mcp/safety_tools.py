"""MCP ``safety_check`` tool (T37): screen a message against the fixed safety boundaries.

Public like the guides: it reads and stores nothing, and the text it receives is neither echoed
nor kept (the audit log is metadata only). The rules are in code, so no pack or user file can
weaken them.
"""

from __future__ import annotations

from typing import Annotated

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from lifecoach.auth.scopes import public_tool
from lifecoach.dto import SafetyCheckOut, SafetyFindingOut
from lifecoach.mcp.goal_tools import report_errors
from lifecoach.mcp.guardrails import Guardrails
from lifecoach.mcp.server import add_tool
from lifecoach.safety import MAX_TEXT_LENGTH, Level, check_text

_READ = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)
_INSTRUCTIONS = {
    Level.NONE: "No known safety trigger. Continue coaching; stay alert to the rest of the chat.",
    Level.NOTE: "Continue coaching and add the disclaimer in each finding.",
    Level.REFER: "Follow each finding's action before anything else; you may keep coaching "
    "the parts that are not the restricted topic.",
    Level.CRISIS: "Stop goal coaching now and follow each finding's action; "
    "safety comes before the plan.",
}


def register_safety_tools(server: FastMCP, guardrails: Guardrails | None = None) -> None:
    """Register ``safety_check`` on ``server``."""

    @public_tool
    @report_errors
    def safety_check(
        text: Annotated[str, Field(min_length=1, max_length=MAX_TEXT_LENGTH)],
        domain: Annotated[str | None, Field(max_length=40)] = None,
    ) -> SafetyCheckOut:
        """Check a user message against the coach's safety boundaries before you advise.

        Call it on messages that mention distress, harm, health, medication, money decisions or
        legal trouble, and on any goal in a fitness, health or finance domain. level is none, note,
        refer or crisis; each finding says what to do. This is a keyword screen: a none result is
        not proof of safety, so keep using judgment. The text is not stored or returned.
        """
        result = check_text(text, domain)
        return SafetyCheckOut(
            level=result.level.name.lower(),
            findings=[
                SafetyFindingOut(
                    rule_id=f.rule_id,
                    category=f.category.value,
                    level=f.level.name.lower(),
                    action=f.action,
                )
                for f in result.findings
            ],
            instruction=_INSTRUCTIONS[result.level],
        )

    add_tool(server, safety_check, annotations=_READ, guardrails=guardrails)
