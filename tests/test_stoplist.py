"""Real names never reach personas/ (docs/architecture.md §14, §17): a local stop-list, kept outside git, against every
persona file. The list: one name per line, `#` starts a comment; path from YPEG_STOPLIST, default
~/.config/ypeg/stoplist.txt. No list — the test is skipped (CI and other machines have none)."""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LIST = Path(os.environ.get("YPEG_STOPLIST") or Path.home() / ".config" / "ypeg" / "stoplist.txt")


def stop_words(text: str) -> list[str]:
    return [w for w in (line.split("#", 1)[0].strip() for line in text.splitlines()) if w]


def hits(words: list[str], root: Path) -> list[str]:
    """`file: word` for every stop-word met as a word start (Аня → Аню, Анька), case-insensitive."""
    if not words:
        return []
    rx = re.compile(r"(?<![\w])(" + "|".join(re.escape(w) for w in words) + r")", re.I)
    out = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.suffix in (".md", ".json", ".txt"):
            for m in rx.finditer(p.read_text(encoding="utf-8", errors="ignore")):
                out.append(f"{p.relative_to(root)}: {m.group(1)}")
    return out


def test_stoplist_matches_word_starts_only(tmp_path):
    (tmp_path / "a.md").write_text("Анька пришла; станя — не имя\n", encoding="utf-8")
    assert stop_words("# real\nАн\n\nСаня  # friend\n") == ["Ан", "Саня"]
    assert hits(["Ан", "Саня"], tmp_path) == ["a.md: Ан"]


@pytest.mark.skipif(not LIST.is_file(), reason="no local stop-list")
def test_personas_have_no_real_names():
    found = hits(stop_words(LIST.read_text(encoding="utf-8")), ROOT / "personas")
    assert not found, "real names in personas/:\n" + "\n".join(found[:50])
