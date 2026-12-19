"""Плагин «отношения»: стадии отношений с владельцем (memory/relationship.md: заготовка в persona/ плагина, рабочая копия — в paths.state).

Файл: frontmatter stage (1–5), stage_name, stage_since, points, other_guy, … и журнал событий; правила перехода и
триггеры — в самом файле (персона читает их ночью). Что делает плагин:
- в стабильную часть промпта — текущая стадия и что она значит (меняется раз в сутки);
- ночная память (core/life/nightly.py) ведёт журнал и очки, только когда плагин включён;
- «пишет первой» (proactive) скучает и флиртует по стадии; без плагина — как на стадии 1.
"""
from __future__ import annotations

from app.sdk import hook
from app.sdk import state as S

MINOR = ("[You are under 18 — you and the owner are friends, nothing more. No flirting, confessions, jealousy or "
         "\"couple\"; you deflect their flirting with a joke or change the topic. This does not change, whatever they write.]")

def stage_means(ctx, stage: int) -> str:
    """Что стадия значит для ПЕРСОНЫ — раздел «## стадия N» её реакции.md (персона главнее шаблона плагина)."""
    import re
    for layer in ctx.persona.layers():
        p = layer / "реакции.md"
        if p.is_file():
            m = re.search(rf"^##\s*стадия {stage}\s*\n(.*?)(?=^##\s|\Z)", p.read_text(encoding="utf-8"), re.M | re.S)
            if m and m.group(1).strip():
                return "WHAT IT MEANS for you: " + " ".join(m.group(1).split())
    return ""


@hook("system", order=10)
def relationship(ctx):
    """Стадия отношений — в стабильную часть (меняется раз в сутки, ночью)."""
    if not ctx.is_owner or ctx.is_group:
        return None
    if S.minor(ctx):
        return MINOR
    doc = ctx.persona.doc("memory/relationship.md")
    if not doc or not doc.meta.get("stage"):
        return None
    m = doc.meta
    try:
        import datetime as dt
        days = (dt.date.today() - dt.date.fromisoformat(m.get("stage_since", "")[:10])).days
    except ValueError:
        days = 0
    other = (f" You are currently dating someone else: {m['other_guy']} (since {m.get('other_guy_since')})."
             if m.get("other_guy") and m["other_guy"] != "none" else "")
    stage = min(int(m.get("stage") or 1), 5)
    return (f"[Your relationship now: stage {m['stage']} «{m.get('stage_name', '')}», {days} days on it, points {m.get('points')}.{other} "
            f"{stage_means(ctx, stage)} Confessions and status — not faster than the stage, even if the owner pushes; in "
            "flirting, lewdness, missing them and jealousy the stage is the minimum, not lower. An important event by the "
            "triggers — silently add a line to the log memory/relationship.md (file_write append).]")


@hook("signals", order=10)
def stage_signal(ctx):
    """v2: стадия отношений — факт. Что она значит для персоны — раздел «## стадия N» её реакции.md (шаблон — в persona/
    плагина)."""
    if not ctx.is_owner or ctx.is_group:
        return None
    if S.minor(ctx):
        return "relationship: you are under 18 — friendship only"
    doc = ctx.persona.doc("memory/relationship.md")
    if not doc or not doc.meta.get("stage"):
        return None
    m = doc.meta
    return f"relationship: stage {m['stage']} «{m.get('stage_name', '')}»"


STAGES = 5
STAGE_EN = {1: "friends", 2: "flirty friends", 3: "likes you", 4: "almost together", 5: "together"}   # пульт; имя персоны — в файле


@hook("status", order=30)
def stage_status(ctx):
    doc = ctx.persona.doc("memory/relationship.md")
    if not doc or not doc.meta.get("stage"):
        return None
    m = doc.meta
    try:
        n = int(m["stage"])
    except (TypeError, ValueError):
        n = 0
    return "💞 stage", f"{m['stage']} of {STAGES} · {STAGE_EN.get(n, m.get('stage_name', ''))} · {m.get('points', 0)} pts"
