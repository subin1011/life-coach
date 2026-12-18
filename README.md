# Life Coach

Career guide + accountability coach + progress tracker, built from simple, proven frameworks
(SMART goals, milestone breakdown, weekly reviews, streaks). Career is the first life domain;
fitness, finance, relationships etc. plug in as configuration.

## Quick start
```bash
make setup                      # venv + dev tools
.venv/bin/lifecoach domains
.venv/bin/lifecoach add-goal --title "Land a senior role" --unit interviews \
    --target 10 --deadline 2026-06-30 --why "Growth and income"
.venv/bin/lifecoach checkin <goal_id> 2
.venv/bin/lifecoach goals
.venv/bin/lifecoach review
make check                      # ruff + mypy + pytest (100% coverage gate)
```

## Your data stays out of git
All user data lives under `LIFECOACH_DATA_DIR` (default `./userdata/`), which is git-ignored.
Custom life domains: drop a JSON file in `userdata/domains/` (see
`src/lifecoach/domains/builtin/career.json` for the shape).

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and the shared AI guidance in
[AGENTS.md](AGENTS.md). [CLAUDE.md](CLAUDE.md) and `.github/copilot-instructions.md` are
model-specific entry points to that shared guidance.
