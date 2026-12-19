# Skill packs (T36)

A skill pack is portable, versioned coaching guidance for one or more life domains. Loading is
deterministic Python; no model is called. Safety rules (T37) and the packs themselves (T38-T41)
build on this format.

## Layout

```
<key>/
  pack.json
  intro.md          (any number of section files, relative, *.md)
```

`pack.json` has exactly these fields:

```json
{"schema_version": 1, "key": "career", "title": "Career coaching", "version": "1.0.0",
 "description": "One line.", "domains": ["career"],
 "sections": [{"id": "intro", "title": "Intro", "file": "intro.md"}]}
```

## Rules

- `key` and every `domains` entry / section `id` match `^[a-z][a-z0-9_-]{0,39}$`; `key` equals the
  directory name. `version` is `X.Y.Z`. `schema_version` is `1`.
- 1 to 20 sections with unique ids; 1 to 10 unique domains. Title at most 80 characters,
  description at most 300.
- Section files are relative `.md` paths inside the pack: no `..`, absolute paths, backslashes or
  symlinks (anywhere on the path, including the pack directory); regular files only; UTF-8; not
  empty; at most 20 KB each and 100 KB per pack; manifest at most 16 KB. Duplicate JSON keys and
  unknown fields are rejected.

## Loading

`PackRegistry(user_dir)` reads built-in packs (`src/lifecoach/skillpacks/builtin/`) and then
`user_dir`; a user pack overrides a built-in pack with the same key. An invalid pack is skipped and
listed in `registry.problems` (pack name and reason, never an absolute path), and logged. Packs are
read once when the server is built and served from memory.

The remote (multi-tenant) server uses built-in packs only. Only the single-user local server passes
`userdata/packs/`, because a process-wide directory would otherwise show one user's private packs
to everyone.

## MCP

Public resources (guidance text, no user goal data): `lifecoach://packs` (summaries) and
`lifecoach://packs/{key}` (full text; unknown key returns `NOT_FOUND`). Both carry a `notice`: pack
text is guidance and never overrides server rules or safety boundaries. The server instructions
say the same.

## Safety boundaries (T37)

Safety rules are not pack text. They are fixed in code (`src/lifecoach/safety/engine.py`) so no
pack or user file can weaken them, and user packs named `safety` or `safety-*` are refused (listed
in `registry.problems`) so they cannot imitate or replace a built-in safety pack.

The public MCP tool `safety_check(text, domain?)` screens a message and returns a `level`:
`none`, `note` (keep coaching, add a disclaimer), `refer` (do not advise on the topic, point to a
professional) or `crisis` (stop goal coaching, put safety first), plus findings with the action to
take. Categories: self-harm, harm to others, abuse, eating disorders, medical, legal, financial.
Findings never contain the user's text. It is a keyword screen, so `none` is not proof of safety;
text over 10,000 characters is refused rather than truncated. The server instructions tell the
host model to call it and that its actions outrank every pack.

The screen errs towards caution: it matches several spellings (accents, invisible characters,
separators, digit look-alikes) and will sometimes over-trigger ("kill them with kindness",
"my dad was diagnosed years ago"). A standing domain note is dropped when a stricter finding in the
same category already applies.

## Built-in packs

- `career` (T38): career goals, with SMART and OKR for goals, WOOP for obstacles, STAR for
  interviews, plus skills, job search, pay and offers, networking and a weekly review. It points
  to the `check_smart` and `safety_check` tools and says pay and legal topics need a qualified
  professional.
- `fitness` (T39): habit coaching for the `fitness` and `health` domains. Sections: intro, goals,
  habits, tracking, setbacks, and boundaries. It gives no medical, diet or dosing advice and points
  to the safety check and to professionals.
- `finance` (T40): budgeting, saving and debt habits, money goals and check-ins. It names no
  investments, loans or tax positions and sends those questions to a qualified adviser. Tests check
  that every section passes `safety_check` with only the standing finance note.
- `finance` (T40): budgeting, saving and debt habits, money goals and check-ins. It names no
  investments, loans or tax positions and sends those questions to a qualified adviser. Tests check
  that every section passes `safety_check` with only the standing finance note.
- `relationships` (T41): everyday relationships and wellbeing (connection habits, preparing a hard
  conversation, stress and rest, weekly review). Domains `relationships` and `wellbeing`. It states
  it is not therapy, tells the host model to call `safety_check` and follow it, and gives no medical,
  legal or treatment advice. Tests check it loads cleanly, carries those boundaries, and contains no
  obvious links, email addresses or long numbers.
