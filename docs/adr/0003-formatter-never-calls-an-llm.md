# ADR-0003: The formatter never calls an LLM

Status: Accepted

## Context
Goals must reach a canonical SMART shape before coaching. A server has no LLM and no direct
channel to the user, and a model that fills in blanks itself would invent values.

## Decision
- The formatter is deterministic code. It checks a goal against the canonical schema and returns
  structured gaps: stable issue codes, JSON pointers and the question each gap needs answered.
- The host model asks the user and sends answers back. Where the client supports MCP
  elicitation, the server may use it; otherwise the model relays the questions (D4).
- Only user answers or values derived deterministically from them are accepted, each recorded
  with provenance, and the number of question rounds is capped (the limit is set in T22/T24).

## Consequences
- Behaviour is testable without a model and identical across hosts.
- Question quality depends on the host model; golden cases and a cross-model evaluation guard it.
- Goal text is untrusted input and is treated as data, never as instructions.
