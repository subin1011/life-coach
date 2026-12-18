---
name: clean-code-solid-patterns
description: Clean code, SOLID principles and design-pattern guidance for this repo. Use when structuring classes/modules or reviewing design.
---

# Clean code + SOLID + design patterns

**Clean code:** intention-revealing names; no magic numbers (named constants); no commented-out code;
no duplication (rule of three); guard clauses over deep nesting; comments explain *why*.

**SOLID in this repo**
- **S**: `smart.py` validates, `progress.py` computes, `json_files.py` persists. One reason to change.
- **O**: new life domain = new JSON file; new storage = new `Repository` subclass. No edits to the core.
- **L**: any `Repository` must honour the contract in `storage/base.py` (same ordering and semantics).
- **I**: keep ports small (`Repository` has four methods); don't force clients to depend on unused ones.
- **D**: `CoachService` depends on abstractions (`Repository`, injected clock/ids), never on concrete I/O.

**Patterns in use / preferred:** Repository (storage), Registry (domains), Command table
(`cli.COMMANDS`), Dependency Injection (service). Consider Strategy for per-domain progress rules,
Factory for building services from config. Use a pattern only to remove real pain; otherwise keep it simple.

Reject: god classes, boolean-flag parameters, deep inheritance, premature abstraction.
