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


def short_keys(where: str, keys) -> list[str]:
    """keys ищутся с начала слова, но короткий ключ всё равно ловит чужие слова: «ел» — «ель», «мы» — «мыло».
    Короче MIN_KEY — предупреждение."""
    bad = [k for k in keys if len(k.strip()) < MIN_KEY]
    return [f"⚠️ {where}: keys too short {', '.join(f'«{k}»' for k in bad)} — they'll match other words; "
            f"use a longer stem or a phrase"] if bad else []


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
    for p in sorted((root / "факты").glob("*.md")) if (root / "факты").is_dir() else []:
        d = parse_fm(p.read_text(encoding="utf-8"), p.name)
        if not d.keys:
            out.append(f"⚠️ факты/{p.name}: no keys — will never be used")
        out += short_keys(f"факты/{p.name}", d.keys)
        if len(d.body) > 1800:
            out.append(f"ℹ️ факты/{p.name}: {len(d.body)} chars — over the budget (1800), only on-topic points get in; better split it")
    for p in sorted((root / "правила").glob("*.md")) if (root / "правила").is_dir() else []:
        d = parse_fm(p.read_text(encoding="utf-8"), p.name)
        w = d.meta.get("when", "")
        ws = {x.strip() for x in str(w).replace("|", ",").split(",") if x.strip()}
        if not w:
            out.append(f"⚠️ правила/{p.name}: no when — will never be used")
        elif "keys" in ws and not d.keys:
            out.append(f"⚠️ правила/{p.name}: when: keys, but keys is empty")
        for f in sorted(ws - {"always", "keys"} - set(FLAGS)):
            out.append(f"ℹ️ правила/{p.name}: flag «{f}» — some plugin has to set it")
        if "keys" in ws:
            out += short_keys(f"правила/{p.name}", d.keys)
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
