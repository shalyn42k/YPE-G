"""Проверка папки персонажа и конфига: всё ли на месте (см. docs/setup.md)."""
from __future__ import annotations

import json
import re
from pathlib import Path

from app.persona import parse_fm

FLAGS = {"night_or_asleep", "yandere", "group", "voice"}
EXAMPLE_KEYS = {"подкол", "мем", "образы", "прощание", "сонная", "поторопить"}
REQUIRED = (("persona.json", 0), ("SOUL.md", 300), ("STYLE.md", 500))
OPTIONAL = ("IDENTITY.md", "USER.md", "примеры.md", "правила/", "факты/")


MIN_KEY = 4
SAME_WORDS = 5                                   # this many words in a row from the owner's files — a line in guest/ is flagged
OWNER_ONLY = ("USER.md", "MEMORY.md", "факты/мы.md", "правила/отношения.md", "реплики.md")


def short_keys(where: str, keys) -> list[str]:
    """keys ищутся с начала слова, но короткий ключ всё равно ловит чужие слова: «ел» — «ель», «мы» — «мыло».
    Короче MIN_KEY — предупреждение."""
    bad = [k for k in keys if len(k.strip()) < MIN_KEY]
    return [f"⚠️ {where}: keys too short {', '.join(f'«{k}»' for k in bad)} — they'll match other words; "
            f"use a longer stem or a phrase"] if bad else []


def facts_and_rules(root: Path, prefix: str = "") -> list[str]:
    """факты/ and правила/ of one folder; prefix is how the folder is named in the messages."""
    out: list[str] = []
    for p in sorted((root / "факты").glob("*.md")) if (root / "факты").is_dir() else []:
        d = parse_fm(p.read_text(encoding="utf-8"), p.name)
        name = f"{prefix}факты/{p.name}"
        if not d.keys:
            out.append(f"⚠️ {name}: no keys — will never be used")
        out += short_keys(name, d.keys)
        if len(d.body) > 1800:
            out.append(f"ℹ️ {name}: {len(d.body)} chars — over the budget (1800), only on-topic points get in; better split it")
    for p in sorted((root / "правила").glob("*.md")) if (root / "правила").is_dir() else []:
        d = parse_fm(p.read_text(encoding="utf-8"), p.name)
        name = f"{prefix}правила/{p.name}"
        w = d.meta.get("when", "")
        ws = {x.strip() for x in str(w).replace("|", ",").split(",") if x.strip()}
        if not w:
            out.append(f"⚠️ {name}: no when — will never be used")
        elif "keys" in ws and not d.keys:
            out.append(f"⚠️ {name}: when: keys, but keys is empty")
        for f in sorted(ws - {"always", "keys"} - set(FLAGS)):
            out.append(f"ℹ️ {name}: flag «{f}» — some plugin has to set it")
        if "keys" in ws:
            out += short_keys(name, d.keys)
    return out


def word_runs(path: Path) -> list[set[tuple]]:
    """For every line of the file — its runs of SAME_WORDS words (lower case, ё = е)."""
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        words = re.findall(r"\w+", line.lower().replace("ё", "е"))
        out.append({tuple(words[i:i + SAME_WORDS]) for i in range(len(words) - SAME_WORDS + 1)})
    return out


def check_guest(root: Path) -> list[str]:
    """guest/ — what other people read: the same rules for its files, and no lines carried over from the owner's ones.
    The line itself is never quoted: the report may be shown or pasted somewhere."""
    guest = root / "guest"
    out: list[str] = []
    if not (guest / "SOUL.md").is_file():
        out.append("⚠️ No guest/SOUL.md — other people get only name, age, city and vibe from persona.json (docs/setup.md)")
    out += facts_and_rules(guest, "guest/")
    private = {f: set().union(*word_runs(root / f)) for f in OWNER_ONLY if (root / f).is_file()}
    for p in sorted(guest.rglob("*.md")):
        lines = word_runs(p)
        for f, runs in private.items():
            n = sum(1 for line in lines if line & runs)
            if n:
                out.append(f"⚠️ {p.relative_to(root).as_posix()}: {n} line(s) repeat {SAME_WORDS}+ words in a row from "
                           f"{f} — other people would read them")
    return out


def check(folder: str, config: str | None = None) -> list[str]:
    root = Path(folder).expanduser()
    out: list[str] = []
    if not root.is_dir():
        return [f"❌ No folder {root}"]
    for f, need in REQUIRED:
        p = root / f
        if not p.exists():
            out.append(f"❌ No {f} — required")
        elif len(p.read_text(encoding="utf-8")) < need:
            out.append(f"⚠️ {f} is very short (< {need} chars)")
    for f in OPTIONAL:
        if not ((root / f).is_dir() if f.endswith("/") else (root / f).exists()):
            out.append(f"⚠️ No {f} — the persona works, but poorer (see personas/anya)")
    style = "\n".join(p.read_text(encoding="utf-8") for p in sorted(root.glob("STYLE*.md")))   # STYLE.md + STYLE.<язык>.md
    if style and len(re.findall(r"^\s*[-•]", style, re.M)) < 15:
        out.append("⚠️ Few example lines in STYLE.md (and STYLE.<lang>.md) — needs 20–50 lines «- …»")
    out += facts_and_rules(root)
    out += check_guest(root)
    ex = root / "примеры.md"
    if ex.exists():
        have = {m.lower() for m in re.findall(r"^##\s*(\S+)", ex.read_text(encoding="utf-8"), re.M)}
        miss = EXAMPLE_KEYS - have
        if miss:
            out.append(f"ℹ️ примеры.md: no sections {', '.join(sorted(miss))} — neutral ones will be used")
    if config and Path(config).exists():
        c = json.loads(Path(config).read_text(encoding="utf-8"))
        for k in ("persona.name", "persona.tz", "owner.name", "owner.id", "owner.tz"):
            v = c
            for part in k.split("."):
                v = v.get(part) if isinstance(v, dict) else None
            if not v:
                out.append(f"❌ {k} is missing in the config")
    return out
