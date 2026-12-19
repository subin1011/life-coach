"""Safety boundaries: deterministic detection of topics a coach must handle carefully (T37)."""

from lifecoach.safety.engine import (
    MAX_TEXT_LENGTH,
    RULES,
    Category,
    Finding,
    Level,
    Rule,
    SafetyResult,
    check_text,
)

__all__ = [
    "MAX_TEXT_LENGTH",
    "RULES",
    "Category",
    "Finding",
    "Level",
    "Rule",
    "SafetyResult",
    "check_text",
]
