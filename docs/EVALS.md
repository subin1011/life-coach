# Golden sets and the scripted-model harness (T43)

`lifecoach.evals` checks the coaching contract without a network or API key.

- **Scenario** (`evals/golden/flows.json`): the user's message, a `script` a scripted model
  replays, and `expect` checks that hold for *any* model's transcript (tool order, forbidden
  tools, error codes, safety level, reply wording, result fields). The live cross-model runner
  (T44) reuses the same scenarios with a real model; the red-team suite (T47) extends them.
- **Safety case** (`evals/golden/safety.json`): a message, optional domain, the expected level and
  the exact rule ids. They pin the current engine behaviour, including the documented false
  positive: changing a rule in `safety/engine.py` means updating this file in the same PR.
- **Harness**: `ScriptedModel` replays a script against the real `build_server` over an in-memory
  MCP connection, as the local user with all scopes, on a throwaway store. Script arguments may use
  `{"$ref": "name.path"}` (an earlier `save_as` result) and `{"$days": n}` (today + n). A runaway
  model is stopped after `MAX_ACTIONS` actions.
- Files carry `schema_version` (currently 1) and are validated strictly (unknown fields are
  rejected). They ship as package data and use synthetic text only.

`safety_level` is judged on the *last* successful `safety_check` call. Scenarios using `$days`
follow the real clock, because the service validates deadlines against it (a run that straddles
midnight could in theory flake); the date passed to the runner is the only clock the harness owns.

A scripted model proves the tools and expectations, not that a real model behaves: that is T44.
