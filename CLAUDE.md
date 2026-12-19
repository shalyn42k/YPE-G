# Working on YPE-G

The rules for this project — architecture, layers, where new things go, the turn, memory, prompts, security, how to
write code and tests — are in `docs/architecture.md` (imported at the end of this file). It wins over anything below.

## Before you change code

Say in a few lines: where the change lives (`file:line`), what similar code already exists, and the trade-off you
picked. For the **red zone** — `app/engine.py`, `app/config.py`, `app/plugins.py`, `app/sdk.py`, `app/lifecycle.py`,
`app/channels/`, file tools (`core/work/files.py`), access and sessions, autonomy, limits and budget, anything that
acts on behalf of the persona outside the owner's chat — also say what breaks or leaks if the code is wrong, and
whether someone else's text (a message, post, comment) could make the persona do something.

## Check

Before "done" and before a commit — tests and lint, the same as CI (`.github/workflows/tests.yml`):

```bash
pip install -r requirements-dev.txt ruff
pytest -q -p no:cacheprovider && ruff check --select F,B007 core app tests tools
```

Without a local Python 3.12 — the same in Docker:

```bash
docker run --rm -e PYTHONDONTWRITEBYTECODE=1 -v "$PWD":/src:ro -w /src python:3.12-slim sh -c \
  'pip install -q --root-user-action=ignore -r requirements-dev.txt ruff && python -m pytest -q -p no:cacheprovider \
  && ruff check --no-cache --select F,B007 core app tests tools'
```

## The main rules

- New logic → a new test; a bug fix → a test that failed before. `pytest -q` green before "done".
- **Code does not know the character.** Everything about *who* the persona is lives in her files: numbers in
  `persona.json`, manner and reactions in text files. No tone words, emojis, names or phrases of a persona in engine
  text.
- Plugins import only `app.sdk` from the engine.
- Personas share no files: database, working folder, gallery, session — each in `data/<id>/`.
- Real names, ids and facts about real people never go to git — tests and examples use invented ones.

@docs/architecture.md
