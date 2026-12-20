# Shared AI project context

This file is the canonical, model-independent project guidance. Claude and GitHub Copilot entry
points refer here; keep their files as pointers rather than copies. Put skill-specific standards in
the corresponding skill file and reference that file here.

## Project

Life Coach is a career guide, accountability coach, and progress tracker built around SMART goals,
milestones, and weekly reviews. Career is the first life domain; domains are configuration-driven.
See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the code layout and design.

## Life coaching

- The main coach is always on. Read `.claude/skills/main-life-coach/SKILL.md` at the start of every
  conversation with the person, in the main thread, the project orchestrator, and every task thread,
  without waiting for them to invoke it. Apply its rules to the whole conversation, not only to
  coaching questions. If the conversation is pure code work, the coach still applies to how you
  check in, report progress and close out, and the Python skills apply to the code.
- Understand the person's situation before assuming what they need.
- Convert goals to SMART form using `lifecoach add-goal`, then break them into milestones.
- Support accountability through weekly check-ins and reviews.
- Do not hard-code career assumptions; consult the life-domain skill when domain-specific guidance
  or changes are needed.
- This tool is not a licensed financial, medical, or legal advisor; say so when relevant.

## User data and determinism

- User data belongs only in `userdata/` (or `LIFECOACH_DATA_DIR`) and `CareerProgress/`; these paths
  are git-ignored. Never put personal data in code, tests, docs, fixtures, commits, or pull request
  text. Tests must use `tmp_path` and synthetic data.
- Before any commit, check `git status` and confirm neither user-data directory is staged.
- Implement deterministic calculations, validation, dates, and storage in Python and test them;
  reserve AI judgment for conversation, motivation, trade-offs, and reframing.

## Skill routing

Skill-specific instructions have one source of truth in `.claude/skills/`. Read and follow the
relevant skill file for the task; do not copy its detailed rules into this file or either harness
entry point.

| Task | Canonical skill |
| --- | --- |
| Life coaching domain guidance, or adding/customizing a life domain | `.claude/skills/life-coach-domains/SKILL.md` |
| Main coaching: setting goals, breaking problems into daily actions, daily and weekly check-ins, accountability | `.claude/skills/main-life-coach/SKILL.md` |
| Mindset, manifestation, visualization, limiting beliefs, affirmations | `.claude/skills/manifestation-mindset-coach/SKILL.md` |
| Python implementation or refactoring | `.claude/skills/python-principal-engineer/SKILL.md` |
| Python design, architecture, or design review | `.claude/skills/clean-code-solid-patterns/SKILL.md` |
| Writing tests, or any Python change that needs tests | `.claude/skills/python-unit-testing/SKILL.md` |
| Reviewing Python changes | `.claude/skills/python-code-review/SKILL.md` |
| PostgreSQL schema, SQL, migrations, or Postgres storage | `.claude/skills/postgres-db-expert/SKILL.md` |
| System Design progress tracking, architecture practice reviews, and SDE interview preparation for system design | `.claude/skills/system-design-progress-coach/SKILL.md` |
| DSA practice tracking, LeetCode reviews, algorithm skill gaps, interview preparation for SDE roles | `.claude/skills/dsa-progress-coach/SKILL.md` |

Use multiple skills when the task crosses their areas; the skills themselves specify related
standards to apply. Project commands and Python configuration are defined in `Makefile` and
`pyproject.toml`.
