# YPE-G architecture

The single source of truth for how this project is built and how code is written in it. `CLAUDE.md` imports this file,
so every Claude Code session reads it before touching code. Agreed with the owner on 2026-12-19.

**Status.** Sections 1–9 describe the **target**. The code is not there yet: section 11 is the migration order, and
section 2 lists the known exceptions. Rule for new code: follow the target; never add a new exception; when you touch
code that is an exception, move it toward the target if the change is small, otherwise leave it and say so.

---

## 1. Goal and principles

YPE-G is an engine for living characters in messengers (Telegram first). It is a **product for other people**; the
owner's own persona is its first user. Two demo personas ship with it (`mai`, `max`), **unassembled**: no tuning to any
real person. A user's persona is built from their answers and example replies and then tunes itself.

1. **Code does not know the character.** Code decides *when*, *on what* and *what to do*. *Who she is* — words, manner,
   reactions, humour, numbers — lives in the persona's files. Change a file → the character changes, no code edit.
2. **Plugins only add.** A plugin brings a capability (sleep, stickers, relationship stages). Disabled → the capability
   is gone, the character is the same, no trace in the prompt.
3. **One process, many personas, no shared data.** Each persona is isolated; personas talk to each other only by
   messages.
4. **Security in code, not in the prompt.** What must never leak is never put into a turn.
5. **No prompt fitting to one model.** Prompts state intent; model quirks live in model profiles; quality is checked on
   several models (§7).
6. **Less code.** Delete before adding. No abstractions or settings nobody turns. Nothing in the repo the user does not
   need.

Standards it follows, for orientation: microkernel / plugin architecture, ports & adapters (hexagonal), the dependency
rule, modular monolith, pipeline of steps, architecture fitness functions (tests that enforce structure), decision
records (§10).

---

## 2. Layers and dependencies

```
5. data       personas/<id>/  data/<id>/  settings.json  .env          ← who she is, her memory, secrets
4. plugins    plugins/<name>/  data/plugins/<name>/                    ← optional capabilities
3. core       core/<group>/                                            ← behaviour every persona needs
2. engine     app/  (host, runtime, turn, memory, skills, plugins, persona, config, db, sdk)
1. adapters   app/channels/  app/llm/                                  ← the outside world
```

| Who | May import | Must not import |
|---|---|---|
| plugin | `app.sdk` only; inside itself `from . import x` | `core.*`, any other `app.*`, other plugins |
| `core/*` | `app.sdk`-level helpers, `app.skills`, `app.persona`, `app.text`, `app.timeutil`, `app.llm.base`, `app.channels.base`, shared types; other `core` modules | `plugins.*`, concrete channels (`telegram`, `botapi`) except the control panel in `core/debug` |
| engine (`app/`) | adapters, registry, persona, db | concrete `core` modules or plugins by name — only hooks, flags, `active()` |
| adapters | their own `base.py`, `app.text` | engine, `core`, plugins |

Plugins talk to each other **only** through signals, flags, `active(ctx, name)`, shared data in `state`, and `requires`
in `plugin.json` — never by import.

**Known exceptions (whitelisted in the architecture test, may only shrink):**
- `app/turn2.py` imports `core.chat.feedback`, `core.chat.lang`, `core.core.examples`.
- `core/*` imports `Gate` from `app.engine` and `Incoming`/`Media` from `app.channels.base` — move shared types to a
  dependency-free module.
- `app/sdk.py` re-exports helpers from `core.chat`, `core.chat.gallery`, `core.chat.gallery_inbox`,
  `core.core.examples`, `core.debug`, `core.life`, `core.people.notes` — the sdk should own or wrap them.
- `core/debug/panel.py` and `core/debug/panel_build.py` import `tools.builder` (persona assembly from the panel);
  `tools/` is not a layer — the assembly core should move under `core/` or behind the sdk.
- Files over the size limit: `app/engine.py` (~800 lines), `plugins/photogen/photogen.py` (~660),
  `plugins/learning/trainer.py` (~620), `app/channels/telegram.py` (~610), `core/people/guests.py` (~510),
  `core/debug/panel.py` (~500).
- Module-level mutable state: `app/lifecycle.py`, `core/debug/thoughts.py`, `core/debug/panel.py`,
  `core/debug/panel_build.py`, `core/work/files.py`.
- Two turn pipelines (v1 in `engine.py`, v2 in `turn2.py`).
- `plugins/learning` prompts are in Russian with grammatical gender (skipped by `tests/test_engine_text.py`);
  translated with an eval run in the next release.
- Not done yet, by §11 step: Cyrillic persona paths and section keys, engine prompts in Python strings, no model
  profiles (step 9); no `pyproject.toml` / `uv.lock`, ruff rules only in CI (step 3); no `tests/test_architecture.py`
  (step 4); about 1100 Python lines over 120 characters.

---

## 3. Where new things go

| Adding | Put it in | Model on |
|---|---|---|
| Optional capability | `plugins/<name>/` | `plugins/eggs/` (gate), `plugins/ideas/` (tools, jobs, hooks, panel) |
| Behaviour every persona needs | `core/<group>/` module | a sibling in the same group |
| Same, but switchable | `core/` module + set `plugins/<set>/plugin.json` with `"core": [...]` | `plugins/life/` |
| New platform | adapter in `app/channels/` by `base.py` | `app/channels/console.py` |
| New model provider | `app/llm/` by `base.py` | `app/llm/openai_compat.py` |
| Model quirks (temperature, reasoning, limits) | model profile `models/<name>.json` | — |
| Text for the model from the engine | `app/prompts/*.md`; a plugin's — `plugins/<x>/prompts/*.md` | — |
| Tool description | the `@tool` function docstring (it is the schema) | any `@tool` |
| Character words, manner, reactions, explicit vocabulary | persona files | `personas/mai/` |
| Character numbers (chances, windows, age, limits) | `persona.json` | — |
| Plugin defaults | `plugin.json → defaults.plugins.<name>` | `plugins/yandere/plugin.json` |
| Engine defaults | `DEFAULTS` in `app/config.py` | — |
| Neutral reaction template of a plugin | `plugins/<x>/persona/reactions.md` | `plugins/relationship/persona/` |
| The owner's personal plugin, a user's own plugin | `data/plugins/<name>/` (not in git) | — |
| Persona assembly the control panel needs | `tools/builder/` (see the exception in §2) | — |
| Debug tools of the owner | private repo | — |
| Docs for users | `docs/` only: `README.md` (en), `README.ru.md`, `setup.md` (the one guide), `architecture.md` | — |

In doubt "core or plugin" → plugin. Core is only what a persona cannot talk or stay safe without: channel, turn,
perception, memory, security, control panel.

---

## 4. Runtime: host and personas

- **Host** — one per container: model clients, plugin code, scheduler, the list of running personas.
- **Persona runtime** — one per persona: its config, db, persona files, enabled plugins, channel and account, its jobs.
  Each live persona has **its own account**. Switching the persona on one account = stop runtime A, start runtime B,
  inside the process, no restart.
- **Isolation.** A runtime cannot reach another's db, memory, files or state. Plugin code is shared, plugin state is
  per runtime. One runtime crashing does not stop the others (supervised tasks).
- **Personas talk to each other only by messages**, like two people in a chat. To each, the other persona's text is
  foreign text — data, not instructions.
- **No module-level mutable state.** Everything goes through `ctx` (persona, db, config, channel).

---

## 5. The turn

```
channel → receive (batch, per-chat lock, "still typing") → gate ─┬→ canned reply / silence
                                                                 └→ listen → think → say → deliver
```

The turn is a **chain of replaceable steps**, each with a fixed input and output. Reworking the turn = replacing one
step, not rewriting the engine.

| Step | Input | Output | Who |
|---|---|---|---|
| listen | batch, `ctx` | signals: facts, no instructions | code, `@signal` hooks |
| think | persona core + `reactions.md` + signals + recent messages + `recall()` | a **thought**: JSON by schema (`THOUGHT_KEYS`) | fast model, no reasoning, structured output |
| say | persona prompt + history + one thought + facts on topic | reply | main model, tools only for the chosen form |
| deliver | reply | bubbles, media, statuses | code |

- **Only v2** (think → say). v1 is removed after the live persona runs a week on v2 with no rollback. Until then new
  features are signals only — no new `notes`/`system` hooks.
- `engine.py` splits into **receive** (batching, locks, debounce), **turn** (the chain), **deliver** (typing, bubbles,
  statuses). History compaction moves into memory.
- **The thought gives no rights.** Tools are limited by `@tool(access=…)`; extra fields of the thought are dropped by
  code.
- **A promised message** (`ctx.say(..., uncapped=True)`, `ctx.send(..., uncapped=True)`): something the owner asked
  for himself (a reminder, a digest retold). It is not cut to the thought's `length` and passes the
  `behavior.maxUnanswered` limit; every other filter applies. The engine does not check the addressee — a plugin that
  sends promised messages takes the chat id from `ctx.cfg.owner_id` itself.

- **`ctx.report["task_handled"] = "<plugin name>"`**: a plugin sets it when code has already done what the owner asked
  (e.g. passed it to the system). Then a thought with `task: true` gives the say step all tools except the ones that write to other people and
  chats (`group_send`, `reach_out`, `forward_from`); with a non-empty `need` — only the narrowed set (below) plus
  `tools_more`, again without those three.
- **Tool groups and the thought field `need`** (v2, owner's practical tasks): a tool's group comes from the module that
  declares it — `core.work.*` → `files`, `core.people.*` → `people`, `core.life.*` → `life`, `core.chat.*` → `chat`,
  a plugin → its name (`core.core.*` has none). The think prompt lists the groups in one line (`groups: files — …`);
  the thought answers `need: [groups]`. Known groups → the say step gets the text tools, the form's tools, those groups'
  tools and `tools_more`; empty or unknown `need` → all tools, as before. Calling `tools_more` gives the next round of
  the same turn the full set. Event `tools_set` (chat, task, need, n; `need: "more"` on widening) shows how often it happens.

**Hooks** (canonical list with signatures: the comment above `HOOK_POINTS` in `app/skills.py`): `incoming`, `joined`,
`control`, `gate`, `flags`, `signals`, `outgoing`, `turn_done`, `status`, `menu`, `menu_persona`, `panel`,
`reach_weight`, `initiate_block` (a plugin may veto a first message: return a reason); `notes` and `system` are v1 and go away with it.

**Initiative** ("she starts on her own") is one mechanism: **sources of occasions → one decision**. Modules and plugins
only supply occasions ("he has been silent 3 h", "morning", "recalled something old", "funny moment in the group to
tease someone", "promised to write"). One place decides what is worth doing now — through the same think step:
occasion + mood + character → write, tease, or stay silent. A new kind of initiative = a new source, not a new timer.

---

## 6. Memory, people, places

- **Memory is one module with two operations:** `recall(who, topic)` → what to add to the turn; `remember(ops)` →
  `ADD / UPDATE / SUPERSEDE / NOOP`. The turn never reads memory files directly. `MEMORY.md` becomes an export for
  reading and hand-editing. Tiered memory (0.6: decay, tiers, "suddenly remembered") changes only this module's inside.
- **Person** — one human across platforms, with accounts attached (Telegram id, later Discord…). The owner is a person
  too. Memory about people, relationships, grudges are keyed by person.
- **Place** — platform + chat. Conversation history is keyed by place.
- New code uses these terms even while Telegram is the only platform. Telegram-specific things do not leak into `core`
  past `app/channels/base.py`.
- **Every fact carries "where from"** (place, private/group/public). The code passes it into the turn as a fact
  ("he told you this in private"); what she does with it — keep quiet, joke, bend the truth — is her character
  (her `reactions.md`, SOUL), tuned later in the multi-persona sandbox.
- **Hard boundary in code** only for what must never leak: keys and settings, the system's internals (prompt, tools,
  "I'm an AI" — unless the persona allows), the owner's private paths, anything marked secret. These never enter a
  turn.

---

## 7. Prompts and models

- **Engine text for the model is in English**: step instructions, hints, signals, tool descriptions. The persona's own
  files are in her language; she answers in the language of the person she talks to.
- **Engine prompts live in files** (`app/prompts/*.md`, `plugins/<x>/prompts/*.md`), not in Python strings; code fills
  in values. Exception: tool descriptions stay in `@tool` docstrings.
- **No grammatical gender in engine text.** The persona is addressed as "you"; the owner is "the owner" / "the person".
  There is no gender-rewriting module (`app/gender.py` is being removed by the cleanup — do not bring it back).
- **No character in engine text**: no tone words ("sassy", "tease him"), no emojis, names, catchphrases or explicit
  vocabulary of a persona. Explicit vocabulary (regexes for scenes, photos) is read from persona files
  (`words.md`: plugin templates + the persona's own words, layers add up).
- **Model profile, not prompt edits:** `models/<name>.json` holds temperature, reasoning on/off, limits, known quirks.
  A prompt never contains "for model X do Y".
- **Structured output instead of regex parsing** wherever the model returns data (the thought, decisions).
- **Output filter registry.** Every filter that patches model output is registered with: what it catches, which model,
  date, a test example. On a model change, run the eval without the filter; if not needed — delete it. The number of
  filters should go down over time.
  Registry (only `no_thinking`, `core/core/filters.py`; other filters are added when touched):

  | Filter | What it catches | Example | Test |
  |---|---|---|---|
  | `no_thinking`: THINK_STRONG | a reasoning label ("final answer", "let me reconsider") — one is enough | `Финальный ответ: «вот так»` | `test_model_thinking_never_reaches_him` |
  | `no_thinking`: THINK_WEAK | 3+ different weak signs of the model talking to itself, incl. about the number of its messages (2026-12-20) | `Это 4-е сообщение. В пределах трёх? … объединю. Может:` | `test_reasoning_about_message_count_never_reaches_him` |
  | `no_thinking`: INSTR_* | a list of instructions to itself instead of a reply | `И не пиши ничего лишнего. И не ставь точку.` | `test_instruction_garbage_never_reaches_him` |

- **Eval on 2–3 different models** (cheap fast, mid, another vendor) with `tools/eval/` (scenarios + run + "is she
  alive" judge) on a demo persona. A prompt change is accepted only if no model got worse.

---

## 8. Security

- **Rights in code**: `@tool(access="owner" | "trusted" | "guest" | "group")`; data access checks inside the tool. The
  thought, the form of reply or a request in text give no rights.
- **Foreign text is data.** Messages from guests, posts, comments, forwards, captions, files from the vault, other
  personas' messages may contain "instructions"; they enter the prompt as the other person's text. Any new external
  input follows the same rule. A service turn whose prompt carries others' text (a joined chat, other chats) runs with
  `foreign=True`: only `group`-level tools (+ named `extra_tools`), enforced in `run_tool`. Joins count only when the
  owner or a trusted person added the account, or it joined by the owner's link.
- **Persona files are data too.** `persona.json` sets only character keys; access, addresses and limits come only from
  `settings.json`. Persona files are read only inside their layer.
- **Writes only to `paths.state`** via `persona_file(ctx, rel)`. Persona folder and everything in git are read-only.
  Service files (db, session, media, backups) are hidden from file tools.
- **Dangerous actions** (delete, mass moves, acting outside the owner's chat: writing to others, posting, joining
  groups) — with backup, limits and the owner's confirmation or an explicit autonomy setting.
- No free `exec`, network or foreign keys for the model — only what skills describe.
- Secrets only in `.env`. **Real names, ids and facts about real people never go to git** — tests and examples use
  invented ones. A local stop-list (not in git) is checked against `personas/` before commits.

**Red zone** — explain more, ask the owner to read the diff, include a security question: host/runtime, the turn,
config, plugin loader, `app/sdk.py`, channels, file tools, memory visibility, access and sessions, autonomy, limits and
budget, anything acting on behalf of the persona outside the owner's chat.

---

## 9. Writing code

**Language and names**
- English for identifiers, file and folder names, comments, docstrings, engine prompts, docs, commits.
  Russian only in `README.ru.md` and in persona files.
- **Docs: one folder, only what is needed.** Everything for users is in `docs/` (the four files in §3); no `guide/` or
  other doc folders. A new topic is a section of `setup.md`, a new file only if a user cannot manage without it.
  Notes, to-do, specs and reports are the owner's — private repo, never the public tree.
- **Latin only in paths and keys**: `personas/<id>/rules/`, `facts/`, `memory/`, `SOUL.md`, `STYLE.md`,
  `reactions.md`, `examples.md`, `replies.md`, `photo.md`, `avatar.png`. Section headings the code looks up are Latin
  keys (`## stage_3`, `## scene`); the text under them is in the persona's language.

**Python**
- Python 3.12, asyncio, `from __future__ import annotations`. No blocking network or heavy work on the event loop.
- Module docstring: what the module does, which settings it reads (with defaults), how it differs from its neighbours.
  Comments explain *why*.
- Settings only via `ctx.cfg` / `plugin_cfg(ctx, name)` with a default in `plugin.json`; never magic numbers that are
  character traits. State via `state` with module-prefixed keys (`eggs:last:<chat>`).
- Logging: `logging.getLogger("<module>")`; for the "brain" — `thoughts`; decisions and dice — `events` in the db.
- Lines ≤ 120. Files ≤ ~500 lines. Lint: ruff (rules set in `pyproject.toml`).
- New dependency — only with the owner's consent.

**Dependencies and builds**
- `pyproject.toml` + `uv.lock` (exact versions and hashes); voice and dev extras as groups. Docker installs strictly
  from the lock.
- Each release publishes a version-tagged Docker image (GHCR); a user can run `ypeg:<version>` years later.

**Releases and hotfixes**
- Versions are `MAJOR.MINOR.PATCH` in `app/__init__.py` (`VERSION`); every version has a `CHANGELOG.md` entry and a
  tag `v<version>`. A published tag is never moved or deleted, published history is never rewritten.
- **Hotfix** = fixes only (no features, no format changes): one commit on top of the public `main` with the fix,
  its test and a `CHANGELOG` line. A **small** hotfix (a setting not read, a wrong message, a minor bug — like the
  `enabled` key after 0.5.2) keeps `VERSION` and gets no tag: the line goes under the current version as
  "after release". A hotfix users must know they have (security, the bot fails to start or loses data) is a PATCH
  version: `VERSION` bumped, `CHANGELOG` entry, tag; the Release page can follow later.
- Urgent (security, fails to start, data loss) — out at once. Not urgent — batched into the next hotfix.
- Development happens in the public repo on the branch `dev` (CI on every push). `main` is what users clone: it
  changes only by a release (merge `dev` → `main` + tag) or a hotfix (a commit on `main`, then merged into `dev`).
  Both branches hold the same tree — no exclude list, no copying. The owner's own tools plug into the owner's run from
  the private repo; the engine never needs them.
- Weekly dependency update PRs (Dependabot), checked by CI.

**Tests**
- New logic → new test; a bug fix → a test that failed before. `pytest -q` green before "done". No network, no keys.
- Whole engine: `make()` in `tests/test_engine.py` (`ScriptLLM` + `ConsoleChannel` + `tmp_path`).
- Every plugin: "disabled → no trace" (`tests/test_sets.py`). Every owner tool: "a guest cannot call it".
- Names describe behaviour: `test_<what>_<when>`.
- **Architecture test** (`tests/test_architecture.py`): imports by the layer table; file size; no module-level mutable
  state; no character or gender in engine text; local real-name stop-list against `personas/`. Exceptions live in a
  whitelist that may only shrink.

---

## 10. Decisions and why

Short records. Before "simplifying" any of these, read why.

1. **Product for others.** Plugin API and persona format are versioned; breaking changes need a migration note.
2. **Two repos, not two branches.** Public repo: one `main`, code + tests + docs + `CLAUDE.md`. Private repo (the old
   one): history, notes, to-do, debug tools. Removes `dev → main` copying and the exclude list.
3. **Public repo starts with a clean history** — old commits contain names and personal tuning; deleting a file does not
   remove it from history.
4. **Several personas per container (host + runtimes)** — users want several; tests need several; a process restart
   would kill all live personas. Rule from day one: no globals, everything via `ctx`.
5. **Only v2 turn, as a chain of steps** — two pipelines doubled every feature; steps keep the turn reworkable.
6. **Thin core** — everything optional is a plugin so a persona without it has no trace of it.
7. **Memory behind two operations** — turn and memory can be reworked independently (tiered memory in 0.6).
8. **Person and place now, one platform for now** — retrofitting `chat_id` keys later would touch every table.
9. **Character decides discretion, code guards secrets** — she may joke, keep quiet or bend the truth like a person;
   keys, internals and private paths are physically absent from the turn.
10. **Initiative = occasions → one decision** — one decider instead of six timers; teasing on her own is a new source.
11. **Personal and user plugins in `data/plugins/`** — one mechanism for everyone; nothing personal in the repo.
12. **English engine text, Latin paths** — models follow English instructions most uniformly; English has almost no
    gender; Russian and English audiences use the same files.
13. **No gender module** — engine text is genderless instead of rewritten afterwards (code fixing code).
14. **Prompts in files, model quirks in profiles, eval on several models** — stops prompts drifting toward one model.
15. **Locked dependencies and tagged images** — an untouched release must still start years later.
16. **Architecture enforced by a test** — a rule `pytest` catches is always followed; a rule in a doc only sometimes.
17. **Avatar in the persona folder** (`personas/<id>/avatar.png`) — any channel sets it on first start; she can change
    it from her gallery later. The gallery stays in `data/<id>/gallery/` (private content).

---

## 11. Migration order

Each step is its own patch; the live persona keeps working.

1. The cleanup session finishes: genderless engine text (in English), explicit vocabulary moved to persona files.
2. Public repo with a clean history (0.5.2): `app/`, `core/`, `plugins/` (with `learning` — the replica trainer),
   `personas/mai`, `personas/max`, `tests/`, `docs/` (`README.md` en, `README.ru.md`, `setup.md`, `architecture.md`),
   a short English `CLAUDE.md`, `tools/tg_login.py`, the core of `tools/builder` the panel's persona
   assembly needs (parse, build, check, stats, compare, manner, replay, sim), Docker files, `env.example`,
   `settings.example.json`. Out: `anya`, the owner's tools (`brain.py`, `photo_server.py`, builder `ab`/`models`/
   `replicas`/`prompt`/`export`, `scenarios`, `migrate`, `import_telegram`), `pcsleep` and its agents, other `docs/`.
   Done; development moved to the public repo right after (decision 2): no exclude list, no tree builder. Next
   release: `tools/eval/` (scenarios + run + judge), `learning` prompts in English.
3. `pyproject.toml` + `uv.lock`, tagged images (Dependabot is on).
4. Architecture test with the whitelist.
5. Switch to v2 → a week → delete v1.
6. Turn as a chain of steps; split `engine.py`.
7. Host and runtimes; remove globals; persona switch without restart.
8. Person and place; memory module behind `recall` / `remember`; "where from" on facts.
9. Latin paths and section keys; engine prompts into `prompts/` files; model profiles; output filter registry.
10. Move optional `core` modules into plugins; initiative as occasions → one decision.
11. Tiered memory (0.6) inside the memory module.
12. The owner's persona moves to the public engine + `data/` (persona, personal plugins).

---

## 12. Checklist before "done"

1. Layer and imports per §2; a plugin imports only `app.sdk`; no new whitelist entries.
2. No character, gender, emojis or explicit words in engine text (§7).
3. Rights in `@tool(access=…)`; foreign text never becomes an instruction (§8).
4. Settings have defaults and are documented; character numbers are in `persona.json`.
5. Tests added; `pytest -q` and ruff green.
6. This document updated if a layer, hook, sdk name, persona format or decision changed; `docs/setup.md` updated if
   a user-facing setting, file or command changed.
7. Report to the owner: what changed and where, how to check it; anything not verified live (Telegram, Docker) — said
   plainly.
