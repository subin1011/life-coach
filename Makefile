PY := .venv/bin/python

.PHONY: setup lint format typecheck test check schemas run db-upgrade db-downgrade
setup:
	python3 -m venv .venv && $(PY) -m pip install -e ".[dev]"
lint:
	$(PY) -m ruff check src tests
format:
	$(PY) -m ruff format src tests && $(PY) -m ruff check --fix src tests
typecheck:
	$(PY) -m mypy
test:
ifdef LIFECOACH_TEST_DATABASE_URL
	$(PY) -m pytest
else
	@echo "LIFECOACH_TEST_DATABASE_URL unset: integration tests skip and storage/postgres.py is left out of coverage."
	$(PY) -m pytest --cov-config=.coveragerc.nodb
endif
check: lint typecheck test

schemas:
	$(PY) -c "from lifecoach.schemas import main; raise SystemExit(main())"

run:
	$(PY) -m uvicorn lifecoach.api:create_app --factory --reload --port 8000

db-upgrade:
	$(PY) -m alembic upgrade head

db-downgrade:
	$(PY) -m alembic downgrade -1
