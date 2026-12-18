---
name: life-coach-domains
description: How to add or customise life-coaching domains (career, fitness, finance, relationships). Use when the user wants a new goal area or customised prompts/metrics.
---

# Life domains

A domain is a JSON file: `key`, `name`, `description`, `metrics[]`, `review_prompts[]`.

- Shared/default domains: `src/lifecoach/domains/builtin/<key>.json` (versioned, generic content only).
- Personal customisations: `userdata/domains/<key>.json` (git-ignored; overrides a built-in with same key).

Steps to add a domain (e.g. fitness): write the JSON; if it needs special maths (e.g. BMI, savings rate)
add a pure function under `src/lifecoach/frameworks/` with tests; then add a coaching skill folder here.
Every domain uses the same SMART goal -> milestones -> weekly check-in loop.
