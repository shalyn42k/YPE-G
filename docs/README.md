# YPE-G

**English** | [Русский](README.ru.md)

*Checked against version 0.5.4.*

A Telegram character that texts like a real person: its own personality, writing style, memory and a day outside the chat.
Works with any model, cloud or local.

Version 0.5.4, early: it runs every day with a live persona, but the plugin API and the persona format may still
change — breaking changes are marked in the [changelog](../CHANGELOG.md).

<!-- ![A chat with the character in Telegram](../assets/preview.png) -->

## What the character can do

- Texts like a human: short messages, its own slang, stickers, GIFs and memes
- Waits until you finish your thought and answers all your messages at once
- Lives its own day: sleeps, gets busy, has a day plan and a mood
- Texts first if you go quiet; remembers its promises and keeps them on time
- Remembers you and your conversations, keeps notes about people
- Understands pictures and memes, sends its own photos when they fit
- Takes a new photo when asked ("send a selfie"), checks that it came out right, and adds it to the gallery
- Answers in your language: starts in its own, then follows the language you write in
- Talks in groups the same way as in private chats; warms up to new people gradually
- Has an opinion of itself and can take offence
- Controlled from a menu in Telegram

## Installation

You need Docker. No GPU: the model runs through an API.

```bash
git clone https://github.com/shalyn42k/YPE-G && cd YPE-G
cp settings.example.json settings.json
cp env.example .env
mkdir data            # memory and state; create it yourself, or Docker makes it owned by root
```

In `settings.json`:
- `owner.id` — **your Telegram ID** (ask @userinfobot, or just text the character: the log will show your id). Without
  it the character won't answer: by default it only talks to the owner and the people listed in `people`.
- `owner.tz` — your time zone (e.g. `Europe/Berlin`): the character's day, sleep and reminders run on it.
- `persona` — who to run: `mai` (default) or `max`.
- `models.chat` — the model (DeepSeek via OpenRouter by default). All providers: [setup guide → Models](setup.md#models).

In `.env`: the model key (e.g. `OPENROUTER_API_KEY`) and Telegram access, one of two:
- **chat bot** (`telegram.mode: "bot"`, as in the template): `BOT_TOKEN` from @BotFather. The simplest option.
- **userbot** (`telegram.mode: "userbot"`) — a separate real account: shows "typing", searches GIFs and stickers, changes
  its avatar. Telegram may ban an account run by a program, so use one you don't mind losing, not your own.
  Needs `TG_API_ID`/`TG_API_HASH` from my.telegram.org and a one-time login:
  ```bash
  docker compose run --rm ypeg python -m tools.tg_login send-code +<number>
  docker compose run --rm ypeg python -m tools.tg_login sign-in <code> [2FA password]
  ```

Start and watch the logs:

```bash
docker compose up -d
docker compose logs -f
```

Text the character in Telegram. Menu: `/menu` in the chat with the bot (in userbot mode — in a separate "brain" bot, `THOUGHTS_BOT_TOKEN`).

Try it without Telegram: `docker compose run --rm ypeg python -m app.main --console`.

One container — one persona.

## Personas

Two fictional ones are included:
- **mAI** — the main one: 20, from Kyiv, studies graphic design in Kraków, ginger cat, drums. Texts in English.
- **Макс** (Max) — a simple Russian-speaking example, handy to start your own from.

Your own persona is a folder `data/personas/<id>/`: personality, writing style, facts, rules. Copy an example,
build a draft from your own chat export (menu → 🎭 Persona → 🛠 Build from chat export) or answer the
[questionnaire](setup.md#questionnaire). Format: [setup guide → Your persona](setup.md#your-persona).
A persona based on a real person's messages — only with that person's consent.

Persona photos are not in the repository; you add your own gallery (see Photos below).

## Plugins

Turned on and off in menu → 🧩 Plugins. Sets: 🧰 Assistant, 🙂 Friend, 🎭 Whole persona.
With all plugins off the persona is still itself, just simpler.

- 🌙 **Life** — sleep, busy time, day plan, mood; 🔓 **Free now** — wake the persona up or clear busy time
- ✍️ **Writes first**, 👥 **Sociable** — texts you, other people and groups unprompted
- 🖼 **Gallery**, 📸 **New photo**, 🎭 **Stickers & GIFs**, 😂 **Memes & humor**
- 💞 **Relationship stages**, 💢 **Grudges**, 🤞 **Promises**, 💭 **Own ideas** — relationship, grudges and the persona's opinion of itself
- 🎙 **Learning** — fine-tuning the persona's voice: rating its lines by how you answer them, and "/так" with the right answer (reply to its message)
- ✏️ **Editor** — a second pass over the reply before sending (turn v1)
- 🧰 **Work** — your files and notes
- 🔪 **Yandere mode**, 🥚 **Easter eggs**, 🎭 **Switch persona**

Your own plugin: [setup guide → Plugins](setup.md#plugins).

## Photos

The persona's photos live in its working folder, `data/<persona id>/галерея/`, in three subfolders — the folder decides who
is which. Her photos go **only to your private chat**; other people and groups (also a group you are in) get memes,
not photos.
- `всем` ("everyone") — any time in your private chat;
- `только мне` ("only me") — the same today;
- `флирт` ("flirt") — only to you, and only while you two are flirting.

Drop a picture in — within a minute the persona describes it in the first person (a `.md` note next to the file; edit
it to correct the description) and sends it when it fits. The file name is a hint ("cat on the laptop.jpg"). Delete it — it's gone;
move it — access changes. Formats: jpg, png, webp, mp4/mov/webm.

📸 **New photo** lets the persona take a fresh one. When you ask, or nothing in the gallery fits, it decides what is in
the frame from the chat, generates it, checks it with the vision model (same face, hands, nobody extra in the frame),
re-takes a bad shot, saves it to the gallery and sends it. To use it:
1. Turn on 🖼 Gallery and 📸 New photo in the menu.
2. Put some photos of the persona in the gallery and list 2–4 of them under `## образцы` ("samples") in
   `data/<persona id>/фото.md`, one per line: `- всем/selfie.jpg`. These samples keep the face the same from shot to shot; without them each
   photo shows a different person. The plugin's template is `plugins/photogen/persona/фото.md` — copy it there and set
   the style and rules.
3. The generator. By default it is an image model on OpenRouter with the same `OPENROUTER_API_KEY`
   (`x-ai/grok-imagine-image-2.0`, paid per image). Or your own image server (e.g. a local model on your GPU) that takes
   `POST {"prompt": "...", "refs": [<base64 jpeg>, …]}` and returns the image bytes; set `plugins.photogen.backends` to
   `[{"type": "http", "url": "http://<host>:<port>/gen"}]`.

New photos are taken only for you, in your private chat; at most 10 a day (`maxPerDay`), ordinary
photos only (`levels: ["plain"]`). All the settings are in the plugin's card in the menu.

## Voice

Optional. `VOICE=1` and `MEM_LIMIT=1536m` in `.env`, then `docker compose up -d --build` — the persona understands
voice messages and video notes.

For the persona to record voice messages itself, set `voice.ttsUrl` in `settings.json` to your own TTS server. The server
is not included. It must accept `POST {"text": "...", "mood": "...", "speaker_wav"?: "..."}` and return the audio
as OGG/Opus (Telegram's voice message format). `mood` is one of eight Russian words: нейтрально (neutral), весело (cheerful),
возбуждённо (excited), раздражённо (annoyed), устало (tired), сонно (sleepy), грустно (sad), нежно (tender). Without `ttsUrl` it simply texts.

## Which model to use

`deepseek/deepseek-v4.1-flash` (default): cheap, and expensive models don't make the persona noticeably more alive. Likeness
depends mostly on the persona and the engine. To compare models on your own persona, use `replay` (below).

## Commands

```
python -m app.main --console [--persona <id>]              chat in the terminal
python -m tools.builder check <persona folder>              check a persona
python -m tools.builder build <export> --who "<name>"       persona draft from a Telegram export
python -m tools.builder replay <export> --who "<name>"      how close the bot is to the real person (judge 1–5)
python -m tools.builder sim                                 run the persona through test scenarios (judge 1–5)
python -m tools.builder manner <persona folder>             writing-style numbers → a section of its STYLE.md
python -m tools.eval --out <dir>                            quality numbers of the new turn on demo settings (stub model, no keys; setup.md)
```

In Docker: `docker compose run --rm ypeg …`.

In the chat (owner, private): `/menu` — the menu; `/new` — a new session; `/restart` — a new session and clean memory (with a copy); `/forget HH:MM–HH:MM [date]` — erase a period ([setup guide](setup.md#settingsjson)); `/так <right answer>` as a reply — teach the persona (Learning).

## Documentation

- [setup.md](setup.md) — the one guide: models, running without Docker, building a persona, `settings.json`, plugins
  and writing your own.
- [architecture.md](architecture.md) — how the engine is built and the rules for its code.
- [CHANGELOG.md](../CHANGELOG.md) — what changed in each version (in Russian).

## Development

```
app/        engine: turn, memory, plugin loader, config, channels (Telegram, console), model clients
core/       behaviour every persona needs: chat, people, life, work, control panel
plugins/    optional capabilities, one folder each; they import only app.sdk
personas/   the two demo personas
tools/      Telegram login, the persona builder and the quality measure (`tools.eval`)
tests/      pytest, no network and no keys
docs/       this file, setup.md, architecture.md
```

Tests and lint, the same as CI (Python 3.12):

```bash
pip install -r requirements-dev.txt ruff
pytest -q -p no:cacheprovider && ruff check --select F,B007 core app tests tools
```

Rules for changes are in [architecture.md](architecture.md); `CLAUDE.md` gives them to Claude Code. New logic comes
with a test; no real names or data about real people in the repository.

## License

[MIT](../LICENSE).

---

P.S. LLMs were used in developing this project.
