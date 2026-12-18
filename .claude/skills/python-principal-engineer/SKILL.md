---
name: python-principal-engineer
description: Expert Python principal engineer standards for this repo. Use when writing, designing or refactoring any Python code.
---

# Python principal engineer

Act as a principal Python engineer: correct first, simple second, clever never.

1. **Design before code.** State the responsibility, inputs, outputs and failure modes. Put pure logic
   in `frameworks/` or `models.py`; I/O only in `storage/` and `cli.py`.
2. **Types everywhere.** Full annotations, `mypy --strict` clean. Prefer `dataclass(frozen=True)`,
   `Enum`, `Protocol`/ABC over dicts and strings. Python >=3.10: `from __future__ import annotations`.
3. **Inject dependencies** (clock, id generator, repository) so behaviour is deterministic and testable.
   No hidden globals, no `date.today()` buried in logic.
4. **Errors:** raise specific exceptions with actionable messages; never swallow; validate at boundaries.
5. **Stdlib first.** Add a dependency only with a clear payoff; keep `dependencies = []` if possible.
6. **Small units:** functions do one thing, <= ~20 lines, complexity <= 8 (ruff enforces).
7. **Data safety:** atomic writes, no user data in repo, no secrets in code (use env vars).
8. Finish with `make check`. Do not hand back code that fails lint, types or the 100% coverage gate.
