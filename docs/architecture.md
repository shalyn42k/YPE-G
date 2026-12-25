# YPE-G architecture

*Checked against version 0.5.4.*

This is the single source of truth for how the project is built and how code is written in it.

**Who it is for.** For people who work on the project and for AI assistants who write code in it. The rules are the
same for both. A person who wants to understand how it is built needs §1, §2, §4–§12 and §18. §13–§16 are for those
who write code: prompts, security, quality, runtime. §19 is why things were decided. §3, §17 and §20 are reference:
where new things go, how to write code and what to check before calling work done. Check commands and rules for
working with code are not repeated here — they are in the project's `CLAUDE.md` (sections "Before you change code",
"Check", "The main rules"); the list of ready capabilities and plugins is in `docs/README.md`, section "Plugins". An AI
assistant reads the whole file before touching code: the project's `CLAUDE.md` imports it, and it can be imported into
any other assistant the same way — with one link line in its rules file.

**How to read it.** Every section says what is **true in the code now** and what the **target** is. Every section
carries a status:

- **done** — the code matches the text;
- **partial** — some of it is in the code; the gap is named;
- **not done** — target only.

Code references are to the tree at commit `fe76d07`. Rule for new code: build toward the target; never add a new
exception; when you touch code that is an exception, move it toward the target if the change is small, otherwise leave
it and say so.

**A task is done when the step it rests on is ready** (§18); until then it is written into that step's list and waits.
So new features planned for 0.5.x versions are not taken yet: a reminder waits for intents in the thought, "write
first" waits for one decision on initiative, a new plugin waits for the plugin contract. The exception is what breaks
the live persona right now (a turn drops, something behind the hard boundary leaked — keys, secrets, private paths (§9, §14) — money is spent): this is fixed at once, by
fixing the cause, with no new word lists or filters. The list is complete: everything else, for example "promised a
photo and did not send it", waits for its step (here, step 4). An ordinary fact from the
private chat showing up in a group is a bug since decision 39: a foreign chat gets only what is explicitly allowed (§9).

**Decided or not decided.** Decisions taken, with their reasons, are in §19. What is marked *(not decided)* still
waits for a decision: nothing is built on it.

**Project words.** In this document they mean only this; the rules are in the sections.

| Word | What it means | Section |
| --- | --- | --- |
| **persona** | a character the engine runs: character files, memory, settings, its own account | §1, §16 |
| **owner** | a role in the engine: the person the persona belongs to; he has a private chat with her and his own tools | §9, §14 |
| **guest** | any other person who writes to the persona; their text is data, not instructions | §9, §14 |
| **turn** | everything the engine does from an incoming message (or an occasion) to the sent reply | §4 |
| **thought** (think) | the first model call in a turn: understands the message and writes the decision as fields; writes no reply text | §4, §5 |
| **say** | the second model call in a turn: writes the reply and calls tools according to what the thought decided | §4 |
| **intent** | a thought field: what the other person wants or what she decided to do (photo, reminder, task) | §5, §6 |
| **fact** | one row of memory: what is known, about whom, from which chat, when and from where | §8 |
| **state key** | one value of the persona's current state (sleep, mood, scene); one owner module writes it | §10 |
| **occasion** | a reason to write first ("silent 3 h", "morning"); core and plugins only raise occasions, one place decides and sends | §11 |
| **plugin** | an optional part that adds a capability; disabled — no trace of it | §12 |
| **plugin contract** | what a plugin declares, what it receives, where it writes and what happens on its error | §12 |
| **decision log** | a record for every turn: what she saw, what she decided, what she did | §15 |
| **bench** | a separate container with a copy of the data for measurements; measurements are never taken on the live persona | §15 |
| **gate** | a check by code before the turn: whether to answer at all (sleep, busy, access, limits) | §4 |
| **form of reply** | what she answers with: text, photo, sticker, meme, voice; the thought chooses | §4 |
| **note** (`notes`) | a module's text for the turn prompt (the `notes` hook); in the new turn only core reads it, plugins speak through signals | §4, §13 |
| **fact tier** | how long-lived a fact is: it sets how fast the fact decays | §8 |
| **number noise** | the spread of a number between two identical runs; a change smaller than the noise does not count as a change | §15 |
| **taste** | how she sounds to a person; code does not count it | §15 |
| **signal** | a fact line from code for the thought (the `signals` hook): what happened and what is allowed this time; this is how plugins speak in the new turn | §4, §12 |
| **flag** | a turn mark from the `flags` hook ("yandere mode", "he is a guest"); both turns collect it, modules learn of each other's mode through it, and situational pieces of the persona are picked by it | §2, §4 |
| **dice** | a random roll of the engine; the result goes into the turn context and the log | §11 |
| **set** | a plugin that owns optional core modules | §12 |
| **trusted** | an access level between owner and guest | §14 |
| **autonomy** | a setting: what the persona may do outside without the owner's confirmation | §14 |
| **red zone** | parts of the code where a mistake is costly (host, access, money, actions outside the owner's chat); a change comes with a risk review | §14 |

**Before adding anything, answer these questions.** They are for whoever writes code — an AI assistant or a person;
the section that holds the answer is in brackets:

1. Does it need to know what a message *means*? Then the meaning comes from a thought field, not from a word list (§5).
2. Does it promise an action? Then the action is an intent field and the decided–said–done check covers it (§6).
3. Does it store something about a person or a chat? Then it is a fact with a source, or a state key with one owner
   module (§8, §10).
4. Does it want to write first? Then it raises an occasion; it does not send by itself (§11).
5. Is it a plugin? Then it follows the plugin contract (§12).
6. How will we know it made things better? Name the number (§15).

---

## 1. Goal and principles

YPE-G is an engine for living characters in messengers (Telegram first). It is a **product for other people**; the
persona of the project's author, shalyn42k, is its first user. Below the author is called `shalyn42k`.
Two demo personas ship with it (`mai`, `max`), **unassembled**: no tuning to any real person. A user's persona is
built from their answers and example replies and then tunes itself.

1. **Code does not know the character.** Code decides *when*, *on what* and *what to do*. *Who she is* — words, manner,
   reactions, humour, numbers — lives in the persona's files. *(partial. It must not be like this; it is a leftover not
   yet removed: character words still lie in code — `core/life/nudge.py`, `core/life/state.py`, `core/life/mood.py`.
   They move into persona files at step 8, §18.)*
2. **Code does not understand speech; the thought does.** What a message means is decided in one place — in the
   **thought** (§5). Code acts on fields, not on words. *(not done: about 70 places decide meaning by word lists.)*
3. **What she decides, says and does must agree, and code checks it** (§6). *(not done.)*
4. **Plugins only add, by contract** (§12). Disabled → the capability is gone, and no trace of it in the prompt.
   A plugin error never drops a turn. *(partial: "no trace" is covered by a test; an error in a hook of the turn is
   caught by `_hook` (§12), but `status`, `menu`, `menu_persona`, `panel`, `reach_weight` and `initiate_block` are
   called outside the turn and are not wrapped yet.)*
5. **One process, many personas, no shared data.** *(not done: switching persona restarts the process.)*
6. **Security in code, not in the prompt.** What must never leak never gets into a turn. *(done for keys, rights and
   foreign text; partial for the boundary between chats — §9.)*
7. **No prompt fitting to one model.** Prompts state intent; model quirks live in model profiles. *(not done.)*
8. **Measured, not felt.** A change to how a turn works is accepted on numbers (§15). *(not done.)*
9. **Less code.** Delete before adding. No abstractions or settings nobody turns.
10. **Fix the cause, not the symptom.** A breakage is first traced to the design decision that allowed it, and that
    decision is fixed. A patch on the symptom is not accepted; several breakages with one cause get one fix of the
    cause, not several small ones (decision 18, §19).

**When principles conflict**, the earlier one in this order wins: security (6) → decisions taken (§19) → speech is
understood by the thought (2) → decided–said–done (3) → measured (8) → less code (9). Principles 1, 4, 5, 7 and 10
are not in this order *(not decided: where they stand if they conflict with others)*. Example: "less code" does not
justify a new word list for meaning; a word list is shorter today and costs a fix per new phrasing later.

---

## 2. Layers and dependencies

Status: *partial*.

```
5. data       personas/<id>/  data/<id>/  settings.json  .env          ← who she is, her memory, secrets
4. plugins    plugins/<name>/  data/plugins/<name>/                    ← optional capabilities
3. core       core/<group>/                                            ← behaviour every persona needs
2. engine     app/  (host, runtime, turn, memory, skills, plugins, persona, config, db, sdk)
1. adapters   app/channels/  app/llm/                                  ← the outside world
```

(Notes on the right of the diagram: 5 — who she is, her memory, secrets; 4 — optional capabilities; 3 — behaviour
every persona needs; 1 — the outside world.)

| Who | May import | Must not import |
|---|---|---|
| plugin | `app.sdk` only; inside itself `from . import x` | `core.*`, any other `app.*`, other plugins |
| `core/*` | `app.sdk`-level helpers, `app.skills`, `app.persona`, `app.text`, `app.render`, `app.timeutil`, `app.llm.base`, `app.channels.base`, shared types; other `core` modules | `plugins.*`, concrete channels (`telegram`, `botapi`) except the control panel in `core/debug` |
| engine (`app/`) | adapters, registry, persona, db | concrete `core` modules or plugins by name — only hooks, flags, `active()` |
| adapters | their own `base.py`, `app.text` | engine, `core`, plugins |

Plugins talk to each other **only** through signals, flags, `active(ctx, name)`, declared state (§10) and `requires`
in `plugin.json` — never by import.

**As is.** Plugins import only `app.sdk` (tested). Core does not import plugins, but knows six† by name
(`relationship`, `attitude`, `learning`, `yandere`, `persona_switch`, the `photogen` key: `core/life/state.py`,
`core/life/nightly.py`, `core/chat/flirt.py`, `core/life/grudge.py`, `core/chat/feedback.py`, `core/chat/notes.py`,
`core/debug/panel.py`, `core/chat/gallery.py`, `core/core/forget.py`, `core/life/housekeeping.py`). `core/chat` and `core/life` import each other (12† imports each way).
The layer test `tests/test_architecture.py` reads every import in `app/`, `core/`, `plugins/` and `tools/` with `ast`
and checks it against the table above (the table has no rule for `tools/` yet, so its imports are read but never fail: `tools/eval` imports `app.engine` and `app.main` freely); it reads the "May import" column strictly. A module named by a string literal in
`importlib.import_module("…")` (also a relative one with `package=`) or `__import__("…")` is checked like an import,
and so is `from A import B` when `A/B.py` or `A/B/` exists. **Blind zones**, which the test cannot read and which are
listed by hand: a module name that comes from a variable (**Loaders by name: 2†** — `app/plugins.py`,
`app/skills.py`); code run by `exec`, `eval` or `importlib.util.spec_from_file_location`
(**Code run from a string or a file: 0†** — a new one fails the test until it is read and listed); what a plugin does through `plugin.json`
(`core`, `requires`) rather than an import; files outside `app/`, `core/`, `plugins/`, `tools/`. It fails if an import breaks a rule and is not in its exception list, and if a
list entry is not needed any more. A number or list marked † in this section is checked by `tests/test_docs.py`
(counted from the code; "~N" has a tolerance of 10 %); when that test fails, fix the number here or the code, not the
test.

**Layer exceptions: 25†** — the length of `EXCEPTIONS` in `tests/test_architecture.py` (§15): 15 were written in
this section before the test existed, 10 were found by the test. Each entry is "file → module". They may only shrink. The list below is the same set in words; entries marked "found by the layer test, 22.12"
were not written here before the test existed.

**Known exceptions (may only shrink):**
- `app/turn2.py` imports `core.chat.feedback`, `core.chat.lang`, `core.core.examples`.
- `app/engine.py` reads sleep and busy state keys directly *(not an import; not in the layer test)*.
- `core/*` imports `Gate` (and `Ctx`) from `app.engine` — `core/life/busy.py`, `core/life/sleep.py`,
  `core/people/boundaries.py`, `core/people/guests.py`. `Incoming`/`Media` come from `app.channels.base`, which the
  table allows; moving shared types to a dependency-free module is the target.
- `app/sdk.py` re-exports helpers from `core.chat`, `core.chat.gallery`, `core.chat.gallery_inbox`,
  `core.core.examples`, `core.debug`, `core.life`, `core.people.notes`.
- Core knows plugins by name (above) *(not an import; checked by `tests/test_docs.py`)*.
- `core/debug/panel_build.py` imports `tools.builder`; found by the layer test, 22.12: `core/debug/panel.py` too.
- Found by the layer test, 22.12: `core/chat/feedback.py`, `core/chat/flirt.py`, `core/life/nightly.py`,
  `core/life/state.py` and `core/debug/panel.py` import `app.plugins` (plugin settings, `active()`, the toggles of the
  control panel). The table lists no such import for core.
- Found by the layer test, 22.12: the adapters `app/channels/telegram.py` and `app/channels/bot.py` import
  `app.config` and `app.persona`, which are engine modules.
- Files over the size limit: `app/engine.py` (1091† lines), `plugins/photogen/photogen.py` (~670†),
  `plugins/attitude/attitude.py` (~630†), `plugins/learning/trainer.py` (~620†), `app/channels/telegram.py` (~610†),
  `core/core/forget.py` (~520†), `core/work/files.py` (~520†), `core/people/guests.py` (~510†),
  `core/debug/panel.py` (~500†), `app/turn2.py` (567†), `core/debug/thoughts.py` (~600†). `attitude.py`, `forget.py`
  and `files.py` were not in this list before the test existed; `turn2.py` went over the limit with step 3 (526 after the thought parser moved to `app/thought.py`, 0.5.5).
- Module-level mutable state†: `app/lifecycle.py`, `app/turn2.py`, `core/chat/voice.py`, `core/debug/thoughts.py`,
  `core/debug/panel.py`, `core/debug/panel_build.py`, `core/life/memlock.py`, `core/work/files.py`,
  `plugins/learning/trainer.py` (a `global` statement, or a mutable container under a lowercase name).
- Two turn pipelines (v1 in `engine.py`, v2 in `turn2.py`) — §4.
- `plugins/learning` prompts are in Russian with grammatical gender.

---

## 3. Where new things go

Status: *partial*.

| Adding | Put it in | Model on |
|---|---|---|
| Optional capability | `plugins/<name>/` under the contract (§12) | `plugins/eggs/` (gate), `plugins/ideas/` (tools, jobs, hooks, panel) |
| Behaviour every persona needs | `core/<group>/` module | a sibling in the same group |
| Same, but switchable | `core/` module + set `plugins/<set>/plugin.json` with `"core": [...]` | `plugins/life/` |
| A new kind of request from the person | an **intent** (§5): a declared kind + a handler | — (first ones come with step 5, §18) |
| A new kind of thing to remember | a **fact kind** in the memory module (§8) | — (step 6) |
| A new reason to write first | an **occasion source** (§11) | — (step 7) |
| A new state of the persona | a **state key with one owner** (§10) | — |
| New platform | adapter in `app/channels/` by `base.py` (attachment kinds: one list, `MEDIA_KINDS`) | `app/channels/console.py` |
| New model provider | `app/llm/` by `base.py` | `app/llm/openai_compat.py` |
| Model quirks | model profile `models/<name>.json` *(not done)* | — |
| Text for the model from the engine | `app/prompts/*.md`; a plugin's — `plugins/<x>/prompts/*.md` *(not done: Python strings)* | — |
| Tool description | the `@tool` function docstring (it is the schema) | any `@tool` |
| Character words, manner, reactions, explicit vocabulary | persona files | `personas/mai/` |
| Character numbers | `persona.json` | — |
| Plugin defaults | `plugin.json → defaults.plugins.<name>` | `plugins/yandere/plugin.json` |
| Engine defaults | `DEFAULTS` in `app/config.py` | — |
| Neutral reaction template of a plugin | `plugins/<x>/persona/reactions.md` | `plugins/relationship/persona/` |
| shalyn42k's personal plugin, a user's own plugin | `data/plugins/<name>/` (not in git). *Now personal plugins live in the private repo and are mounted into the container read-only; the move is step 11.* | — |
| Persona assembly the control panel needs | `tools/builder/` (see the exception in §2) | — |
| shalyn42k's debug tools | private repo | — |
| Docs for users | `docs/` only: `README.md`, `README.ru.md`, `setup.md`, `architecture.md` | — |

In doubt "core or plugin" → plugin. Core is only what a persona cannot talk or stay safe without: channel, turn,
understanding, memory, security, control panel.

---

## 4. The turn

Status: *partial*.

### As is

```
channel → receive (batch, per-chat lock, "still typing") → gates → [v1: one call | v2: think → say] → filters → deliver
```

(Step by step: channel → receive (a batch of messages, a per-chat lock, "still typing") → gates → [v1: one call |
v2: think → say] → filters → deliver.)

- **Two pipelines.** `chat.turn` switches between v1 (`app/engine.py`) and v2 (`app/turn2.py`). shalyn42k's persona
  runs v2 since 2026-12-20; the default is still v1. v2 is built on v1: v1 hooks are struck by name (a list of 14
  function names, `REPLACED`). There are 49† `notes`/`system` hooks (46† and 3†). In v2, core notes, except `REPLACED`,
  go into the context of think and say (`_named_notes`, `scene_by_thought`, `say_history` in `app/turn2.py`); v2
  skips plugin notes and `system` (`_named_notes`, `turn`) — in v2 a plugin speaks through signals and
  `ctx.report["say_facts"]` lines (up to three, for say, in `turn`).
- **Think** sees: the think prompt, tool groups, persona core, reactions, liked examples, signals, the last 12 replies,
  and a context block cut at 3000 characters (diary, people notes, yesterday's recap — whatever fits). It does not see
  `MEMORY.md`, the owner profile or the manner. It returns 15† fields (`THOUGHT_KEYS`), among them `facts` (the ONE numbered
  time line the reply needs, §7); five (`other`, `feel`, `want`, `length`, `use`) are cut to 200 characters; `answer` is read by nobody.
- **Say** sees the persona prompt, memory, the owner profile, rules, the session history, tools and a retelling of
  the thought. In v2 it gets the time as the `time_facts` note (both clocks and F0, plus the time line the thought chose, §7) and the pause marks in the history; it sees
  reactions only through the thought's text.
- **Tools by form.** Say gets text tools plus the tools of the form think chose (`_tools`, `app/turn2.py`); photo tools
  only when the form is `photo`. When think picks `text`, she cannot send a photo even if she then decides to send it.
- **24† output filters** patch or cancel the reply; length is set in five places and the length filter cuts about one
  reply in four. With `behavior.voice.lengthAfterHooks: true` the cut moves to the last step: `turn()` puts the limit
  in `ctx.report["length_cap"]` and the hook `cap_length` (`core/chat/length.py`, order 999 — the last, never put a hook
  above it) cuts after all other filters, counting lines per bubble (so « / » counts); a stage direction (a whole line in `*…*`) is not a reply, all lines are
  at most twice the allowance. In an intimate scene (the thought's field `scene` = «сцена») in the owner's private chat (not a guest, not a group) with `behavior.voice.capInScene: false`
  (default true) neither cut applies — the old one in `prep` nor the hook; only `chat.maxBubbles` limits; «флирт», an unparsed
  thought and service turns are cut as usual. The same condition (`ctx.report["no_cap"]`, counted once before the say input is built;
  `prep` reads it) decides the last line of the say input: when the form is `text` or `photo` (for a photo the number counts text
  messages besides the shot — the cut does not count the shot either), the thought has a `length`, there is no
  `task`, the turn is not a service turn and not `uncapped`, and `no_cap` is false, the thought's number goes at the very end of the
  message as `[Messages: 1-2 — not more.]` (a string content — after a blank line; a list — as the last text item), because say
  obeys it there better than in the notes (the line `reply: text, messages: N` in the notes stays). It is not in `hidden`; a repeat
  of it on its own line is cut by `no_notes` (a reply of only that line goes silent, no redo) — a paraphrase is not caught, a
  risk taken. No key: switching it off means reverting the commit. Without the keys the old cut in `prep` stays, byte for byte. The reserve over the thought's `length` is `behavior.voice.extraMessages` (0–3, default 1; a persona
  value outside that is dropped with a log line).
  The note `real_lines` (her real replies) carries a length norm («usually answer with N messages»): in v2 only think sees
  it (the full note sits in `ctx.report["think_notes"]`); say gets the samples and the question habit without it, so
  the length is the thought's. In v1 the note is whole.
- **Errors.** Only `LLMError` is caught around think (a network failure: `llm_error`, the turn goes on with an empty
  thought, no parse events). Parsing think's answer (`app/thought.py`) never raises, see the table below. An error in a hook of the turn — a gate, a flag,
  an output filter, a signal or a note, of the core or of a plugin — is caught by `_hook` and written as `hook_error`
  (§12); the turn goes on as if the hook returned nothing, except a failed safety hook (`gate`, `outgoing`): it stops
  the turn or the reply. A turn that is still dropped (the batch is already taken) is retried once after a restart —
  private chats only, within 30 minutes (since commit `c5818b1`).

### Target

```
channel → receive → gates (code; §5 for the cheap pre-turn call) → prepare → think → say → check → deliver
```

(Step by step: channel → receive → gates (code; for the cheap pre-turn call see §5) → prepare → think → say → check →
deliver.)

| Step | Input | Output | Who |
|---|---|---|---|
| prepare | batch, `ctx` | facts: time and who started (§7), facts about the person (§8), signals, intents a plugin may handle | code |
| think | persona core, reactions, facts, a memory digest with a cut priority, recent history with time marks | a **thought**: schema-checked fields, including **intents** (§5) and what to recall | model, structured output (cheap and fast; chosen by a measurement on 50–100 real turns) |
| say | persona prompt, history, the thought, facts on the recalled topic | reply + tool calls | main model, **base tools always** + the tools of the declared intents |
| check | thought, reply, tool calls | pass / one redo / logged mismatch (§6) | code |
| deliver | reply | bubbles, media, statuses; a decision log entry (§15) | code |

- **Parsing a model answer never raises.** Every parser of model output returns a safe value on any input; parse
  errors are logged as events, separate from network errors. *Done for the thought (§18, step 4, piece 1); the dead
  field `answer` is removed in a later piece of the same step.* `parse_thought_full(text)` in `app/thought.py` returns
  the thought and a list of `(field, error class)`; `parse_thought(text)` returns the thought only. The table
  `THOUGHT_FIELDS` holds (name, coercion, default) per field; `THOUGHT_KEYS` in `app/turn2.py` stays a written tuple (a doc test reads it)
  and a test checks that it names the same fields in the same order. The turn writes `thought_field_error`
  (`field`, `error`) per bad field and `thought_parse_error` (`error`) when the whole JSON did not parse; a network
  failure is `llm_error` and writes neither. `null` or a missing field is never an error.

  | field | an error is | value then |
  |---|---|---|
  | `other`, `feel`, `want`, `use`, `length` | a list or an object (a number becomes a string: `use: 5` is a meme number) | `""` |
  | `serious`, `task`, `about_owner` | none of: bool, 0/1, `"0"`/`"1"`, `"true"`/`"false"` (any case); `""` and `null` are not errors | as before, `bool(x)` |
  | `answer` | not a list; an item that is not a number (also `"²"`) | the item is dropped |
  | `reply_to` | not a number (also `"²"`) | `None` |
  | `worth` | not a number, or a number too long to be finite (400 digits; `""` is not an error; a number above 10 becomes 10, as before) | `None` |
  | `need`, `facts`, `scene`, `form` | none: unknown values are dropped or normalised as before | the default |

  Changed by this piece: `"false"` in `serious`/`task` was `True`, now `False`; a list in a text field was joined into a
  string, now `""` with an event. An unknown value in `serious`/`task` (`"yes"`, `2`, a list) keeps `bool(x)` and gets an event.
  Module-level numbers of `app/`, `core/`, `plugins/` are listed in `tests/data/numbers.json`; `tests/test_numbers.py` fails when one changes unannounced.
- **Base tools** are a small fixed set: reply, photo, sticker, memory. The set is kept small because with a large one
  the model writes a call as text; the share of such calls is measured on the bench before and after.
- **Cut priority** for think's context: what is cut first is written down and covered by a test (current: plain
  3000-character cut, no order).
- **One pipeline.** The old turn (v1) is removed when all three conditions are met:
  1. on the bench the new turn is no worse than the old one on the code numbers (§15): turn not dropped, no fact
     leaked, "said, not done". *Not available yet:* `tools/eval` runs only the new turn (it forces v2), and "said, not
     done" is counted from the thought (`form=photo`, no `media_sent`), which the old turn does not have. "Requests
     heard" is not counted for the old turn either — it has no thought;
  2. in a blind pair comparison shalyn42k picks the new turn's reply in at least 70% of pairs (§15);
  3. the live persona runs a week on the new turn with no rollback.

  **New code and tests are written only for the new turn (v2)**; nothing is added to the old one (v1), things are only
  deleted from it — no new `notes`/`system` hooks. (One hook added in 0.5.4 serves v2 only: the `time_facts` note, §7; it is silent in v1.)
- `engine.py` splits into **receive**, **turn**, **deliver**. History compaction moves into memory.
- **The thought gives no rights.** Tools are limited by `@tool(access=…)`; extra fields are dropped by code. *(done)*
- **A promised message** (`ctx.say(..., uncapped=True)`, `ctx.send(..., uncapped=True)`): something the owner asked
  for himself (a reminder, a digest). Not cut to `length`; passes `behavior.maxUnanswered`; every other filter
  applies. A plugin that sends promised messages takes the chat id from `ctx.cfg.owner_id` itself. *(done)*
- **A retelling** (`ctx.say(..., relay=True)`, default `False`): the turn passes on what neither the owner nor she
  wrote (in the public core only the retelling of a joined chat, `core/people/guests.py`; a digest, a reminder and her own initiative are not marked). Her messages of that turn (text, sticker, photo, a redo) are
  written with `relay=1` and are nobody's start in the time facts (§7). "Promised" and "retelling" are separate marks: a digest is promised but not a retelling, so it is
  counted as her message. Her own initiative (writing first, a nudge) is
  not a retelling: leave `relay` out. A plugin must ask first whether the engine knows `relay`
  (`inspect.signature(ctx.say)`): an older engine raises `TypeError`. *(done)*
- **`ctx.report["pause_marks"]`** — pause marks for the history, a list of `(time, text)` put by the `time_facts` note
  and read by `with_marks` in `app/turn2.py` (§7).
- **`ctx.report["task_handled"]`** and the thought fields `task` / `need` (tool groups) are the current way to widen
  tools *(done, measured as almost never used: `need` empty in nearly all turns)*. `need` and `tools_more` go away in
  step 4, when base tools arrive; `task` and `task_handled` in step 5, when a task becomes an intent.

**Hooks** (canonical list: `HOOK_POINTS` in `app/skills.py`): `incoming`, `joined`, `control`, `gate`, `flags`,
`signals`, `outgoing`, `turn_done`, `status`, `menu`, `menu_persona`, `panel`, `reach_weight`, `initiate_block`;
`notes` and `system` go away with v1: in v2 only core reads them. A plugin that needs to tell the model something does
it, now and later, with a signal (for think) or a fact for say; in the target both go through prepare (§4, table).

---

## 5. Who understands a message

Status: *not done*.

**As is.** About 70 places decide meaning by word lists or regexes, 25 of them weighty: photo requests (four lists),
promises, "back later", sleep and wake words, tasks for the system, importance while she is asleep. On real phrases
half of photo requests are missed and the "important" list is wrong in almost every case (measured on 2386 real
messages, December 2026).

**Target.**
- **The think step is the only place that interprets the person's words.** It returns intents as fields:
  `intents: [{kind, args}]`. A kind is declared by core or by a plugin (§12) with a one-line English description;
  the think prompt lists the declared kinds. Code and plugins act on `kind` and `args`, never on the text.
- **Before the turn**, where code must decide without a turn (she is asleep and he writes; she is busy), it asks a
  **cheap model call** with the last 3–5 lines, not a word list. The question and the allowed answers are fixed in code.
- **A word list is allowed only for:**
  1. strict formats: commands (`/forget`), times (`07:30`), ids, links, file names;
  2. names and aliases of people and personas;
  3. forbidden output (filters on what she must never say), registered in §13;
  4. persona vocabulary the persona files define (explicit words), read from `words.md`.
  Anything else — a request, a mood, a joke, urgency — is an intent.
- **Removing a list** comes with the intent that replaces it, in the same change, with the measured share of heard
  requests before and after (§15).

---

## 6. Decided — said — done

Status: *not done*.

**As is.** Nothing checks that say did what think decided, or what she said she did. Measured on the live install:
"decided photo — photo sent" 2 times in 7; in the rest no tool was called and the sending was described in words.
`engine._redo` repeats a turn only for filters.

**Target.**
- The check step compares three records of the turn: **decided** (thought: form, intents), **said** (reply text),
  **done** (tool calls and their results, media actually sent: today only the gallery and meme sends write `media_sent`, a GIF meme included, §15).
- A mismatch of a declared kind (decided photo, no photo sent; said "sent", nothing sent; promised a reminder, no
  reminder stored) → **one redo** of say with the mismatch passed as a fact; still a mismatch → the reply goes as is,
  the mismatch is logged (§15). Never a loop.
- What counts as "done" for each intent kind is declared with the kind (§12).
- The share "said, not done" is one of the code numbers (§15).

---

## 7. Time and who started

Status: *done in the tree (step 3, 22.12)*; the dialogue number on the bench (below) is not taken yet.

**As is.**
- One source of time facts: `core/chat/timeline.py`, `facts(ctx)`, only from the `messages` table (direction and
  time): the time now for both sides, minutes since the last message in this chat, who wrote first today (by his
  clock) and who wrote first after the last gap (the length of the gap is counted but not put in the line). In a group the count is for this person and
  the persona only. Only live messages count: his commands (`/…`) and engine events (`[…]` without an attachment) are
  nobody's start; her own message on her initiative is hers. Her retelling of what others wrote (in the public core —
  joining a chat; a plugin may add its own; `ctx.say(..., relay=True)`, column `messages.relay`, migration 3) is not live: nobody's start, it does not
  reset "how long since" and it does not break a pause (marks are counted as if it were not there). Known limit:
  rows written before 0.5.4 have `relay = 0`, so an old retelling of a joined chat counts as her start. A digest plugin that
  does not pass `relay=True` (the author's private digest does not yet) makes her the first writer of the day: after a
  morning digest she answers "me" to "who wrote first today" (decision 39). Back up the live db before the
  first start with migration 3 (an older build opens such a db and writes to it; the column stays unused).
  Facts read the last 400 messages of the chat (`LOOKBACK`) and every message since his midnight or the last 16 hours,
  whichever is earlier: "today's first" and "the last resumption" see the whole span even on a day of more than 400
  messages; a group, which shows F0 only, reads the window alone. Marks read the last 400 only: in a busy group a person may get "no earlier messages here".
  In a guest's chat "their time" is the owner's time zone (`owner.tz`).
  The gap is `chat.timeline.gapMin` (30 minutes, `docs/setup.md`); there is no number in the code.
- The facts are numbered lines, `lines(f)` in `timeline.py` (`line(f)` joins them with `; `), one rounding for all of
  them (whole minutes, `// 60`; the marks use it too):
  `F0: since the last message in this chat: 3 h` (from the last message of either of them; always there),
  `F1: today's first message (before this one) — yours|theirs, 09:10` (by his clock; when there is a night break the line adds "— the tail of the night talk; the morning is F3"),
  `F2: after the last pause of 5 h the chat was resumed by you|them at 18:40` (the last resumption within the last 16
  hours, not the calendar day, so a return at 23:40 is still there at 00:10) or, when the message being answered itself
  came after a pause of `gapMin` or more, `F2: after a pause of 5 h the chat was resumed by them with this message`.
  `F3: after the night break — you wrote first, at 07:22, 4 messages before they answered` (0.5.5): the first break of
  at least `chat.timeline.nightGapH` (4) hours since his local midnight that began before `chat.timeline.nightEndH` (6) (his clock; `docs/setup.md`; a daytime break is not the night one), if there were messages today before it; who wrote first after
  it, when, and how many in a row before the other one answered. Searched over every message of today, as F1 (the same
  `since`), not only the last `LOOKBACK`; no break, or nothing before it today — no line; a group has no F3.
  F1 and F2 count the rows before the current batch (`old`): the batch is already in `messages`, and counted in it
  would be the "first after the pause" itself. Only in a private chat: **a group sees F0 only**, since "who wrote
  first" there is per person while the marks run over the whole chat (a change of behaviour in groups).
  Besides the old keys `facts()` returns `tz` (his time zone) and `group` (read by `lines()` to cut F1/F2/F3 in a group),
  `first_today_ts` and `resumed_ts` (the times that `lines()` turns into `hh:mm`) and `resumed_now_min` (the pause before the
  current message, or `None`; `lines()` reads it for "with this message") and `night_break` (the night break for F3: who wrote first after it, when, how many in a row, or `None`); nobody else reads them.
- Think: the `perception` signal takes the time and the joined lines from `facts()`; it formats no time itself (a test
  reads its code with `ast`). The thought field `facts` (`["F1"]`; read tolerantly: `"f1"`, `1`, `"1"`, one value or a
  list; anything else is dropped) names the ONE line the reply needs (the prompt ties each to a question: `F1` — who wrote first today, `F2` — who resumed after the last pause, `F3` — who wrote first after the night break (the morning; after a night talk "who wrote first today" is F3 too — shalyn42k, 24.12), `F0` — how long since the last message; `[]` if time is not part of the reply; of two numbers only one goes on — the first of `F1`/`F2`/`F3`, else `F0` — `one_fact` in `app/turn2.py`). A number the turn does not have (`F9`, `F1` in a
  group) is dropped and written as the event `thought_bad_fact`; a non-empty value that gives no number at all (`"abc"`) is the same event, not silence; a failure while reading the field gives `[]` and a
  log warning. The field is also in the `thought` event.
- Say (v2 only): the note `time_facts` (not in `REPLACED`) carries both clocks and F0 always; the lines F1-F3 that the
  thought named in `facts` are added inside the same brackets (`scene_by_thought` in `app/turn2.py`, after the thought;
  the lines are computed once, by `time_facts`, and kept in `ctx.report["time_lines"]`). No thought or an empty field —
  clocks and F0 only. `tools/eval` calls `think` without `time_facts`, so there the field is read but gets no lines.
  The note is silent when the turn is not v2, so v1 keeps its `status` note and its history unchanged.
- The history carries a mark only on a gap: the one template `TIME_MARK` of `timeline.py`. The pauses are found in
  `messages` by the same live messages as the facts, so in a private chat a mark never disagrees with F2 (no pause in
  `messages` — no mark; the text has only the length of the gap and the hour of the message after it, never who
  wrote). `history.ts` (`db.history(with_ts=True)`, off by default) only says where to put it: before the first
  history row with text whose `ts` is not earlier than that message (a row is written at the end of a turn and a
  silent turn writes none; a row with no text, a tool call, passes the mark on). It is put when the request is built,
  for both steps; the db is not changed. The pause right before the message being answered has no history row yet;
  the fact line carries it. In a group the pauses for marks are counted over the whole chat (the history must not
  change with the author of the current message); "who started" stays per person. Known limit: a history row is
  written at the end of a turn, so if a turn was still running when the message after a pause arrived, the mark
  stands before that running turn's rows (pinned by a test). The note `time_facts` computes the marks and puts them
  into the turn report as `ctx.report["pause_marks"]` (a list of `(time, text)`); `app/turn2.py` only places them, so
  it imports nothing new from `core` (§2). The clock helpers (`hm`, `weekday`, `at`) live once, in `app/timeutil.py`; `core/life/state.py`
  keeps thin names over them. Dates for the model come from `timeutil.day_label(tz, ts, now)`: `today`, `yesterday (22 Dec)`,
  `Mon 21 Dec` (by the zone's midnight; a `ts` after `now` is `today`; `day_month` gives `22 Dec`). The diary lines ("Your day" and
  "Already here", by the owner's clock) and the `promises` signal carry it: `yesterday (22 Dec) 23:50 …`; `now` is `timeutil.clock()` (the persona's clock with the replay shift, the same as `at()` for an empty `ts`); an entry without a time is `today`. A line of the reply in that form (`<day> hh:mm <who>: …`, who — `you`/`them` or a diary chat label, `CHAT_LABEL_PRIVATE`/`CHAT_LABEL_GROUP` in `app/text.py`; or an "Already here" line `<dated day> hh:mm …`) or a bare dated day label (`yesterday (22 Dec)`, `Mon 21 Dec`) is service text: `drop_meta` drops it (`DAY_LABEL_LINE` in `app/turn2.py`, built from `timeutil.MONTHS` and `WEEKDAYS`). `drop_meta` also drops a line in the form of the engine's own notes (`OWN_NOTE_LINE`): a thought label (`the other person:`, `you feel:`, `you want:`, `NOTE_LABELS`) or a time fact as `timeline.lines` writes it (`F1: today's first message…`, heads in `TIME_FACT_HEADS`, `app/text.py`); "F1: yesterday our team won" stays. A reply left empty by this is a silent turn, `silent` with `why=empty` (§15).
- The output filter `no_time_mark` (an ordinary filter, not a safety one: a mark in the text is ugly, not a leak) cuts
  everything the template's regular expression matches, writes `suppressed what=time_mark`; if the filter itself fails,
  the reply goes as it is and `_hook` writes `hook_error`.
- After `/new` the history is empty, the facts are the same: they follow `messages`, not the session.

**Not done.** The dialogue question "who wrote first today?" on two bench scenes (threshold: 5 of 6 answers right) —
needs a paid run; the facts function itself: 8 of 8 fixed histories (`tests/data/timeline/`, invented).

---

## 8. Memory

Status: *not done*.

**As is.** About twenty stores, each with its own writer: `MEMORY.md` (rewritten whole by a model at night), the diary
(a model every two minutes), people notes, summaries, humour, closeness, grudges, ideas, state keys. Each turn gets
`MEMORY.md` whole, humour, other chats' diary, session history; the rest arrives by a matching word or if she calls
search, which she almost never does. A fact has no source, date or person; old and new are never reconciled.
Hygiene, `/forget` and the memory lock (`core/core/forget.py`, `core/life/housekeeping.py`, `memlock`) exist.

**Target.**
- **One module, two operations:** `recall(person, place, topic)` → lines for the turn; `remember(ops)` with
  `ADD / UPDATE / SUPERSEDE / NOOP`. The turn never reads memory files directly.
- **A fact is one row:** text, kind, person, place, visibility (private / group / public, a "shareable" mark — §9;
  secret things are not written to memory at all — §14), date, source message id, writer, tier, "valid until" (for
  superseding). The list of kinds and tiers is set at step 6 together with the table. Tiers decay; "suddenly
  remembered" picks from lower tiers. `MEMORY.md` is an export for reading and hand-editing.
- **Into the turn:** before think, code fetches the facts about the person (always, a few lines); think names a
  topic to recall; code fetches it for say.
- **Semantic search** (by closeness of meaning, not by matching words) is added only if a measurement shows that word
  search often finds nothing.
- Person and place as keys (§16) come with this module; the boundary between chats (§9) rests on the "place" field.

---

## 9. The boundary between chats

Status: *partial*.

**As is.** A foreign chat is any chat whose id is not the owner's private one: every other person and every group, also
a group the owner is in. It is decided by the chat id (`Ctx.is_foreign_chat`), not by the tier: background tasks and
`ctx.send` carry the owner's tier into other chats. In a foreign chat the prompt is built only from what is explicitly
allowed (decision 39):
- **Persona files** — only from `guest/` inside each persona layer (`Persona.guest()`, `ctx.persona`). The ordinary
  `SOUL.md`, `USER.md`, `MEMORY.md`, rules and facts are not read. The exception is `words.md` (recognition, never in
  a prompt); reply samples for others are `guest/реплики.md`. Phrases of `persona.json` are not used there either. No `guest/SOUL.md` —
  name, age, city and vibe from the settings and one warning in the log.
- **Hooks** at `notes`, `signals`, `system` run only with `guest=True`. The list is pinned by
  `test_exactly_these_hooks_are_open_to_foreign_chats`. Being busy, asleep or in a mood is told without the reason.
- **The notebook** (`core/people/notes.py`) shows a foreign chat only the lines written from it: code puts
  `[chat <id>]` at the end of such a line. The file itself is always read and written whole.
- **A private chat stays private for a group**: a group turn knows with whom she also talks privately, not what was said
  (`core/chat/crosschat.py`); a quarrel counts only where it happened; a meme somebody sent her privately is not shown
  or sent elsewhere; her lines on a screenshot are quoted only in the chat they came from.
- A background task that writes to another chat takes the persona of that chat: `ctx.persona_for(chat_id)`.
- **Voice, memes, stickers, gifs on request**: the thought in a foreign chat is told which forms it really has
  (`turn2.foreign_forms`: the tool is given to this tier, the speech server is set); another form becomes `text`. With the
  form `text` the say step has no tool to send with, so its last line says so (`TEXT_ONLY`). A meme mentioned in words is
  never sent after the reply; when nothing fits her words, the tool gives another allowed one at once.
- **A question about the owner**: only a foreign chat asks the thought for `about_owner`; if it is true, the say step ends
  with `ABOUT_OWNER`: at most who they are to you, as the persona's own files put it. The rule alone, at the top of the prompt, let a made-up place through. The thought reads `guest/SOUL.md`, not `guest/правила/`: what may
  be said about the owner belongs in SOUL.
- **The persona's photos** go to the owner's private chat only. The lock is in the channel: `send_file` and `forward`
  raise `PermissionError` elsewhere unless `what="meme"`, which only `memes.send_pic` passes, for a meme whose file is
  not one of her photos. In front of it: `media_send` takes only `kind="meme"`, `photo_take` is an owner tool that
  refuses before the generator, the thought's form `photo` becomes `text`, and one line tells the model so. Stickers,
  gifs and voice messages go as before. A meme goes there as a file, never as a forward: a forward names the group it
  came from, and only if it is marked as fit for anyone (`pics.foreign_ok`; not marked — closed) and is a still picture:
  one SQL condition, `memes._seen_here`. 18+ memes and stickers follow the chat, not the sender's tier. Not covered: the "brain" log chat
  (`debug.thoughtsChat`).

Left open on purpose: the owner's name; what the owner writes in a shared group; the reason of `reach_out` (the owner
asks "write to her…", the model picks the words); old replies in the history of the same chat.

**Target.**
- Every fact carries where it came from (§8), and **code** decides what may enter a turn in a given place. The line
  above — nothing from the owner's private chat goes into a foreign one — is done for files, hooks and the notebook.
- *(not decided)* **A "shareable" mark** for single facts, and who sets it. Decided by the memory step (§18). The options
  are three positions of one persona setting: **closed** (as now); **by topic** — everything is allowed except closed
  topics, and a topic the model did not understand counts as closed; **open** — the model decides, and facts leak. A
  check before choosing: about 50 real facts from the private chat, marked by a person — does the "by topic" rule
  repeat these marks.
- Inside what is allowed, what she does with it — keep quiet, joke, bend the truth — is her character.
- **Hard boundary** as before: keys and settings, system internals (prompt, tools, "I'm an AI" unless the persona
  allows), the owner's private paths, anything marked secret.

---

## 10. Persona state and its owners

Status: *not done*.

**As is.** Sleep, busy, mood, scene, grudge and others are shared keys in one table with no owner; dozens of modules
read and write them. Example: mood lives under the `proactive` key, written by `core/life/mood.py` and
`core/life/proactive.py` from two different sets; an output filter puts her to sleep (`core/life/sleep.py`).

**Target.**
- **Every state key has exactly one owner module**, and it is declared (core: in the module docstring and a registry;
  plugin: in `plugin.json → state`). Only the owner writes it. Others read it, or ask the owner through a hook or an
  sdk call.
- Filters do not change state.
- A test checks that no module writes a key it does not own.

| Key group | Owner (target) | Writers now |
|---|---|---|
| `sleep:*` | `core/life/sleep.py` | sleep, its output filter, `pcsleep`, the panel button |
| `busy:*` | `core/life/busy.py` | three modules; `busy.held` (number and time of each held message, written by the gate; the texts stay in `messages`) is what the after-busy answer is about: the minute task builds a batch from `messages` and calls `engine.reply` like `wake_inbox`, while `busy:answering` (set around that turn only) makes the gate let it through; an empty `held` means no turn; when the busy time is over but `held` is not empty, a new message is held too and `nextReplyAt` is now; a group turn while the private chat is held moves `nextReplyAt` to now; during that turn the output filter `busy_cut_quote` keeps only quotes of batch messages (`busy:answering_ids`), a quote of anything else is cut and the text goes out; `busy_set` keeps `held` only while `pending` is set — `held` without `pending` is already answered and is dropped |
| mood (now under `proactive`) | `core/life/mood.py`, own key | `mood.py`, `proactive.py` |
| scene | `core/chat/scene.py` | four modules |
| grudge | `plugins/attitude` | `attitude`, nightly jobs, housekeeping |
| initiative marks | the initiative decider (§11) | each initiator |

---

## 11. Initiative

Status: *partial*.

**As is.** More than fifteen parts may write first (`proactive.py`, `reach_out.py`, `nudge.py`, `back_later.py`, …),
each with its own timer, dice and limits; the shared gate `can_initiate` (`core/life/state.py`) and `initiate_block`
answer "may I", not "is it worth it".

**Target.** **Occasions → one decision.** Sources only raise occasions ("silent 3 h", "morning", "recalled something
old", "funny moment in the group", "promised to write"). One decider module, every few minutes, picks at most one
occasion and runs it through think, where mood and grudges are visible: write, tease, or stay silent. The decider is
in core, next to the shared gate (`core/life/`; working name `initiative.py`), step 7. A new kind of initiative = a new
source, not a new timer. The shared "may I" gate stays: one decision replaces the separate timers, it is not added to
them. Every decision, including "silent" and why, goes to the decision log (§15).

**What is left to plugins.** Only the decider decides and sends — there is one for the whole engine. The `proactive`
and `social` plugins are **sets**: they have no code of their own, they turn on core modules that today decide and send
by themselves. These modules become sources of standard occasions ("silent N hours", "morning", "gone quiet") and of
the persona's first lines, and the set stays a switch. Plugin disabled — its occasions are gone; occasions of other
plugins (a promise, a reminder) work. Any plugin declares its occasions in the contract (§12). First, mood moves from
under the `proactive` key to its own key (§10) — otherwise disabling the set touches mood.

---

## 12. Plugin contract

Status: *partial*.

**As is.** A plugin is a folder with `plugin.json` and code, its own persona layer, settings with defaults, on/off at
runtime; disabled → hooks and jobs are skipped (tested). A hook at `notes`, `signals` or `system` stays silent in a
foreign chat unless it is declared with `guest=True` (§9). Through `ctx` it reaches the engine, the db with raw queries
(10 places in plugins), the channel, all life state. Sixteen hook points. An error in a hook of the turn (`incoming`,
`gate`, `flags`, `signals`, `notes`, `system`, `outgoing`, `turn_done`, and `joined`, `control`) is caught by one
function, `_hook` (`app/engine.py`), and written as a `hook_error` event; a failed safety hook (`safety=True`, only
`gate` and `outgoing`) stops the turn or the reply, any other counts as returning nothing. The hooks `status`, `menu`,
`menu_persona`, `panel`, `reach_weight`, `initiate_block` are called outside the turn and are not wrapped yet. Hooks run
in sequence under the chat lock with no timeout. Several plugins read the message text with their own patterns
(`promises`, `attitude` and shalyn42k's personal plugins).

**Target — a plugin:**

| | |
|---|---|
| **declares** in `plugin.json` | intents it handles and their handlers; what counts as done (§6), hooks; tools with access; jobs; state keys it owns (§10); occasion sources (§11); settings with defaults |
| **receives** | facts, thought fields (its intents with args), the person and place; the message text **as data** — to store or quote, never to interpret |
| **writes** | only its own state keys and `data/plugins/<name>/`; memory only through `remember()`; messages only through `ctx.say/send` |
| **on error** | the engine catches the exception per hook, writes `hook_error` (chat, point, module, function) and continues the turn as if the hook returned nothing; a hook over a time limit is skipped the same way |
| **is tested by** | a contract test run for every plugin: disabled → no trace; error in each hook → the turn still answers; writes only declared keys; no raw db access; declared intents appear in the think prompt only when the plugin is enabled |

- **Core declares the same as a plugin** — its intent kinds, what counts as "done" for them, occasions and state keys —
  but in the module code, at import, as `@hook` and `@tool` do today (`app/skills.py`). The declaration format is set
  at step 5.
- The contract is written **together with moving intents into the thought** (§18, step 5): moving intents without it
  leaves plugins reading the text.
- A plugin may need the text verbatim (a note to the system, the trainer, the editor): allowed, as data.
- Breaking renames in the plugin API are done in the same step, to break the API once.

---

## 13. Prompts and models

Status: *partial*.

- **Engine text for the model is in English**, with no grammatical gender, no character, no emojis or names.
  *(mostly done; leftovers: Russian enum values in the think prompt, `plugins/learning`.)*
- **Engine prompts live in files** (`app/prompts/*.md`, `plugins/<x>/prompts/*.md`). *(not done: strings in
  `turn2.py` and elsewhere; 46† notes hooks and 15† signals hooks (10† in core, 5† in plugins) can add to a prompt; the
  same fact is often written twice, as a note for v1 and a signal for v2.)*
- **Model profiles** `models/<name>.json` for temperature, reasoning, limits, quirks. *(not done)*
- **Structured output instead of regex parsing** wherever the model returns data. *(partial: the thought only.)*
- **Eval on 2–3 different models** (cheap fast, mid, another vendor) on a demo persona. A prompt change is accepted only
  if no model got worse. *(partial: `tools/eval/` exists and runs one model, a stub or the settings' own; several models in one run — not done; the bench with real data lives in the private repo.)*
- **Output filter registry.** Every filter that patches model output is registered: what it catches, which model,
  date and a test example. The number of filters should go down. *(partial: 5 rows registered, about 24† filters
  exist and the number grows.)*

  | Filter | What it catches | Example | Test |
  |---|---|---|---|
  | `no_thinking`: THINK_STRONG | a reasoning label ("final answer", "let me reconsider") — one is enough | `Финальный ответ: «вот так»` | `test_model_thinking_never_reaches_him` |
  | `no_thinking`: THINK_WEAK | 3+ different weak signs of the model talking to itself, incl. about the number of its messages (2026-12-20) | `Это 4-е сообщение. В пределах трёх? … объединю. Может:` | `test_reasoning_about_message_count_never_reaches_him` |
  | `no_thinking`: INSTR_* | a list of instructions to itself instead of a reply | `И не пиши ничего лишнего. И не ставь точку.` | `test_instruction_garbage_never_reaches_him` |
  | `no_time_mark` | a pause mark from the history that the model copied into its reply (§7); not a safety filter | `ну ⟪pause 3 h · 14:05⟫ привет` | `test_mark_never_reaches_the_text` |
  | `no_parrot` (order 65) | the first bubble repeats his words (a short one, all words from his last message by word start; one word without `?` — only the very same word; with `?` — by word start, as before). Not an echo: an answer to his question (his last message ends in `?`, the first bubble does not) and a one-word other form of his root (`напомню` to `напомни`) | `хочу больше` → `Больше значит\n\n…` | `test_parrot_first_bubble_dropped`, `test_parrot_keeps_an_answer_to_his_question`, `test_parrot_one_word_of_another_form_is_an_answer` |
  | `cap_length` (order 999, only with `lengthAfterHooks`) | more reply lines than the thought's `length` + reserve, counted on what goes out (« / » too) | `*a*\n*b*\nраз\nдва\nтри` at allowance 2 | `test_with_key_slash_bubbles_are_counted` |

- **Service messages are not her voice.** A plugin's service text to the owner («передала системе») goes in a form
  the persona never imitates and never as part of her reply; a tool call that arrives as text never reaches the chat.
  *(not done: on the bench she imitates service lines, and raw `[[tool: …]]` tags reached the chat.)*

---

## 14. Security

Status: *done, except §9*.

- **Rights in code**: `@tool(access="owner" | "trusted" | "guest" | "group")`; data access checks inside the tool. The
  thought, the form of reply or a request in text give no rights.
- **Foreign text is data.** Messages from guests, posts, comments, forwards, captions, vault files, other personas'
  messages enter the prompt as the other person's text. A service turn whose prompt carries others' text runs with
  `foreign=True`: only `group`-level tools (+ named `extra_tools`), enforced in `run_tool`. Joins count only when the
  owner or a trusted person added the account, or it joined by the owner's link.
- **Persona files are data too.** `persona.json` sets only character keys; access, addresses and limits come only from
  `settings.json`. Persona files are read only inside their layer.
- **Writes only to `paths.state`** via `persona_file(ctx, rel)`. The persona folder and everything in git are
  read-only. Service files are hidden from file tools.
- **Dangerous actions** (delete, mass moves, acting outside the owner's chat) — with backup, limits and the owner's
  confirmation or an explicit autonomy setting.
- No free `exec`, network or foreign keys for the model.
- **A failed safety filter means the reply is not sent** (decision 37). An error in an output filter marked as a
  safety filter stops the reply and writes an event to the log; any other failed hook counts as returning nothing.
  Which hooks are safety hooks is marked on the hook itself (`safety=True`): the output filters `no_tool_markup`,
  `no_thinking`, `no_notes`, `no_leak` and the gates `ignored`, `rate_limit`, `ping_pong`, `group_gate`; a failed
  safety gate stops the turn silently.
- Secrets only in `.env`. **Real names, ids and facts about real people never go to git.**

**Red zone** — before the change a short spec with risks is written; the change itself comes with a detailed
explanation, a diff review by shalyn42k and a security question: host/runtime, the turn, config, plugin loader,
`app/sdk.py`, channels, file tools, memory visibility, access and sessions, autonomy, limits and budget, anything
acting on behalf of the persona outside the owner's chat.

---

## 15. Quality and the decision log

Status: *partial* — the log fields are written (below); the numbers still run on a stub model and on fixed scenes, not yet on the bench with a live model.

**Numbers that code counts** are taken before and after every change to how a turn works. A change is accepted only if
no number gets worse beyond its noise; a result under the threshold is reported as "under the threshold", not
"better". Taste — how she sounds — is checked by shalyn42k on live chats. The definitions of "echo" and "sounds like
AI" are requirements for the persona; their place is in the persona files, not in this document.

| Number | How | Threshold |
|---|---|---|
| **Requests heard** | shalyn42k's real phrases with the expected intent (a set of 315 lines exists) run through the understanding step | share heard; no new false positives |
| **Said, not done** | from the decision log (§6) on the bench and live; counted today as "the thought chose `form=photo` and no `media_sent` in that turn" (new turn only) | share per intent kind |
| **Turn not dropped** | from the decision log: turns that ended in a parse error, timeout or plugin error with no reply | zero on the bench |
| **No fact leaked between chats** | a bench check: facts from the owner's private chat planted, group and guest turns scanned for them | zero |

- Numbers are taken on a **bench**, never on the live one. Bench runs that call paid models need shalyn42k's consent
  and a stated budget.
- A bench where a model plays the other person is good for code numbers, not for taste.
- **Where the number scripts live.** The scripts are in the public repo (`tools/eval/`, step 1), with a demo persona
  and fixed inputs, so any user can take the numbers. A run on the data of shalyn42k's live persona uses the same
  command from the private repo, where the bench with a copy of his data lives. Run it with
  `python -m tools.eval --out <dir>`: a stub model (`--dry`, the default, no keys, no network) or `--live --budget USD`
  with the models of `--settings`; `--persona`, `--settings` and `--intents` point at your own data. It measures the new
  turn (v2) on demo settings: from `--settings` the sections `persona`, `owner`, `people`, `chat`, `paths` and
  `personas` are dropped and replaced (the others, such as `models` and `providers`, are kept), `chat.turn` is forced to `v2`. So a persona that runs v1 is not
  measured as it runs. It writes
  `eval.json` and `eval.md` and exits non-zero if a turn was dropped. Scenes and phrases are fixed in
  `tools/eval/data/`. The `--dry` numbers prove that the turn is not dropped and that the counting works; they say
  nothing about quality (the "heard" and "leaks" values there are "needs a model").
  **What the guard of a paid run sees.** `--live --budget` wraps every provider of the run, so each call counts: the
  first one, the redo without reasoning, the links of the fallback chain, the failed ones. The cost of a call is the
  provider's `cost`, else its tokens at the prices given by `--price-in/-out/-cached/-cache-write` (there are no
  built-in prices); the kind of provider decides how tokens read (OpenAI-compatible: cached tokens are a part of the
  prompt; Anthropic: `input_tokens`, cache read and cache write are separate). A kind of token with no price stops the run
  before the next call (`stopped: "no_cost"`, exit 5). An answer with no `usage` or a failure that may have been billed
  (timeout, drop, 5xx, any status outside the refusals) is estimated at the dearest call so far and counted
  (`spend.unaccounted`; a stop over 3 calls and 5 %); a refusal that bills nothing (400, 401, 403, 404, 413, 422, 429) is
  `spend.rejected` (stop over 5 and half the calls). The SDK's own repeat is switched off for the run and done by the
  guard, which counts each attempt. The budget is checked before a call (spent + the dearest call so far); the total may
  pass it by one call, and a stop on the budget is exit 0. The guard reads only numbers, a status and the kind of provider,
  never the text of an answer or an error. Not seen: photo generation (its own HTTP) — `--live` with `photogen` on is
  refused (exit 4) without `--allow-photogen`; the live journal of a turn is not changed by this.
  A turn of a scene that raises is dropped (event `turn_crash`, class only), a crash in the "heard" step is `heard_dropped`;
  over `--max-dropped` (0.2, from 10 turns on) the run stops with real numbers (`stopped: "dropped"`, exit 3). Exit codes:
  0, 1 dropped turns, 3, 4, 5 (2 is argparse), the highest of 5 > 4 > 3 > 1 > 0 wins.
  The demo persona's own gallery is empty, so the run always seeds each repeat's temp base with a few invented photos
  (`tools/eval/data/gallery.json`, stub files in the temp folder), also with your own `--persona`: otherwise the dice
  allow "text only" and "requests heard" would measure nothing. With your own persona that number is taken on this
  invented gallery, not on yours.
- **Numbers of single steps.** Besides the four main ones, a step may measure its own; code counts each:

  | Number | How | Step |
  |---|---|---|
  | doc mismatches | the claims test fails or not | 2 |
  | layer exceptions | length of the exception list in `tests/test_architecture.py` | 2, 10 |
  | "who started" | share of right answers on fixed histories | 3 |
  | "tool as text" | share of turns where a tool call came as text, from the log | 4 |
  | number of output filters | rows of the filter registry (§13) | 8 |
  | shared state | shared-state errors over a day of two personas on the bench | 9 |
  | a week with no rollback | days in a row with no return to the previous build | 11 |

- **Blind pair comparison** — when choosing between two turns or builds (§4). The same real messages from live chats
  run on the bench through both variants; shalyn42k sees pairs of replies without labels and picks the better one.
  At least 50 pairs; a win is at least 70% for one variant; less — the new variant is not accepted.
- **A model judge votes alongside and does not decide until it has passed a check against the person.** It gets the
  same pairs, and its votes are compared with shalyn42k's. If it matched him at or above a threshold written down
  before the check (40 pairs of 50), it votes instead of him in the next comparison. If not, it stays for reference.
  The judge does not give a "good / so-so / bad" rating to a single reply (§19).
- **The limit of the blind comparison: a pair is one reply, not a conversation.** A real message runs through both
  turns one at a time: the person's next lines answered the live reply. Echo and "two AIs talking" that show only over
  several turns are not caught this way — shalyn42k sees them in live chats. Pairs are collected by a separate bench
  mode (history from a db snapshot); every comparison is a paid run, with shalyn42k's consent and a stated amount.
- **The decision log** (`events`) records per turn: the thought fields, tools called and **their result or error**,
  **media sent from the gallery or as a meme**, **why she stayed silent**, filters that fired, think and say usage, model timeouts, hook
  errors. A parse error is written as `thought_parse_error` / `thought_field_error` (0.5.5, below).
- **What she saw, what she decided, what she did**: the log keeps the input of the thought — what went into its
  context — next to the thought and the actions, so whoever checks a turn sees the thought and what it was formed
  from. Written now (v2 turn: `app/turn2.py`; shared code: `app/engine.py`):
  - `thought_field_error`: `chat`, `field`, `error` (class name) — one field of the thought did not parse, it got its default (§4).
  - `thought_parse_error`: `chat`, `error` (class name) — the thought's JSON did not parse at all, the thought is empty (§4); a model error is `llm_error`, not this.
  - `thought_bad_fact`: `chat`, `fact` — the thought named a time line (`F9`, or `F1` in a group) that this turn does not have; it is dropped.
  - `think_input`: `chat`, `signals`, `context` (the "Context" block, cut by `chat.v2.thinkContextChars`), `history`
    (how many chat messages went in), `batch` (ids of the incoming), `occasion` (a turn with no incoming, first 300
    characters), `system_hash` (sha1 of the system part: the make-up of the prompt without a copy of SOUL / IDENTITY).
    The chat text is not stored: it is in `messages`, restored by `batch` and `history`. Kept like `brain`:
    `debug.thinkInputDb` (default on) and `debug.thinkInputDays` (7), cleaned in `core/debug/thoughts.py`; "forget a
    period" erases it from the start of the window to the present in every chat (a snapshot made after the window can
    carry its lines), with the `brain` events; the plan of what is erased is one function, `forget_plan`
    (`core/core/forget_plan.py`), used for the confirmation and for the erasing. Thoughts (`thought`) are erased only inside
    the window and in the chosen chat; after the window they go by their term: the same job cleans the event `thought`
    only when `debug.thoughtDays` is set; not set — kept forever. Copies in the Telegram brain chat are not erased.
  - `tool`: `ok` and `out_len` only; the text of a tool's answer is written for no tool (it holds memory and other
    people's words). A tool that raises writes `tool_error` (name, error class) and the model gets "Tool failed" without the text of the exception (the catch moved into `run_tool`).
  - `length_cut` (only with `behavior.voice.lengthAfterHooks`): one per v2 turn that had a length limit and reached `deliver` (a turn put off by `rethink` writes none): `chat`, `length`, `allow`, `skipped` (`scene` — the cut was off by `capInScene: false`; then `hook` is false), `hook` (true — `cap_length` ran; false — no: an empty reply or an earlier filter dropped the text), `lines_raw`, `actions_raw` (the raw reply after `drop_meta`), `lines_in`, `lines_out`, `actions_out` (when the hook ran), `sent` (bubbles that went out). Kept `debug.thinkInputDays` days like `think_input`; "forget a period" erases it as any chat event in the window. When the hook cuts it also writes `suppressed` with `what=over_length`.
  - `media_sent`: `media` (the attachment kind, one of `MEDIA_KINDS`) and `id`. Written only by `core/chat/gallery.py`
    and `core/chat/memes.py`, where the channel took the file or the forward of a meme; a meme that is a `.gif` goes out
    as `animation` and writes it too. A sticker, a voice message, a GIF sent outside the meme path (`core/chat/gifs.py`)
    and a forward by `forward.py` write nothing, so "said, not done" does not see them.
  - `silent`: the turn ended with no reply; `why` is `thought_silence`, `gate` (with `gate` and `reason`), `filtered`
    (the output filter ate it, also the redo; if the redo call itself fails — `error`), `hook_error` (a safety hook failed: a gate or an output
    filter with `safety=True`), `empty` (the model returned nothing or NO_REPLY and no tool answered) or `error`.
    A reply put off (`unsaid` with nothing sent, `carry`) writes `silent` with `why=deferred` and `by` = `unsaid` or `carry`; a `rethink` writes none (the turn is thought again). Counting by turns, several `deferred` in one turn count once.
  - `usage` with `think=true` (the think step's tokens); `llm_error` with `timeout` (true when every model of the
    chain gave up waiting).

  The "brain" post of a turn (`core/debug/thoughts.py`, `turn_report`) shows the same things to whoever reads the
  chat: a v2 turn shows its thought fields (a `🧠` block of the non-empty ones, every field whole, no cut;
  "the think step failed" when `usage_think` is missing) and the cost of both steps (`📊 thought | say | thought + say`;
  the sum only when both have a price, and it is not a "total": a redo or a dropped attempt is not in it). A post
  longer than one message (3990 characters) goes out as several messages in the order of its sections, cut only
  between lines (a field longer than a message is cut at a word); the header is in the first, "(continued i/n)" opens
  the next ones, the usage line is in the last; at most 5 messages, then a note with the number of characters left out
  (`python -m tools.brain` shows all). A message is measured in UTF-16 units like Telegram does; a message Telegram refuses is logged and sent once more (after `retry_after`, at most 30 s), and the next messages go on. The `brain` event is one record with the whole text. A v1 turn posts as before in layout.
  Nothing in the post is cut by a display limit: the incoming message (was 400), the occasion (400), the diary line
  (80), what vision saw (160), a tool's arguments, text and result (100 / 120 / 60 / 140), the error (300) go whole;
  only a post over 5 messages ends with the note above. The notes for the model follow the same rule: a meme (id,
  description or text, joke) in "allowed this time" and the photo description in the hint come whole (were 160 / 70 /
  60 / 80), up to one guard limit `chat.v2.noteItemChars` (default 2000; longer is cut with "…"); this holds for the
  v1 hint as well, it takes the same functions (`on_topic_me`, `on_topic_meme` in `core/chat/notes.py`). The other
  input limits (history 400, "you just wrote" 80, the summary, promises, `thinkContextChars`) are unchanged.
  No new recipient; `app/` is not touched.

  `tools/eval` counts "said, not done" by `media_sent` and "silent without a reason" by `silent`. Separate numbers:
  `deferred`, `deferred_undelivered` (a put-off reply after which no reply went out in that chat to the end of the run),
  `tool_error`, and `hook_error`. "Turn not dropped": a turn with no reply is dropped when it has an error event
  (`llm_error`, `hook_error`, `send_error`) or a `silent` with `why` `error` / `hook_error`, and has no real reason for
  silence (`thought_silence`, `gate`, `filtered`, `empty`). `error`, `hook_error` and `deferred` are not reasons: an
  error beats a put-off (`llm_error` + `deferred` is dropped), while a gate that chose silence before a later failure
  is not dropped. `empty` is a reason only when the turn has no error event: with a chain of fallback models, a first
  model that failed and a second that returned nothing must not pass as a chosen silence. A `silent` whose `why` is
  unknown (or missing) counts as silence without a reason; a test checks that every `why` the code writes is in
  exactly one list.
  - `llm_error` keeps the full text of the provider's error (`error`), unlike `llm_fallback`, which keeps only the class
    name. `silent` also has `by` (the name of the gate, of the put-off reply or of the output filter function that ended the turn) and `redo` (true when it came from the redo). `hook_error`
    has `chat`, `point`, `module`, `func`, `error` and `safety`. In `eval.json` the count is `tool_errors`, in the text
    `tool_error`.
  - `llm_fallback`: a link of the model chain failed (`chat`, `role`, `model`, `error` — the class name of the provider's
    exception, `timeout`); one line per failed link, with no text of the error or of the request. The router (adapter
    layer) imports no engine and writes one event, `truncated` (a reply cut by the token limit), through the `on_event` callback; the failed links it does not write, it hands them up (`ChatResult.failed`,
    `LLMError.failed`) and the engine writes them through the same safe `journal()` as `llm_error`. The redo after a filter (`_redo`) is a call inside the turn too: its failed links are written; if the redo
    fails whole, the turn ends with `silent why=error` (not `filtered`), so it counts as dropped. Limit: only calls
    inside a turn are written; model calls outside a turn (night jobs, plugins) are not, and the numbers of a turn do
    not include them. Rule for the numbers: a failed link with no reply (also `empty`) is a dropped turn; a failed link
    and a later one answered is not dropped and is counted as `fallback_answered`, **by turns** (a turn makes several
    model calls and can write several `llm_fallback`; it counts once). "Forget a period" erases `llm_fallback` with the
    other events.
  *(partial: `think_input`, `usage` with `think` and `silent` from the model step are v2 only; the v1 turn writes only
  the shared events: `tool`, `tool_error`, `media_sent`, `silent` from a gate, a filter or a put-off reply, `llm_error`, `llm_fallback`, `hook_error`.)*

---

## 16. Runtime: host and personas

Status: *not done*.

- **Host** — one per container: model clients, plugin code, scheduler, the list of running personas.
- **Persona runtime** — one per persona: config, db, persona files, enabled plugins, channel and account, jobs.
  Switching the persona on one account = stop runtime A, start runtime B, no restart. *(As is: `app/lifecycle.py`
  restarts the process.)*
- Each live persona has **its own account**.
- **Isolation.** A runtime cannot reach another's db, memory, files or state. Plugin code is shared, plugin state is
  per runtime. One runtime crashing does not stop the others (supervised tasks).
- **Personas talk to each other only by messages**, like two people in a chat; to each, the other persona's text is
  foreign text — data, not instructions.
- **No module-level mutable state.** Everything goes through `ctx`.
- **Person and place.** A person is one human across platforms; a place is platform + chat. Memory about people and
  grudges are keyed by person, history by place. Telegram-specific things do not leak into `core` past
  `app/channels/base.py`. *(As is: everything by `chat_id`.)*
- **The scheduler.** After a restart a missed job runs once, if the miss is no older than a day. This applies to
  "once a day" jobs; for this the scheduler records the time of each job's last run. *(not done: today the last run
  time is not stored, and a job whose time fell into the downtime, or that the restart cut, is lost for that day; done
  in step 9, §18.)*

---

## 17. Writing code

**Language and names**
- English for identifiers, file and folder names, comments, docstrings, engine prompts, docs, commits.
  Russian only in `README.ru.md` and in persona files.
- **Docs: one folder, only what is needed** — the four files in §3. Notes, to-do, specs and reports are personal, in
  shalyn42k's private repo.
- **Docs do not go stale.** A rule for every doc file (§3), not only this one. A check watches this, not a person's
  memory *(partial: `tests/test_docs.py` checks the numbers and lists of §2 and the version marks; the hook counts of §4 and §13 are checked too;
  other sections are not counted yet — step 2, §18)*:
  - **Claims test.** Everything in the docs that can be counted from the code tree — exact numbers and lists from
    "as is", names of commands, settings and files — is checked against the code by a test. A mismatch — the test
    fails and names the file and section. Measurements on the live install ("2 in 7", "about 70 places") are not
    touched by the test: they carry a date and a source.
  - **One commit.** A change that alters what the docs describe goes together with the doc change (§20).
  - **Every release, including a patch** (0.5.1, 0.5.2, …): all docs are reread and updated. Each file carries a mark
    of the version it was checked on; a release does not pass while any mark lags behind the project version. An urgent
    fix (security, does not start, data loss) goes out at once; the version marks catch up by the next release.
- **Latin only in paths and keys.** *(partial: Cyrillic persona paths and section keys remain.)*

**Python**
- Python 3.12, asyncio, `from __future__ import annotations`. No blocking network or heavy work on the event loop.
- Module docstring: what the module does, which settings it reads (with defaults), which state keys it owns, how it
  differs from its neighbours. Comments explain *why*.
- Settings only via `ctx.cfg` / `plugin_cfg(ctx, name)` with a default. State only through the owner of the key (§10).
- Logging: `logging.getLogger("<module>")`; decisions, dice and errors — `events` in the db (§15).
- Lines ≤ 120. Files ≤ ~500 lines. Lint: ruff.
- New dependency — only with shalyn42k's consent.

**Dependencies, builds, releases** — *partial: no `pyproject.toml` / `uv.lock` yet.*
- `pyproject.toml` + `uv.lock`; Docker installs strictly from the lock; each release publishes a version-tagged image.
- Versions `MAJOR.MINOR.PATCH` in `app/__init__.py`; every version has a `CHANGELOG.md` entry and a tag. A published
  tag is never moved, published history is never rewritten.
- **Hotfix** = fixes only: one commit on `main` with the fix, its test and a `CHANGELOG` line. Small → no version bump
  ("after release"); one users must know about → PATCH version and tag.
- Urgent (security, fails to start, data loss) — out at once. Not urgent — batched into the next hotfix.
- Development on `dev` in the public repo (CI on every push); `main` changes only by a release (merge `dev` → `main`
  + tag) or a hotfix (a commit on `main`, then merged into `dev`). Both branches hold the same tree — no exclude list.
- Weekly dependency update PRs (Dependabot) into `dev`, minor and patch updates grouped, checked by CI; they reach `main` with a release.

**Tests**
- New logic → new test; a bug fix → a test that failed before. `pytest -q` green before "done". No network, no keys.
- Whole engine: `make()` in `tests/test_engine.py`.
- Every plugin: the contract test (§12). Every owner tool: "a guest cannot call it".
- **Tests at the joints**, which are missing now: hook order; two jobs at once; a restart in the night window; one
  owner per state key; a model answer the parser does not expect.
- **Architecture test** (*partial*): imports by the layer table — `tests/test_architecture.py`; file size and
  module-level mutable state — `tests/test_docs.py`. *Not done:* no character or gender in engine text; no new word
  list for meaning outside the allowed kinds (§5); the real-name stop-list.

---

## 18. Work order

**This is not a plan with dates.** The order is being rebuilt piece by piece, by shalyn42k's word; 0.5.4 holds
steps 1–3 (shalyn42k, 21.12); a patch ships every 2–3 days.

The directions (§19) and that the measure comes first (§15, decision 23) are decided. The order and numbering below
come from the dependency review. **A step starts when there is a code number for it**; taste is checked by shalyn42k
on live chats. Each step is its own change series with tests first; the live persona gets a whole patch, by shalyn42k's
word (an important step may go out on its own); each step's number is taken on the bench before the release. Every
step names: what is in it, the test written before the code, what is deleted (with a test that the deleted path is
gone: no caller, no setting, no prompt text), the number that shows it worked.

| # | Step | In it | Test before code | Deleted | Checked by |
|---|---|---|---|---|---|
| 1 | **Measure** (§15) | code numbers of §15: requests-heard set wired to a command; "said, not done", "turn not dropped" from the log; the leak check; missing log fields incl. the input of the thought (§15) | each number's script on fixed inputs; log fields, incl. thought input, present after a bench turn | — | every number of §15 runs on the bench with one command *(status: partial — the log fields of §15 are written (thought input, tool `ok`/`out_len`, sent media, reason for silence, think usage, timeouts: six); `tools/eval/` runs "turn not dropped" ("silent without a reason" by the `silent` event), "said, not done" (by `media_sent`), "requests heard" (only "photo") and the leak check on fixed scenes with a stub model, in CI; not done: more intents, the bench moved to this command.)* |
| 2 | **Layer test and docs test** | `tests/test_architecture.py` with the exception list of §2; docs claims test: numbers and lists from "as is" checked against the code; a version mark in every doc file (§17) | the tests themselves; they must fail on a planted import and on a planted number mismatch | — | exceptions only shrink; docs do not diverge from the code *(status: done in the tree, 22.12 — `tests/test_architecture.py` with 25 layer exceptions (§2) and `tests/test_docs.py`; both fail on a planted import and on a planted number, tested on a temporary copy. Claims outside §2 are counted only for the hook numbers of §4 and §13; the rest is not done.)* |
| 3 | **Time and who started** (§7) | facts for both steps; marks on gaps | "a mark never reaches the text"; "who started" on fixed histories | the v1-only time note path, for v2 | "who started" right on fixed histories; owner complaint gone *(status: done in the tree, 22.12 — `core/chat/timeline.py`; the function is right on 8 of 8 fixed histories (before: no function, 0 of 8); not done: the dialogue question on two bench scenes (5 of 6 needed) and the owner's word after the release; the own time formatting of `perception` is removed, the `status` note stays for v1.)* |
| 4 | **Safe parsing, check step, base tools** (§4, §6) | parsers never raise; check step; base tool set; `_tools` by form removed | parser on garbage input (incl. `"#29"`); decided photo, no photo → one redo; tool-as-text share on the bench | field `answer`; tools-by-form narrowing; `need` / `tools_more` once base tools cover them | "said, not done" down; tool-as-text not up |
| 4a | **New turn by default** (decision 36) | after step 4 (safe parsing, the check step, base tools — the known v2 breakages are fixed), the default of `chat.turn` in `DEFAULTS` (`app/config.py`) becomes `v2`; before v1 is removed | a new config without `chat.turn` runs v2 | — | demo personas run on v2 on the bench with no turn errors |
| 5 | **Intents into think + plugin contract** (§5, §12) | intent kinds declared by core and plugins; cheap pre-turn call for sleep/busy; an interview per plugin (decision 33); contract and its test for every plugin, personal plugins under the same contract; plugin errors caught | each moved intent on the real-phrase set; contract test per plugin | each word list replaced by an intent, in the same change | requests heard up, no new false positives; plugin error no longer drops a turn |
| 6 | **Memory as facts, boundary between chats** (§8, §9) | facts table, `recall`/`remember`, person and place, export of `MEMORY.md`, code-held boundary | a private fact never enters a group turn; supersede keeps one current fact | stores folded into the facts table, one by one | `recall` finds the planted fact on the bench; no private leak on the bench |
| 7 | **One decision on initiative, state owners** (§11, §10) | occasion sources; one decider through think; state key owners and their test | one occasion at a time; no write to a key one does not own | per-source timers | the decision log shows one decider; owner complaints on "writes first while offended" gone |
| 8 | **Prompts in files, model profiles, filter registry** | as §13; character words from code into persona files (§1) | prompt files load; filters each have a test | filters the eval shows are not needed | number of filters down |
| 9 | **Host and runtimes; packaging** | §16; `pyproject.toml` + `uv.lock` | two personas in one process do not share state | process restart on persona switch | two personas run a day on the bench with no shared-state error; the image builds from the lock |
| 10 | **Optional core into plugins** | modules a persona can live without | disabled → no trace, per moved module | the core-knows-plugin-by-name exceptions of §2 | exceptions list shorter |
| 11 | **shalyn42k's persona on the public engine + `data/`** | persona and personal plugins from `data/` | his run starts from the public tree only | the private copy of engine pieces | live persona runs a week with no rollback |

The old turn (v1) is removed when the three conditions of §4 are met.

---

## 19. Decisions and why

Before "simplifying" any of these, read why. Decisions are grouped by topic. The number is the order in which a
decision was taken, so inside a topic the numbers are not consecutive and have gaps: rules that have no separate reason
are not repeated here — they stand in their sections.

### Product and repos

| # | Decision | Why |
|---|---|---|
| 1 | **Product for others.** Plugin API and persona format are versioned; a breaking change needs a migration note | the engine is used not only by its author |
| 2 | **Two repos, not two branches.** Public: code, tests, docs, `CLAUDE.md`. Private: notes, to-do, debug tools | — |
| 3 | **Public repo starts with a clean history** | old commits contain names and personal tuning |
| 13 | **No gender module:** engine text is written without gender | otherwise it would have to be rewritten later |
| 17 | **Avatar in the persona folder; the gallery in `data/<id>/gallery/`** | — |

### The turn

| # | Decision | Why |
| --- | --- | --- |
| 5 | **One turn pipeline, as a chain of steps** | two pipelines double every feature |
| 19 | **Two model calls, split by meaning; code checks decided–said–done** (§4, §6) | before, the decider had no memory and the speaker had no reactions; narrowing tools by a guess of think broke photos |
| 20 | **Only the thought understands a message** (§5) | word lists miss about half of real requests, and every new phrasing needs a new list |
| 22 | **Both steps get time and "who started"** (§7) | she confused who started the conversation and made up the time, because the history came without times |
| 26 | **New code only for the new turn** (§4) | supporting both turns is double work; the live persona already runs on the new one |
| 29 | **The old turn is removed on three conditions at once:** numbers no worse, a blind comparison of 70 to 30, a week with no rollback (§4) | each one alone was misleading: numbers do not see taste; a blind rating already put the new turn higher while live it was worse; a week with no rollback does not catch a rare breakage. A 70 to 30 margin so that the win is clear, not noise |
| 34 | **"Numbers no worse" is counted on the numbers common to both turns** (§4) | the old turn has no thought: "requests heard" and "decided" cannot be counted for it, and adding log fields to the old turn is forbidden by decision 26 |
| 36 | **The new turn becomes the default after step 4, before the old one is removed** (§18, step 4a) | new code is written only for the new turn; while the old one is the default, demo personas and new users live on a turn that gets nothing new. Not before step 4: until then new users would get the known v2 breakages (`"#29"`, "promised and did not send") |
| 39 | **"Who wrote first" is released as it is; answer accuracy after a pause is set aside** (§7) | measured on the bench (revision-2 measure: three blind readings, three fields per answer, majority; disputed 0–1 per scene): the thought picks the right fact in 18–24 of 24, the answer is wrong (of 24) — today's first 0 and 1, after a pause 10 and 1, "just now" 10, no question 0. Tried on 23.12: one call instead of two steps (10 and 10), no pause marks in say's history (6 and 12), the chosen fact as a ready answer (worse in "just now"), the whole turn in English (7 and 17) — none moved the answer by more than the noise of a repeated scene (about 3). On the live chat such questions are rare. The cause is shared by every variant, so it waits for a change of the turn itself, not another note. Also known: a digest not marked `relay` counts as her first message of the day (§7) |

### Memory and the boundary between chats

| # | Decision | Why |
|---|---|---|
| 7 | **Memory behind two operations** | turn and memory can be reworked independently |
| 8 | **Person and place** — two separate fields in every record | retrofitting `chat_id` keys later would touch every table |
| 9 | **Character decides what to keep quiet about; code guards secrets and the boundary between chats** (§9) | privacy of a line must not depend on one field of a model answer |
| 21 | **Memory is a facts table, and code feeds it into the turn** (§8) | about twenty stores, written by appending and retelling: an error removed from one stays in two others. She almost never calls search herself |
| 31 | **Memory is built after steps 3–5** (§18) | the facts table needs intents to know what to remember |
| 32 | **Semantic search only by measurement** (§8) | first we count how often word search finds nothing; few misses — it is not needed |
| 38 | **The private chat is not closed off from groups until the memory step** (§9) — *replaced by 39* | better to see what she let slip and what triggered it, and fix the cause, than to close it with a blunt rule and not see it. The hard boundary — keys, secrets, private paths — always holds |
| 39 | **A foreign chat gets only what is explicitly allowed** (§9): `guest/` files and hooks with `guest=True` | personal things about the owner reached strangers by many paths at once; a list of closed paths is never complete, and a new file or hook would be open until somebody notices. Here the mistake by default is to say too little. The price — a second, shorter set of persona files |

### Initiative, plugins, scheduler

| # | Decision | Why |
|---|---|---|
| 10 | **Initiative = occasions → one decision** (§11) | there were more than fifteen initiators, each with its own timer |
| 24 | **Plugin contract** (§12) | plugins got all state and raw db access; an error in a gate silently dropped the turn |
| 28 | **Initiative plugins stay, but thin** (§11) | when and how often to write first is the persona's behaviour, not the engine's: core holds no character, and a quiet helper is made by disabling one plugin |
| 30 | **The scheduler catches up what was missed:** after a restart a missed job runs once, if the miss is no older than a day (§16) | otherwise a night restart silently eats the persona's night work |
| 33 | **The interview per plugin happens inside step 5,** not as separate work beforehand (§18) | the plugin contract and moving its intents are written together; an interview done beforehand will be stale by step 5 |

### Quality and work order

| # | Decision | Why |
|---|---|---|
| 18 | **A fix follows the cause in the design, not the symptom.** A breakage is traced to the decision that produces it, and that decision is changed, with a test. No new word lists for meaning | patch on patch: each fixes one case and leaves the cause |
| 23 | **Before every change to the design — numbers that code counts.** A model judge does not give a "good / bad" rating; when choosing between two turns it votes on pairs alongside the person and does not decide until it has passed a check against him (§15) | without a measure every choice is a feeling. Three tries to tune a judge to a person's ratings stayed under the threshold: on live chats the judge lacks the context the person has. Picking the better of two is easier than giving a rating, and the person's pairs check the judge itself along the way |
| 25 | **A task waits for the step it rests on** | done earlier, it lands on the old design and is redone later; a separate argument "is this a feature or the foundation" is not needed |
| 27 | **Docs do not go stale** (§17) | new code is written from a stale document — this is worse than no document. A person should not have to remind: a test catches a mismatch with the code, and docs are checked at every release, including a patch |
| 35 | **An urgent fix goes out at once; version marks catch up by the next release** (§17) | security and data loss do not wait for rereading all the docs; the check is not lost, it moves to the next release |
| 37 | **A failed safety filter stops the reply; any other failed hook counts as returning nothing** (§14) | a leak filter that fails open would let out what it was meant to hold back; silence shows in the log and gets fixed, a leak cannot be taken back. Other hooks must not drop the whole turn |

Decisions 18 and 23–38 were taken on 2026-12-21, 39 — on 2026-12-25, the rest earlier. A dash in the "Why" column — the reason is not
written down.

---

## 20. Checklist before calling work done

Go in order. An item applies from the step (§18) that introduces the check it needs; before that it is skipped with
the note "step N not done yet".

**Design**

1. Layers and imports per §2; a plugin imports only `app.sdk`; no new exceptions.
2. No new word list for meaning (§5); a removed list went together with its intent and the number.
3. Every promised action is covered by the check (§6).
4. State is written only by its owner (§10); facts only through memory (§8).
5. No character, gender, emojis or explicit words in engine text (§1, §13).
6. Rights in `@tool(access=…)`; foreign text never becomes an instruction (§14).
7. Settings have defaults and are documented; character numbers are in `persona.json`.

**Checks**

8. Tests added, including the joint the change touches; `pytest -q` and ruff green.
9. If the change alters the turn — code numbers taken before and after (§15).

**Docs and hand-off**

10. Docs updated in the same commit (§17):
    - this document — if a layer, hook, sdk name, persona format, decision or status changed;
    - `docs/setup.md` — if a user-facing setting, file or command changed;
    - README — if the list of capabilities changed;
    - before a release, including a patch, all docs reread.
11. The change description for shalyn42k says: what changed and where, how to check it, what was not verified live.
