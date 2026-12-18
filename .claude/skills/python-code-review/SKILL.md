---
name: python-code-review
description: Python code review instructions for this repo. Use for any request to review Python changes; applies the engineering, clean-code and testing skills.
---

# Python code review

Apply, in order, and cite file:line for each finding:

1. **Run the gates:** `make check` (ruff, mypy --strict, pytest at 100% coverage). Any failure is blocking.
2. **Privacy (blocking):** no user data, secrets or real personal content anywhere in the diff; user
   data paths stay git-ignored (`git status` clean of `userdata/`, `CareerProgress/`).
3. **Engineering** (`python-principal-engineer`): types, DI, error handling, determinism, stdlib-first.
4. **Design** (`clean-code-solid-patterns`): SRP/OCP/LSP/ISP/DIP, naming, duplication, pattern fit.
5. **Tests** (`python-unit-testing`): behaviour-focused, deterministic, edge and error paths, no gaming of coverage.
6. **Determinism opportunity:** flag logic that Claude/humans do ad hoc but could be tested code.

Output: blocking issues, then suggestions, then nits. Say explicitly if there are none.
