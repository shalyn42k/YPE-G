"""Ежедневная уборка (05:10): то, что копится без срока.

- backups/ (копии перед правкой файлов, /restart, «забыть период»): старше backups.keepDays дней (по умолчанию 7)
  удаляются. Возраст — по времени в имени (2026-12-01-101010-тег, restart-20261201-101010, persona-…); нет имени с
  временем — по времени создания записи (ctime): mtime у копии, сделанной copy2, старый и обманывает. Всегда остаётся
  самая свежая копия каждого вида (кроме сделанных после начала окна «забыть период» — state forget:windows); если «старше срока» оказались ВСЕ копии, ничего не удаляется (скачок часов) — запись в лог.
  Ссылки пропускаются. Не удалилось — в лог, имя в список удалённых не попадает.
- backups/forget-* («забыть период») держат стёртое, поэтому живут отдельный срок forget.keepCopyHours (24 ч) и чистятся
  независимо от backups.keepDays — в том числе при keepDays = 0 — и без «оставить самую свежую».
  Путь только читается и чистится здесь, обёртка файловых инструментов (core/work/files.py) не трогается.
- state: feedback:seen — последние 50 отметок; attitude.complain, где жалоба уже рассказана (`told`), — старше суток;
  grudge — флаги эпизодов старше 7 дней.
Настройки: backups.keepDays (7; 0 — не чистить обычные копии), forget.keepCopyHours (24).
"""
from __future__ import annotations

import datetime as dt
import logging
import re
import shutil
import time
from pathlib import Path

from app.persona import runtime_dir
from app.skills import daily
from core.core.forget import COPY_PREFIX, WINDOWS, keep_copy_hours

log = logging.getLogger(__name__)

KEEP_DAYS = 7
SEEN_KEEP = 50
TOLD_SEC = 86400
GRUDGE_SEC = 7 * 86400
STAMP = re.compile(r"(\d{4})-?(\d{2})-?(\d{2})[-_ ]?(\d{2})(\d{2})(\d{2})")


def name_time(name: str) -> float | None:
    """Время создания копии из её имени (по часам машины) или None, если в имени его нет."""
    m = STAMP.search(name)
    if not m:
        return None
    try:
        return dt.datetime(*(int(x) for x in m.groups())).timestamp()
    except ValueError:
        return None


def _kind(name: str) -> str:
    return STAMP.sub("", name).strip("-_ ")


def _born(p: Path) -> float:
    """Когда копия появилась: время в имени, иначе ctime (не mtime — copy2 переносит старый mtime)."""
    t = name_time(p.name)
    if t is not None:
        return t
    st = p.lstat()
    return max(st.st_ctime, st.st_mtime)


def _rm(ctx, p: Path) -> bool:
    try:
        shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()
        return True
    except OSError as e:
        log.warning("housekeeping: could not delete backup %s: %s", p.name, e)
        ctx.db.event("housekeeping_error", what="backup_delete", name=p.name, error=str(e)[:200])
        return False


def prune_backups(ctx, now: float | None = None) -> list[str]:
    """Удалить копии: «забыть период» — старше forget.keepCopyHours; остальные — старше backups.keepDays. Вернуть имена."""
    now = now or time.time()
    root = runtime_dir(ctx.cfg) / "backups"
    if not root.is_dir():
        return []
    gone = []
    items = [p for p in sorted(root.iterdir()) if not p.is_symlink()]
    copy_cut = now - keep_copy_hours(ctx) * 3600
    rest = []
    for p in items:
        if not p.name.startswith(COPY_PREFIX):
            rest.append(p)
        elif _born(p) < copy_cut and _rm(ctx, p):
            gone.append(p.name)
    days = ctx.cfg.get("backups.keepDays", KEEP_DAYS)
    try:
        days = float(days)
    except (TypeError, ValueError):
        days = KEEP_DAYS
    if days <= 0 or not rest:
        return gone
    cutoff = now - days * 86400
    old = [p for p in rest if _born(p) < cutoff]
    if len(old) == len(rest):                          # старше срока ВСЕ — скорее скачок часов, чем так и есть
        log.warning("housekeeping: every backup (%d) looks older than %s days — nothing deleted (clock jump?)", len(rest), days)
        ctx.db.event("housekeeping_skip", what="backups_all_old", n=len(rest))
        return gone
    newest: dict[str, Path] = {}
    for p in rest:
        k = _kind(p.name)
        if k not in newest or _born(p) > _born(newest[k]):
            newest[k] = p
    # «самая свежая копия вида» не бережётся, если сделана после начала окна, которое стирали: в ней может лежать стёртое
    starts = [w["since"] for w in (ctx.db.get(WINDOWS) or []) if isinstance(w, dict) and isinstance(w.get("since"), (int, float))]
    keep = {p for p in newest.values() if not any(_born(p) >= t for t in starts)}
    for p in old:
        if p not in keep and _rm(ctx, p):
            gone.append(p.name)
    return gone


def prune_state(ctx, now: float | None = None) -> dict:
    """Ключи state без срока. Вернуть, сколько чего убрано."""
    now = now or time.time()
    db, out = ctx.db, {}
    seen = db.get("feedback:seen")
    if isinstance(seen, list) and len(seen) > SEEN_KEEP:
        db.set("feedback:seen", seen[-SEEN_KEEP:])
        out["feedback:seen"] = len(seen) - SEEN_KEEP
    elif isinstance(seen, dict) and len(seen) > SEEN_KEEP:
        db.set("feedback:seen", dict(list(seen.items())[-SEEN_KEEP:]))
        out["feedback:seen"] = len(seen) - SEEN_KEEP
    att = db.get("attitude")
    if isinstance(att, dict) and isinstance(att.get("complain"), list):
        keep = [c for c in att["complain"] if not (isinstance(c, dict) and isinstance(c.get("told"), (int, float))
                                                    and now - c["told"] > TOLD_SEC)]
        if len(keep) != len(att["complain"]):
            out["complain"] = len(att["complain"]) - len(keep)
            db.set("attitude", {**att, "complain": keep})
    pend = db.get("grudge:pending")
    if isinstance(pend, dict):
        keep = {k: v for k, v in pend.items() if isinstance(v, dict) and now - v.get("ts", 0) <= 600}
        if len(keep) != len(pend):
            out["grudge:pending"] = len(pend) - len(keep)
            db.set("grudge:pending", keep)
    gr = db.get("grudge")
    if isinstance(gr, dict):
        keep = {k: v for k, v in gr.items()
                if not isinstance(v, dict) or max([x for x in v.values() if isinstance(x, (int, float)) and not isinstance(x, bool)]
                                                  or [now]) > now - GRUDGE_SEC}
        if len(keep) != len(gr):
            out["grudge"] = len(gr) - len(keep)
            db.set("grudge", keep)
    return out


@daily("05:10", name="housekeeping")
async def housekeeping(ctx):
    gone = prune_backups(ctx)
    st = prune_state(ctx)
    if gone or st:
        ctx.db.event("housekeeping", backups=len(gone), state=st)
