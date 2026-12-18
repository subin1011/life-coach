---
name: python-unit-testing
description: Unit testing standards with 100% coverage of source code. Use when writing or reviewing tests, or after any Python change.
---

# Unit testing standards

- **pytest**, files `tests/test_<module>.py`. Gate: `--cov-fail-under=100` with branch coverage on
  `src/lifecoach` (configured in `pyproject.toml`). Tests themselves are not measured.
- **Arrange-Act-Assert**, one behaviour per test, names say the behaviour:
  `test_reaching_target_completes_goal`.
- **Deterministic:** inject the clock and id generator; never rely on today's date, randomness,
  network or ordering. Use `tmp_path`/`monkeypatch`; never touch real `userdata/`.
- **Synthetic data only.** No real personal goals or check-ins in tests (user data is never versioned).
- Use `pytest.mark.parametrize` for rule tables (see `test_smart.py`); test boundaries and error paths.
- Mock only at architectural boundaries; prefer real in-memory/`tmp_path` implementations.
- Coverage is a floor, not the goal: every branch needs an assertion on observable behaviour.
- `# pragma: no cover` is not allowed unless justified in a comment and in review.
- Run `make test`; fix gaps by adding tests, never by lowering the threshold.
