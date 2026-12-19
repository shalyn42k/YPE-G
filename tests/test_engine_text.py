"""Engine text for the model is English and genderless (docs/architecture.md §7).

Scans the string constants of `app/`, `core/` and `plugins/` the model can see: prompts, notes, signals, tool returns,
`@tool` docstrings and parameter descriptions. Not scanned: ordinary docstrings and comments, logs, `raise`, the brain
(`ctx.dice`, `thoughts.*`, `Gate(...)`, `label=`, `ctx.report[...]` — the panel translates them in `core/debug/i18n.py`),
section keys passed to `section()` (step 9 of the migration makes them Latin), regexes, the owner's tooling
(`plugins/pcsleep`, `tools/`), and `plugins/learning` for now: its trainer prompts are still Russian — translated in the
release after 0.5.2, with an eval run, since the owner trains replicas with them (docs/to-do.md).

What stays Russian on purpose is listed in ALLOW with a reason. The list may only shrink.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP = ("plugins/learning/", "plugins/pcsleep/", "core/debug/", "app/llm/", "app/channels/")

CYR = re.compile(r"[а-яё]{2,}", re.I)
LAT = re.compile(r"[a-z]{2,}", re.I)
# «…» — names and values the code looks up (folders, sections); [фото: …] and the like — media markers in the db
QUOTED = re.compile(r"«[^»]*»|\"[^\"]*\"|\[(?:фото|стикер|гифка|голосовое|видео|кружок|переслано)[^\]]*\]?")
REGEX = re.compile(r"\\[bwsdSWB]|\(\?|\[\^|\|.*\|")
PRONOUN = re.compile(r"\b(she|her|hers|herself|he|him|his|himself)\b", re.I)
BRAIN = {"dice", "decision", "roll_line", "post", "photo", "Gate", "warning", "info", "debug", "error", "exception",
         "_warn_once", "section", "items", "_how", "manner"}

# file → strings (or their beginnings) that stay Russian, and why
ALLOW: dict[str, tuple[str, ...]] = {
    # persona files written in the persona's language: the template the code creates for a new persona
    "core/chat/gallery_inbox.py": ("# Галерея",),
    "core/chat/scene.py": ("# Близость — мой вкус",),
    "core/life/journal.py": ("\n\nОбщая память всех чатов",),
    "core/life/nightly.py": (" — от владельца нет сообщений уже ", " — владелец не отвечал мне в личке ~",
                             "отношения: ", "факты/из-памяти.md"),
    "core/people/notes.py": ("# Друзья и знакомые", "# Группы"),
    "plugins/ideas/ideas.py": ("## ",),
    # section keys of реакции.md kept in a constant (Latin keys — migration step 9)
    "core/life/grudge.py": ("игнорит меня, а в группе пишет",),
    "core/life/nudge.py": ("не отвечает на мой вопрос",),
    "core/people/guests.py": ("рассказываю ему про других",),
    # brain lines built into a variable before ctx.dice / thoughts
    "core/chat/notes.py": ("яндере: своё фото", "стикер в ответ на стикер"),
    "core/life/busy.py": ("важное/просьба/дело", "после «срочно» 15 мин всё проходит"),
    "core/life/proactive.py": (" + он зашёл в сеть ", "; он игнорит, а в группе пишет"),
    "core/life/reach_out.py": ("не ответили на прошлое сообщение персоны", "сейчас идёт разговор"),
    "core/chat/vision.py": (" не прочла число на картинке",),
}


def _files() -> list[tuple[str, Path]]:
    out = []
    for top in ("app", "core", "plugins"):
        for p in sorted((ROOT / top).rglob("*.py")):
            rel = p.relative_to(ROOT).as_posix()
            if "__pycache__" not in rel and not rel.startswith(SKIP):
                out.append((rel, p))
    return out


def _strings(path: Path) -> list[tuple[int, str]]:
    """String constants the model may see (see the module docstring for what is left out)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    skip: set[int] = set()

    def drop(node) -> None:
        skip.update(id(s) for s in ast.walk(node))

    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body and \
                isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant):
            is_tool = isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
                "tool" in ast.unparse(d) for d in n.decorator_list)
            if not is_tool:
                skip.add(id(n.body[0].value))
        if isinstance(n, ast.Call):
            f = n.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
            owner = getattr(f.value, "id", "") if isinstance(f, ast.Attribute) else ""
            if name in BRAIN or owner in ("log", "thoughts"):
                drop(n)
            for k in n.keywords:
                if k.arg in ("label", "help"):
                    drop(k.value)
        if isinstance(n, ast.Raise):
            drop(n)
        if isinstance(n, ast.Assign) and any("report[" in ast.unparse(t) for t in n.targets):
            drop(n.value)
        if isinstance(n, ast.Subscript) and ast.unparse(n.value).endswith("Literal"):
            drop(n.slice)
    return [(n.lineno, n.value) for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in skip]


def _allowed(rel: str, s: str) -> bool:
    return any(s.startswith(a) for a in ALLOW.get(rel, ()))


def test_engine_text_for_the_model_is_english():
    bad = []
    for rel, p in _files():
        for line, s in _strings(p):
            body = QUOTED.sub("", s)
            cyr = len(CYR.findall(body))
            if cyr >= 3 and cyr > len(LAT.findall(body)) and not REGEX.search(s) and not _allowed(rel, s):
                bad.append(f"{rel}:{line} {s[:90]!r}")
    assert not bad, "Russian text for the model (write it in English, or add to ALLOW with a reason):\n" + "\n".join(bad)


def test_engine_text_has_no_gendered_pronouns():
    """The persona is "you", the owner is "the owner", others are "they" — no she/he in engine prose."""
    bad = []
    for rel, p in _files():
        for line, s in _strings(p):
            body = QUOTED.sub("", s)
            if len(LAT.findall(body)) >= 4 and PRONOUN.search(body) and not REGEX.search(s):
                bad.append(f"{rel}:{line} {PRONOUN.search(body).group(0)} | {s[:90]!r}")
    assert not bad, "gendered pronoun in engine text:\n" + "\n".join(bad)


SEXUAL = re.compile(r"\bсекс(?!тинг|и одежд)|\bтрах|сиськ|минет|отсос|дроч|клитор|нюд|стояк|\bкончу|писюн|\bчлен\b|"
                    r"\bхуй|\bпизд(?!ец)|\bгол(?:ая|ой|ую|еньк)|naked|horny|boobs|porn|nudes", re.I)


def test_no_sexual_vocabulary_in_python_code():
    """Откровенные слова — в words.md персоны и шаблонах плагинов, не в коде (и не в комментариях к нему).
    «секстинг» — id режима сцены, «секси одежда» — ключ раздела фото.md (латиницей — шаг 9 миграции)."""
    bad = []
    for top in ("app", "core", "plugins"):
        for p in sorted((ROOT / top).rglob("*.py")):
            rel = p.relative_to(ROOT).as_posix()
            if rel.startswith(("plugins/learning/", "plugins/pcsleep/")):
                continue
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                if m := SEXUAL.search(line):
                    bad.append(f"{rel}:{n} {m.group(0)}")
    assert not bad, bad


def test_gender_module_stays_removed():
    assert not (ROOT / "app" / "gender.py").exists()
    used = [rel for rel, p in _files() if re.search(r"app\.gender|gendered_text|\bfor_cfg\b", p.read_text(encoding="utf-8"))]
    assert not used, used


def test_allow_list_has_no_dead_entries():
    """An entry nothing matches any more is removed — the list only shrinks."""
    seen = {rel: [s for _, s in _strings(p)] for rel, p in _files() if rel in ALLOW}
    dead = [f"{rel}: {a!r}" for rel, items in ALLOW.items() for a in items
            if not any(s.startswith(a) for s in seen.get(rel, []))]
    assert not dead, dead
