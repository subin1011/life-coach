PY := .venv/bin/python

.PHONY: setup lint format typecheck test check
setup:
	python3 -m venv .venv && $(PY) -m pip install -e ".[dev]"
lint:
	$(PY) -m ruff check src tests
format:
	$(PY) -m ruff format src tests && $(PY) -m ruff check --fix src tests
typecheck:
	$(PY) -m mypy
test:
	$(PY) -m pytest
check: lint typecheck test
