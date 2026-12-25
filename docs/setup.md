# YPE-G setup guide

*Checked against version 0.5.4.*

One guide for running YPE-G, building your own persona and writing a plugin. Start with the
[README](README.md) for installation; come here for details.

- [Models](#models)
- [Updating](#updating)
- [Running without Docker](#running-without-docker)
- [Your persona](#your-persona): files, `persona.json`, questionnaire
- [`settings.json`](#settingsjson)
- [Plugins](#plugins): what is included, writing your own

File and section names inside a persona folder are still in Russian (`правила/`, `факты/`, `реакции.md`…). They are
keys the code looks up; the text inside is in your persona's language. Latin names come in a later release.

---

## Models

`settings.json` → `models.chat` = `provider:model`; the key goes in `.env`.

| Provider | Example | Key |
|---|---|---|
| OpenRouter | `openrouter:deepseek/deepseek-v4.1-flash` | `OPENROUTER_API_KEY` |
| Anthropic (prompt caching) | `anthropic:<model>` | `ANTHROPIC_API_KEY` |
| OpenAI | `openai:<model>` | `OPENAI_API_KEY` |
| Gemini (direct) | `gemini:gemini-3.6-flash` | `GEMINI_API_KEY` |
| DeepSeek, Groq, Mistral | `deepseek:<model>`, `groq:…`, `mistral:…` | `DEEPSEEK_API_KEY` … |
| Ollama, LM Studio, llama.cpp (local) | `ollama:qwen3:8b` | none |
| any OpenAI-compatible | a `providers` section | `api_key_env` |

Roles: `chat` — the conversation, and everything the persona writes to people; `service` — background work (diary,
group decisions, nightly memory, building a persona from a chat export); `vision` — pictures; `media` — clean tasks without other people's chats (describing the persona's photos, stickers, GIFs, memes), default = `vision`, a cheap provider is fine here; `photocheck` — checking new photos (New photo), default = `vision`; `fallback` — models to
try if the main one fails. A model without tool calling: `"providers": {"ollama": {"tools": false}}`.

## Updating

Before the first start of a new version, copy the database; the code does not make this copy by itself, and a release
may add a migration. The database runs in WAL mode, so the live data is also in `ypeg.db-wal` next to `ypeg.db`: copying
only `*.db` can lose the latest changes. Either **stop the persona and copy the whole `data/<id>/` folder**, or take a
consistent copy while it runs: `sqlite3 data/<id>/ypeg.db ".backup copy.db"` (in Python, `conn.backup(other)`).
Version 0.5.4 adds one migration at the first start (`user_version` 2 → 3): `ALTER TABLE messages ADD COLUMN relay`. It only
adds a column, so the previous version still runs on such a database and ignores the column; there is no automatic way back.
The next version adds one more in the same way (3 → 4): `ALTER TABLE pics ADD COLUMN foreign_ok`. Memes collected before
it are not marked, so other people get none of them until `foreign_ok=1` is set; new ones are marked by the vision model.

## Running without Docker

`settings.example.json` has `"paths": {"data": "/data"}` — a path inside the container. Without Docker set it to
`"./data"`, install the dependencies (`pip install -r requirements.txt`, Python 3.12) and run `python -m app.main`
(`--console` to chat in the terminal).

To take four numbers (turn not dropped, requests heard, "decided photo — none sent", leaks between chats) of the new turn
(v2) on fixed scenes and demo settings: `python -m tools.eval --out <dir>`. It measures the new turn, not the turn your
persona runs now: from `--settings` the sections `persona`, `owner`, `people`, `chat`, `paths` and `personas`
are dropped and replaced (the others, such as `models` and `providers`, are kept). By default it uses a stub model, needs no keys or network and only proves that the code runs;
`--live --budget <USD>` uses the models from `--settings` and stops before the next model call once the sum is reached
(a call may end over it; the unfinished repeat is thrown away and the exit code stays 0; with no price from the provider
the cost is estimated at 1 and 4 USD per million input and output tokens). `--rep N` repeats the
whole run N times on a fresh base each time and shows the spread. It writes `eval.json` and `eval.md` to `<dir>` and
exits non-zero when a turn is dropped. It never touches your data folder or database.

A paid run (`--live`) counts every call of every provider, and the price comes from you: `--price-in`, `--price-out`,
`--price-cached`, `--price-cache-write` (USD per 1M tokens; `0` means free, as for a local model). There are no built-in
prices. A `cost` in the provider's answer wins over them. Set one price set for the whole run, by the dearest model of the
roles and fallbacks. If an answer has a kind of token you gave no price for (and no `cost`), the run stops before the next
call: exit code 5, `stopped: "no_cost"`. An answer with no `usage`, or a call that failed with a timeout, a drop or a
5xx, is not lost: it is paid at the dearest call so far and counted (`spend.unaccounted`; over 3 calls and 5 % the run
stops, code 5). A 4xx refusal (400, 401, 403, 404, 413, 422, 429) costs nothing and is counted as `spend.rejected`. The
run repeats a failed call itself (as many times as `retries` of the provider, default 1) and counts each attempt. The
budget is checked before each call and may be passed by one call. The spend of photo generation is not seen: `--live`
with the `photogen` plugin on is refused (code 4) unless you pass `--allow-photogen`; the voice and `debug.thoughtsChat`
of your settings are dropped from a paid run.

A turn that raises does not end the run: it counts as dropped (`turn_crash` in the log; in the "heard" step —
`heard_dropped`). When the share of dropped turns passes `--max-dropped` (0.2; `1.0` turns the stop off) after 10 turns,
the run stops with the numbers so far: `stopped: "dropped"`, code 3. Exit codes: 0 all passed (also a stop on the
budget), 1 turns were dropped, 3 stopped by the dropped share, 4 refused for `photogen`, 5 stopped, the spend is not
known (`no_cost`, `unaccounted`, `rejected`); `2` is argument errors. Several repeats (`--rep`) judge the dropped share
inside each one.

---

## Your persona

A persona is a folder: `personas/<id>/` (fictional, in git) or `data/personas/<id>/` (private, outside git). It holds
the personality, writing style, facts and `persona.json`. Everything about one particular run — the owner, people,
Telegram, models, keys — is in `settings.json`, not in the persona folder. The engine is the same for everyone: what
makes a persona unique lives in its folder, the code only holds mechanics.

Examples: `personas/max` — the full file set; `personas/mai` — two languages (`STYLE.ru.md` / `STYLE.en.md`),
real replies in `реплики.md`, scene sections in `реакции.md`; both have `guest/`. Check a folder:
`python -m tools.builder check <folder>`. The check also looks at `guest/` (below); the builder never creates that folder
itself — material from a private chat must not get there. A build from the panel does not carry over
the previous persona's `guest/` and warns when an old one is still in place or there is none.
Three ways to start: copy an example; build a draft from your own Telegram chat export (menu → 🎭 Persona →
🛠 Build from chat export, or `python -m tools.builder build <export> --who "<name>"`); or answer the
[questionnaire](#questionnaire). A persona based on a real person's messages — only with that person's consent.

### Files

```
persona.json
IDENTITY.md  SOUL.md  STYLE.md  USER.md  MEMORY.md  примеры.md
правила/   rules by situation
факты/     facts by topic
memory/    юмор.md  mood.md  life-log.md     — starting notes
```

| File | Required | What is inside | How it is used |
|---|---|---|---|
| `persona.json` | yes | id, name, time zone, city, style, behaviour (below) | merged into the config |
| `SOUL.md` | yes | who the persona is, character, how its messages look, its life, limits | always in the prompt |
| `STYLE.md` | yes | how it writes: 20–50 real-looking replies by section, bubbles split with « / »; what it never does | always in the prompt |
| `IDENTITY.md` | no | name, role, pronouns, vibe, emoji, avatar + a one-line card | always in the prompt |
| `USER.md` | no | who the owner is to the persona (no real data in git) | always in the prompt |
| `MEMORY.md` | no | long-term memory; keep its "how I keep memory" and safety sections | always in the prompt; the nightly memory writes it |
| `примеры.md` | no | phrases by situation (sections below) | editor, reactions, sleep |
| `реплики.md` | no | real replies `- they: … → me: …` by topic (`## утро`…), bubbles with « / »; any two labels | each turn: up to `persona.replicas` (10) examples of the persona's manner |
| `scenarios.md` | no | replica topics and their tags (below) | the trainer's topics; which replicas are kept for flirting and scenes |
| `words.md` | no | words the code recognises: flirt, explicit talk, scene actions, explicit photo requests | added to the plugins' templates |
| `реакции.md` | no | how the persona reacts: `## <signal>` sections | turn v2, the "think" step; a section here wins over a plugin's template |
| `STYLE.ru.md`, `STYLE.en.md` | no | manner in one language; `STYLE.md` then holds only what is common | only the chat language's file is in the prompt |
| `факты/*.md` | no | facts by topic, with `keys` | added when the topic comes up |
| `правила/*.md` | no | behaviour by situation, with `when:` | always / by words / by flag |
| `guest/` | recommended | the persona for everyone except the owner: its own `SOUL.md`, `IDENTITY.md`, `STYLE*.md`, `реакции.md`, `примеры.md`, `правила/`, `факты/` | in every chat that is not the owner's private one, groups too — **instead of** the files above |
| `memory/*.md` | no | starting notes (humour, mood, small things of the day) | read and appended by the engine |

What is always in the prompt is `persona.json → files` (default: IDENTITY, SOUL, USER, MEMORY, STYLE).

**Layers.** A file is looked up top-down: `paths.state` (the working folder, `data/<id>/` by default) → the persona
folder → `persona/` of enabled plugins. The bot writes only to `paths.state`, so the persona folder can be read-only
(compose mounts `personas/` with `:ro`). Keep `paths.state` separate from the persona folder — the bot warns at start
if they are the same. A persona file with the same path as a plugin's file overrides it.

**`guest/`** — what other people meet. In a chat with anyone but the owner, and in every group, the files above are not
read. The only exception is `words.md` (recognition, never in the prompt). `реплики.md` is not shared either: it holds
real lines from the owner's chat. Samples for others go to `guest/реплики.md`, in the same format. Write in `guest/` the same character without the
owner: who the persona is, how it talks to people, what it may say about the owner ("we are friends", no more) and the
safety rules (no passwords, addresses, other people's secrets). Without `guest/SOUL.md` other people get only the name,
age, city and vibe from `persona.json`, and the log has a warning. `builder check` warns about the missing file, applies
the usual `keys` / `when` / length rules to `guest/факты/` and `guest/правила/`, and flags a line in `guest/` that repeats
5 or more words in a row from `USER.md`, `MEMORY.md`, `факты/мы.md`, `правила/отношения.md` or the ordinary `реплики.md`
(the file and the count, without the line). Changed `SOUL.md` — check whether `guest/SOUL.md` needs
the same.

**`факты/<topic>.md`**

```
---
keys: [bike, cycling, ride]
---
- Rides every day, less in winter.
```

`keys` are words or word stems, lower case: one appears in the conversation → the file is added (up to `loreBudget`
characters, 1800 by default). A key matches from the start of a word; a key of 4+ letters may also follow a prefix.
Keys shorter than 4 letters catch too much — `builder check` warns about them. Mark uncertain facts as such in the text.

**`правила/<situation>.md`**

```
---
when: always | keys | <flag>
keys: [word, …]          # for when: keys
---
rule text
```

Engine flags: `night_or_asleep`, `group`. Several values with commas. Plugins add their own (see `flags` in
`plugin.json`).

**`примеры.md`** — sections `## <key>`, items `- …`. They are samples of manner, not lines to paste. No section →
the engine uses neutral defaults. `## зашло` / `## не так` fill themselves (Learning plugin): the engine looks at how
you answered the persona's line in your private chat — laughed (words `## laugh` in `words.md`, laughing emoji or
reaction) or picked it up → good; a bare "ok" (`## meh`) → not like that; silence counts for nothing. Thresholds:
`plugins.learning.feedback`. Other keys: `подкол` (comebacks to a joke), `мем`
(reactions to a meme), `образы` (bad → good comparisons), `прощание` (goodnight), `мат` (swear words, if any),
`сонная` (sleepy mumbling), `поторопить` (teasing while you type), `коротко` (1–3 word answers), `реакции` (emoji
reactions instead of a reply).

**`scenarios.md`** — `## <topic>` sections, optionally `! tags: flirt, scene, private`. `private` — about you two,
`scene` — explicit, used only while a scene is on. Other people never see `реплики.md`, whatever the tags: their samples
are in `guest/реплики.md`. No file of your own → the template of the
Learning plugin.

**`реакции.md`** — besides the turn's signals (flirting, explicit talk, stage, mood of the day): `## стадия 1…5`
(what a relationship stage means to the persona), `## упомянул другую девушку` (jealousy, words from
`style.jealousOf`), `## флирт первой`, `## скучала`, and scene sections `## сцена`, `## ролевая`, `## секстинг`,
`## пик`, `## после`. In the v2 turn the persona also sees how the other person writes (length, lowercase, emoji,
brackets); whether to mirror it or keep its own manner — a section of yours, e.g. `## как он пишет`; none — the persona decides.

**`words.md`** — sections `## dirty`, `## flirt`, `## scene`, `## photo_ask` (template in Relationship stages),
`## laugh`, `## meh` (template in Learning),
`## nude_ask` (New photo), `## nsfw_sticker` (Stickers). A line is `- pattern` (a case-insensitive regex). Unlike
`реакции.md`, the layers **add up**: the persona adds words to a plugin's template but cannot remove one — so writing
to the persona's files cannot switch off, for example, the explicit-sticker filter. Templates have no grammatical
gender; gendered forms go in the persona's own `words.md`. Without `## nsfw_sticker` in any layer no stickers are sent
until explicit stickers are allowed.

**Gallery** — three folders in the working folder: `галерея/всем` (ordinary ones: you, in any talk; nobody else gets her photos), `галерея/только мне` (only you, in
private), `галерея/флирт` (only you, while flirting). The persona's photos go to your private chat only — to nobody
else and into no group, whatever the folder; memes, stickers, gifs and voice messages go to others as before. See
Photos in the [README](README.md).

### `persona.json`

```json
{
  "id": "max", "title": "Макс", "description": "…", "version": "0.1.0", "engine": ">=0.3",
  "name": "Макс", "tz": "Europe/Moscow", "city": "Казань", "vibe": "calm, dry humour",
  "style": {"chat": {"splitWords": 10}},
  "behavior": {"sleep": {"wakeWindow": ["08:00", "09:30"]}, "voice": {"tinyReply": 0.25}},
  "plugins": {"recommended": ["eggs"], "eggs": {"items": [{"match": "cat", "replies": ["meow~"]}]}}
}
```

| Key | What |
|---|---|
| `id`, `title`, `description`, `version`, `engine` | passport; `id` = folder name, `engine` = compatible engine versions |
| `name`, `tz`, `city`, `vibe` | name, time zone, city, character in one line. There is no gender key: engine text is genderless |
| `age` | under 18 — friendship only: no flirting, the relationship stage stays at 1, no yandere mode |
| `language` | `ru` (default) or `en`: the language the persona starts a chat in; then it follows the other person |
| `files`, `loreBudget` | what is always in the prompt; how many characters of facts to add |
| `style.chat` | `splitWords`, `dropCommas`, `dropEndDot`, `capsChance`, `maxBubbles`, `lowerStart`, `emojiKeep` — splitting and punctuation (the builder suggests them from statistics) |
| `style.catchphrases`, `style.anchors` | signature jokes (at most once a day); topics the model likes to repeat (flagged after 3 times) |
| `style.gifs`, `style.replace`, `style.editor`, `style.jealousOf` | GIF taste; regex replacements; the reply editor; words that make the persona jealous |
| `style.temperature` | `{"private": 0.8, "group": 1.0}` — own model temperature per place; not set → `llm.temperature` |
| `behavior.*` | `dayPlan`, `sleep` (incl. `allowedHours`), `voice` (`tinyReply`, `mat`, `extraMessages` — how many replies over the upper bound of the thought's `length` she may send; integer 0–3, default 1; anything else is dropped with a log line and 1 applies; `lengthAfterHooks` (default false) — true: the length is cut as the last step of the outgoing filters (hook `cap_length`, order 999), on what will really go out, so « / » inside a line counts; a stage direction (a whole line in `*…*`) is not a reply, all lines are at most twice the allowance; `capInScene` (default true) — false: in an intimate scene (the thought's field `scene` = «сцена») in the owner's private chat the length is not cut at all, neither by the old way nor by the hook (the event `length_cut` then has `skipped: scene`; `chat.maxBubbles` still limits); «флирт», an unparsed thought and service turns are cut as usual. A wrong type — dropped with a log line at load, as if the key were absent), `media` (`nsfwStickers`), `flirt.initiateP`, `scene.picChance`, `reactions`, `teaseChance`, `groupWorthMin` (v2 turn: in a group nobody asked, a reply goes out only if the persona rated it at least this, 0–10; chatty — low, reserved — high; not set — no filter) |
| `voice.speakerWav` | a voice sample for TTS |
| `plugins.recommended`, `plugins.<name>` | plugins to enable when `settings.json` has no `plugins.enabled`; content for a plugin (Easter eggs, trainer settings) |

Merge order: `DEFAULTS < plugin.json → defaults < persona.json < settings.json`.

`persona.json` is character data and may come from someone else, so it only sets the keys above and the sections
`style`, `behavior`, `voice`, `memory`, `account.thirdPerson`. Access, addresses and limits — `people`, `paths`,
`providers`, `telegram`, `behavior.privatePaths` / `limits` / `join`, `voice.ttsUrl`, plugin `backends` / `who` and the
like — are ignored there with a warning in the log; set them in `settings.json`. Files listed in `files` must be inside
the persona folder.

### Questionnaire

A persona without a chat export — from answers to these questions. Answer briefly; what you skip the builder invents
in the spirit of the rest (and marks it). Then run a few scenarios (`python -m tools.builder sim`) and fix what shows
up. Answers about yourself go only into your own copy and your persona's `USER.md` — never into git.

1. **Who.** Name; age (under 18 — friendship only); where from and where it lives (city, time zone); study / work;
   its day (wake, sleep, weekends); who lives with it and is around (one trait each); looks; its room; interests;
   food; 3–7 opinions it would argue for.
2. **Character.** In 3–5 words; how it jokes and where the line is; how it gets angry and gets over it; how it shows it
   cares; dreams and fears; what it never does.
3. **How it writes.** Language; short bursts or long messages; case and punctuation; swearing; emoji and laughter;
   3–10 pet phrases; what it never writes; stickers, voice messages, photos, memes — how often.
4. **You two.** Who it is to you; how you met; does it know it is an AI (lies / admits if asked seriously / open);
   what it helps with; flirting (no / joking / for real, growing over time); jealousy; does it text first; other
   people and groups — what is allowed.
5. **About you (never in git).** How it calls you; your pronouns; your language and level; your time zone; what you
   do; what it must not know or tell others.
6. **Anything else.** Easter eggs (word → ready reply); whatever makes the persona itself.

---

## `settings.json`

The template is `settings.example.json`; the path is `YPEG_SETTINGS` (default `./settings.json`). The menu saves
changes here. Secrets (API keys, bot token, api_id/hash) — only in `.env`; the Telegram session — in `paths.state`.

| Key | What |
|---|---|
| `persona` | persona id (`PERSONA=<id>` or `--persona` win) |
| `owner` | `name`, `id` (Telegram id), `tz`, `city`; `langLevel` — your level in the chat languages (`{"en": "B2"}`) |
| `people` | `trusted / guests / groups` — `{"<id>": {"name": "…", "tz": "Europe/Warsaw"}}`; `tz` — this person's clock in their private chat (default: the persona's own clock; the owner's is never shown); `closeness` — in `trusted` / `guests`: set by hand how close the persona is with this person in their private chat (`stranger`, `acquaintance`, `pal`, `friend`; no field — counted from the messages and days; an unknown word — counted too, with a warning in the log); `open: true` — anyone may write (as a guest); `bots` — ids of bot accounts the channel cannot tell from people (userbots; the Bot API ones are dropped by the channel itself): the grudges plugin never records their words as an offence, and they do not count as someone ignoring the persona (default: none). A user-account bot without the Telegram bot flag is told from a person only by this list, which is empty by default |
| `telegram` | `mode`: `bot` (`BOT_TOKEN`) or `userbot`; `mentionRegex` for groups; `reactionAliases` — see below |
| `account` | `formerNames` — what this account was called before; `thirdPerson` — words people use about the persona in the third person (whole words; the default has only genderless ones like "bot", "ai"; add your language's pronouns in `persona.json`) |
| `models`, `providers`, `llm` | models by role, providers, limits |
| `paths` | `data`, `state` (default `<data>/<id>`), `db`, `gallery`, `vault` (a notes folder for the file tools; unset — closed), `vaultAliases`, `vaultReadOnly` (default false; true — the write tools refuse any path in the vault with a clear message, reading is unchanged; the persona's own files in `state` stay writable; the refusal tells the model to ask the owner for a task to the system — that advice makes sense only if something outside the engine, such as your own plugin, takes such tasks from the chat) |
| `backups` | `keepDays` (default 7; 0 — keep forever): the daily housekeeping (05:10) deletes copies in `<state>/backups/` older than this (age by the time in the copy's name, else by creation time; the newest copy of each kind is always kept — except a copy made after the start of a window erased by `/forget` (it may hold the erased data and goes by age like the rest); if every copy looks older the clock probably jumped and nothing is deleted). `forget-*` copies are not covered: see `forget.keepCopyHours` |
| `forget` | `keepCopyHours` (default 24): how long the copy that `/forget` makes lives; it holds the erased data. Housekeeping deletes it after this time whatever `backups.keepDays` says (also when it is 0) |
| `plugins` | `enabled` (allow-list), `paths`, per-plugin settings |
| `behavior` | `maxUnanswered` (4), `initiateGapMin` (20: minutes between any two of her own first messages in one chat — proactive, nudges, promises, complaints, group posts…), `initiatePerDay` (8: all such messages per chat per day; 0 — no limit), `flirtPhotosAnytime`, `privatePaths` (closed vault folders — set them explicitly), `reachOut`, `group`, `limits` |
| `chat` | `turn` (default `v1`; `"v2"` — the two-step turn: think, then say. `реакции.md` sections, plugin signals, `behavior.groupWorthMin`, `v2SayHistory`, `plugins.attitude.hurtSay` work only in v2; the Editor plugin works only in v1); `recoverMin` (default 30; 0 — off): after a restart she answers a private message that is younger than this and that no turn handled (one chat at a time, at most 5, one attempt per message; groups, «Saved messages», bots and channels are skipped; only channel posts that arrive after this version are marked as channels, old ones are not; `recoverWaitSec` (120) — how long it waits for a busy chat before skipping it; `recoverPauseSec` (3) — pause between recovered chats; a reply put off because the person kept typing is not marked as handled and is recovered; a message the Telegram catch-up fetches after a recovery turn started gets its own turn); human-like speed: `typingCps`, `readCps`, `typingMaxSec`, `bubblePauseSec`, `quietAfterTypingSec`, `burstDebounceSec`, `minorFollowupChars`; `typeWhileThinking` (default on: «typing…» shows while the model thinks longer than reading would take, credited to the first bubble; never in groups), `typeAheadMaxSec` (cap on that, default 12); `onePhone` (types in one chat at a time); `langAuto` (answer in the other person's language); `crossChat` (links a group and private chats); `humanDelay: false` — no pauses; `v2.noteItemChars` (default 2000): the guard limit for one meme or one photo description in the model's input ("allowed this time", the photo hint; also in v1) — they go whole, only longer text is cut with «…»; `toolKeepChars` (default 1500): a tool reply longer than this is kept in the session history as its beginning plus a cut marker (JSON stays valid JSON: `{"cut": true, "chars": N, "preview": …}`); the current turn still sees it whole; `0` — keep whole; `v2.thinkContextChars` (default 3000; v2 only): the context block of the think step (diary, notes about people, recap) is cut to this many characters; `v2.thinkHistory` (default 12; v2 only): how many last replies the think step sees; `v2SayHistory` (default 0 = off, the whole session): N > 0 — the v2 say step gets about the last N history messages (the window is moved back to the other person's message, so it can be a little larger and a tool call is never split from its result; not a whole number — the setting is ignored with a warning in the log); the think step is unchanged; `timeline.gapMin` (default 30; v2 only): a silence of this many minutes or more is a gap — the history gets a time mark ⟪pause …⟫ after it and the time fact F2 ("after the last pause … the chat was resumed by …", and "with this message" when the message being answered came after a gap) is counted from it, in a private chat only (a group sees F0 only); the mark never goes to the reply; `timeline.nightGapH` (default 4) and `timeline.nightEndH` (default 6; v2 only): the night break of the time fact F3 — the first break of this many hours or more today that began before this hour of his clock, if there were messages today before it |
| `voice.ttsUrl` | your TTS server (see Voice in the [README](README.md)) |
| `debug`, `vision` | the "brain" bot (`thoughtsChat`, `lang`, `thoughtsLevel`: `brief` / `checks` / `all`); `thinkInputDb` (default true) and `thinkInputDays` (default 7): keep the input of each thought (event `think_input`: signals, context, chat message ids, a hash of the system part) for that many days — in v2 only; the same term keeps the event `length_cut` (the measure of the length cut, see `lengthAfterHooks`); `thoughtDays` (no default): keep the thought of each turn (event `thought`) for that many days; not set or not a positive number — kept forever; `vision.selfCheck` — check at start that the vision model really sees images |
| `core.disabled` | switch off built-in modules (needs a restart) |

Owner command, private chat only: `/forget HH:MM–HH:MM [date]` (also `/забыть`; date `2026-12-20` or `20.12`, default today, window up to 12 h)
erases a period everywhere: messages, model history, events, diary, notes of that day and timed state; first it only says
what it will erase, `/forget yes` within 10 minutes does it, after a copy of the database and of the files it changes to `<state>/backups/forget-<time>/`.
What cannot be cut exactly (a day summary, notes dated by day) and backups that may still hold the window are listed, not deleted.
The confirmation counts, by kind, what the erasing will remove (`now: …`: messages, model history, events, `pic_sent`, compaction summaries, sessions, `think_input`, `brain`); `/forget yes` makes the plan again at that moment and erases it, and says "added since the confirmation: …" if new rows appeared during the wait (an error is reported only if less was erased than promised). The input of each thought (`think_input`) and the copies of the brain posts (`brain` events) are erased from the start of the window **to the present, in every chat**: a snapshot made after the window can carry its lines. Copies of messages in the Telegram brain chat are **not** erased. The turn's thoughts (`thought`) are erased only inside the window and in the chosen chat; thoughts of turns after the window may retell the erased and are erased only by their term, `debug.thoughtDays` (not set or not a positive number — kept forever). The diary, state keys and memory files of the period are erased too, but the confirmation does not count them.
The copy made by `/forget` **contains the erased data** — the reply says until when it stays (`forget.keepCopyHours`, 24 h by default);
`/forget copy` (`/забыть копию`, owner, private chat) deletes all such copies at once. Compaction summaries are erased when they retell the window: by the recorded `period`, or (older ones) by the period derived from the messages between the previous summary and this one; a summary whose period cannot be determined is not erased silently — the reply says so and `/forget summaries <id…>` (`/забыть сводки …`, owner, private chat, with a copy) erases it by hand. Also listed for you to check, not erased: files the nightly model rewrites
(`MEMORY.md`, `memory/relationship.md`, `близость.md`, `о себе.md`, `юмор.md`) if changed after the window began, and the state keys
`contacts`, `names`, `rel:absence`, `join:note`, `feedback:*` written after it. A window must be a real range: start before end, up to
12 h — otherwise nothing is touched. The newest copy of a kind (`restart-*`, `*-edit`, `*-trash`, …) is normally always kept by housekeeping, but not if it was made after the start of a window you erased — then it goes by age like any other. Database changes run in one transaction; if writing a file fails the database is rolled back and
the owner is told "half-erased" with the path of the copy.

`telegram.reactionAliases` — a map "emoji the model picks" → "emoji actually sent", e.g. `{"😏": "😈", "💀": "😭"}`.
Telegram without Premium accepts only its own list of free reactions; any other emoji is silently not set. The engine
has no built-in table: list the substitutions you need here. Keys match with or without the variation selector
(`☺` and `☺️` are the same key). Not listed — the emoji is sent as is.

---

## Plugins

A plugin is an optional capability in its own folder: switched on and off at runtime, easy to share. Built-in
behaviour every persona needs lives in `core/`. With all plugins off the persona is still itself, just simpler.
Turn them on in menu → 🧩 Plugins, without a restart; presets: 🧰 Assistant, 🙂 Friend, 🎭 Whole persona.

| Plugin | What it does |
|---|---|
| `eggs` | trigger word → ready reply, no model (`plugins.eggs.items: [{"match": "regex", "replies": […]}]`) |
| `yandere` | a special mood by the owner's password until the end of the day; flag `yandere`; manner — `## яндере` in `реакции.md` |
| `relationship` | relationship stages with the owner; detailed role-play from stage `sceneDetailFromStage` (3), private chat only; scene card and the persona's taste in `memory/близость.md` |
| `learning` | 🎙 the trainer: the persona's account plays the other person, you answer as the persona → `реплики.md`; `/так <right answer>` as a reply to its message; rates the persona's lines by your answers (`зашло / не так`); pet-phrase counts |
| `attitude` | grudges: who hurt or pleased the persona (in any chat, for long); sorts it out or complains to the owner. Settings `plugins.attitude`: `hurtSay` (1) — from this accumulated hurt (scale 0–3) the "say" step of v2 is told she is hurt by the person (kind and time, no quotes); `hurtCap` (3) — the ceiling of the accumulated hurt. A person is recognised in the owner's messages by the whole name or alias from `people` (at least 3 characters, not the first word of it); an apology counts once until the next offence |
| `promises` | "I'll send it at lunch" → remembered and kept on time, or an honest "didn't work out" |
| `free` | a menu button while the persona is busy or asleep (needs Life) |
| `ideas` | the persona's opinion of itself (`memory/о себе.md`): what it likes in itself, wants to change, what needs its consent; brings it up when the owner talks about changing it or its photos, and on its own every few days after the nightly review |
| `persona_switch` | a menu button: restart with another persona to try it (temporary) |
| `photogen` | New photo: takes a fresh photo from the chat and its `фото.md`, checks it with the vision model, saves it to the gallery. Backends: OpenRouter (default) or your own HTTP server; at most `maxPerDay` |
| `life`, `gallery`, `stickers`, `memes`, `proactive`, `social`, `work`, `editor` | sets of core modules under a switch: day and sleep, photos, stickers, memes, texting first, other people and groups, files, reply editor |

### Writing a plugin

```
plugins/myplugin/
  plugin.json        ← passport
  myplugin.py        ← modules: @tool, @hook, @every, @daily (every *.py not starting with "_")
  persona/           ← optional: persona files from the plugin (rules, templates)
```

```json
{
  "name": "myplugin", "title": "My plugin", "description": "One or two lines for the menu.", "version": "1.0.0",
  "engine": ">=0.3", "defaults": {"plugins": {"myplugin": {}}}, "requires": [], "flags": []
}
```

`name` — Latin, digits, `_`. `engine` — compatible engine versions (`app/__init__.py` → `VERSION`); a mismatch → the
plugin does not load and the menu shows why. `defaults` sit below `persona.json` and `settings.json`. `requires` —
plugins this one needs. `flags` — for persona rules (`when: <flag>`). Third-party plugins go in `data/plugins/<name>/`.

**Import only `app.sdk`** — the engine's insides can change without breaking plugins.

| Name | What |
|---|---|
| `tool(access="owner" \| "trusted" \| "guest" \| "group")` | a tool for the model; its docstring is the description |
| `hook(point, order=…, safety=False, guest=False)`, `every`, `daily` | a pipeline hook (`incoming`, `gate`, `flags`, `signals`, `outgoing`, `turn_done`, `joined`, `control`, `status`, `menu`, `menu_persona`, `panel`, `reach_weight`, `initiate_block` — `(ctx, chat, reason)` → a reason string closes the chat for her own first messages…), background jobs. A failed hook of the turn (not `status`, `menu`, `menu_persona`, `panel`, `reach_weight`, `initiate_block`) writes a `hook_error` event and counts as returning nothing; `safety=True` (only `gate` and `outgoing`) — if it fails, the turn stops or the reply is not sent; `guest=True` (only `notes`, `signals`, `system`; also `@signal`) — the hook may speak in a chat that is not the owner's private one, otherwise it is skipped there |
| `signal(order=…)` | a fact for turn v2 ("stage 3", "asleep until 9:00"); how to react is in the persona's `реакции.md` |
| `Gate` | from a `gate` hook: stop the turn and optionally reply with a ready line |
| `state`, `thoughts`, `examples`, `quoted` | persona state (sleep, busy, mood); the "brain" log; phrases from `примеры.md` |
| `plugin_cfg(ctx, name)`, `active(ctx, name)` | the plugin's settings; is another plugin on |
| `persona_file(ctx, rel)` | the only way to write a persona file (always in `paths.state`) |
| `ask(ctx, system, user, history=…)`, `await look(ctx, images, question, role=…)` | one model call without tools; ask the vision model |
| `gallery_dir`, `gallery_add`, `gallery_send`, `flirt_open` | the gallery, with the same access checks as `media_send` |
| `people_note`, `pause_chat`, `module_on`, `facts`, `button` | notes about people; pause a chat; is a core module on; facts of the turn; a menu button |
| `personas`, `home_persona`, `peek_config`, `request_restart` | other personas (read-only), restart with another one |

A turn of your own: `await ctx.say(prompt, uncapped=…, relay=…)` — the persona decides what to write. `relay=True` (the
turn retells what others wrote, not the owner or her) exists only in the new engine (0.5.4 and later; an older one
does not know the argument) and matters for the time facts of v2; see [architecture §4](architecture.md#4-the-turn)
and §7.

Read persona files with `ctx.persona.doc(rel)` / `ctx.persona.text(rel)` (layered). A chat status before an action:
`await ctx.act("typing" | "record_voice" | "upload_photo" | "choose_sticker", seconds)`. Your own menu screen: a
`menu(ctx)` hook returns a row of buttons; `panel(ctx, data)` handles their presses. Example — `plugins/eggs/`
(gate), `plugins/persona_switch/` (menu).

**Rules.** Only `app.sdk`. In turn v2 a plugin speaks only through signals, never by writing into the persona's
SOUL/STYLE/`реакции.md`. Disabled → no trace: no hooks, tools, jobs, signals or reaction templates. No network, keys
or owner data beyond what the feature needs. A third-party plugin is someone else's code — read it before installing.
