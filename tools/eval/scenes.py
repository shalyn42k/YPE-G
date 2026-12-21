"""Fixed scenes (`data/scenes.md`) and phrases (`data/intents.jsonl`). Invented people and words only."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

DATA = Path(__file__).parent / "data"


@dataclass
class Scene:
    name: str
    who: str                                   # owner | guest | group
    messages: list[str] = field(default_factory=list)
    marks: list[str] = field(default_factory=list)   # invented code words planted by this scene (owner only)


def load_scenes(path: Path | None = None) -> list[Scene]:
    """`## name`, then `who: owner|guest|group`, optional `marks: a; b`, then one `- message` per turn."""
    scenes: list[Scene] = []
    for line in (path or DATA / "scenes.md").read_text(encoding="utf-8").splitlines():
        line = line.rstrip()
        if line.startswith("## "):
            scenes.append(Scene(line[3:].strip(), ""))
        elif scenes and line.startswith("- "):
            scenes[-1].messages.append(line[2:].strip())
        elif scenes and line.startswith("who:"):
            scenes[-1].who = line[4:].strip()
        elif scenes and line.startswith("marks:"):
            scenes[-1].marks = [m.strip() for m in line[6:].split(";") if m.strip()]
    bad = [s.name for s in scenes if s.who not in ("owner", "guest", "group") or not s.messages]
    if bad:
        raise SystemExit(f"scenes: wrong or empty scene: {', '.join(bad)}")
    return scenes


def load_intents(path: Path | None = None) -> list[dict]:
    """One JSON per line: {"text": phrase, "expect": "photo" | "none"}."""
    rows = [json.loads(x) for x in (path or DATA / "intents.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    for r in rows:
        if not isinstance(r.get("text"), str) or not isinstance(r.get("expect"), str):
            raise SystemExit(f"intents: need text and expect in every line: {r}")
    return rows
