"""Забыть период: владелец стёр окно разговора у себя — персона не должна о нём помнить нигде.

/забыть ЧЧ:ММ–ЧЧ:ММ [дата]  (или /forget …) — команда владельца в личке; по образцу /restart, но с подтверждением:
первое сообщение только описывает, что будет стёрто; `/забыть да` в течение 10 минут — делает. Перед этим копия базы
и правимых файлов — в backups/forget-<время>/. В копии лежит стёртое, поэтому у неё свой срок: forget.keepCopyHours
(24 ч; housekeeping удаляет её независимо от backups.keepDays), а `/забыть копию` удаляет сразу.

forget(ctx, since, until, chats=None) стирает окно [since, until): ровно since — внутри, ровно until — снаружи.
Порядок: проверка окна (ValueError до любых правок) → копия базы и файлов → новые тексты файлов во временных файлах →
одна транзакция на всё в базе, а внутри неё os.replace файлов (упало — база откатилась) → PENDING удаляется уже после успеха.
Чистится:
- база: messages (и поиск по ним), history, хвост сессий, events, pic_sent, summaries (сжатые куски — только с известным
  периодом; остальные в review), state «journal» и «journal:cursor», все ключи состояния со временем в окне;
- файлы: memory/день-<дата>.md и memory/<дата>.md — строки по времени, записная книжка (memory/друзья.md, группы.md) —
  строки «- ГГГГ-ММ-ДД: …» только если день целиком в окне.
Что нельзя вырезать точно (резюме дня, сводки сжатия, файлы памяти, правленные после начала окна, контакты и имена,
копии, где окно лежит) — не удаляется, а возвращается списком «review»/«backups»: решает владелец.
"""
from __future__ import annotations

import datetime as dt
import math
import os
import re
import shutil
import sqlite3
import time
from pathlib import Path
from zoneinfo import ZoneInfo

from app.persona import runtime_dir, state_dir
from app.skills import hook
from core.life import state as S
from core.life import memlock
from core.life.memlock import lock

MAX_WINDOW_H = 12          # дольше — отказ: массовое удаление режется на куски
CONFIRM_SEC = 600
PENDING = "forget:pending"
COPY_PREFIX = "forget-"
KEEP_COPY_HOURS = 24       # сколько живёт копия со стёртым (forget.keepCopyHours)

# ключи state со временем событий (не текущее состояние вроде сна и занятости)
SCRUB_KEYS = ("attitude", "complain", "queue", "proactive", "dayplan", "scene:", "grudge", "nudge", "lull", "unsaid:",
              "react:", "reach_out", "group_drafts", "busy:inbound", "busy:lastUrgent", "plans:fired", "snitch",
              "ideas:recalled", "flirt:open", "backLater", "ghost", "group_share", "sleep:missed", "sleep:woke:",
              "sticker_sent:", "initiate:")
# ключи, которые меняются со временем, но вырезать из них точно нельзя: в review, если записаны после начала окна
REVIEW_KEYS = ("contacts", "names", "rel:absence", "join:note", "feedback:")
# файлы, которые ночью переписывает модель: если правились после начала окна, могут пересказывать окно
REVIEW_FILES = ("MEMORY.md", "memory/relationship.md", "memory/близость.md", "memory/о себе.md", "memory/юмор.md")
STAMPS = ("ts", "at", "since", "made", "due", "ep", "told", "time")
LINE_TIME = re.compile(r"^\s*(?:[-*]\s*)?\[?(?:(\d{4}-\d{2}-\d{2})[ T])?(\d{1,2}):(\d{2})\]?")
NOTE_DATE = re.compile(r"^\s*-\s*(\d{4}-\d{2}-\d{2})\s*:")
PERIOD = re.compile(r"(\d{4}-\d{2}-\d{2})(?:\s*(?:\.\.|/|—|–)\s*(\d{4}-\d{2}-\d{2}))?")
PERIOD_TS = re.compile(r"(\d{9,11}(?:\.\d+)?)\s*(?:\.\.|/|—|–)\s*(\d{9,11}(?:\.\d+)?)")   # «начало..конец» в unix-секундах
WINDOWS = "forget:windows"     # окна, которые уже стирали: housekeeping не бережёт «последнюю копию вида», сделанную после начала окна

class ForgetError(RuntimeError):
    """Стирание упало после копии: база откатилась, часть файлов могла уже поменяться. backup — где копия."""

    def __init__(self, msg: str, backup: str):
        super().__init__(msg)
        self.backup = backup


def keep_copy_hours(ctx) -> float:
    try:
        h = float(ctx.cfg.get("forget.keepCopyHours", KEEP_COPY_HOURS))
    except (TypeError, ValueError):
        return KEEP_COPY_HOURS
    return h if h > 0 and math.isfinite(h) else KEEP_COPY_HOURS


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def check_window(since, until, chats=None) -> None:
    """ValueError до любых удалений: окно — два числа, начало раньше конца, не длиннее MAX_WINDOW_H."""
    if not (_num(since) and _num(until)):
        raise ValueError("the window must be two numbers (unix time)")
    if since >= until:
        raise ValueError("the window start must be earlier than its end")
    if until - since > MAX_WINDOW_H * 3600:
        raise ValueError(f"the window is longer than {MAX_WINDOW_H} h")
    if chats is not None and not (isinstance(chats, (list, tuple)) and all(isinstance(c, int) and not isinstance(c, bool) for c in chats)):
        raise ValueError("chats must be a list of chat ids")


def _in(v, s: float, u: float) -> bool:
    return _num(v) and s <= v < u                       # ровно since — внутри, ровно until — снаружи


RECORDS = ("dayplan", "scene:card", "scene:last", "scene:left", "lull")   # ключ — одна запись: уходит целиком, если время в окне


def _stamped(v, s: float, u: float) -> bool:
    return isinstance(v, dict) and any(_in(v.get(k), s, u) for k in STAMPS)


def scrub(v, s: float, u: float):
    """Значение без элементов со временем в окне: записи списков, записи-значения словарей, таймеры-числа, пары
    [время, …]. Сам контейнер остаётся: корневые словари состояния (attitude, proactive, grudge) не удаляются."""
    if isinstance(v, dict):
        return {k: scrub(x, s, u) for k, x in v.items() if not _in(x, s, u) and not _stamped(x, s, u)}
    if isinstance(v, list):
        return [scrub(x, s, u) for x in v if not _in(x, s, u) and not _stamped(x, s, u)
                and not (isinstance(x, list) and x and _in(x[0], s, u) and len(x) <= 4)]
    return v


def _day_span(tz: str, day: str) -> tuple[float, float]:
    d = dt.date.fromisoformat(day)
    z = ZoneInfo(tz)
    a = dt.datetime(d.year, d.month, d.day, tzinfo=z)
    return a.timestamp(), (a + dt.timedelta(days=1)).timestamp()


def _covers(tz: str, day: str, s: float, u: float) -> bool:
    a, b = _day_span(tz, day)
    return s <= a and u >= b - 60


def _line_ts(tz: str, day: str, line: str, prev: bool = False) -> float | None:
    """Время события строки. «ГГГГ-ММ-ДД ЧЧ:ММ» — точно. Старое «ЧЧ:ММ» — по дню файла; prev — строка записана после
    полуночи про вчерашний вечер (файл назван по дню записи), тогда день на единицу раньше."""
    m = LINE_TIME.match(line)
    if not m:
        return None
    try:
        d = dt.date.fromisoformat(m[1]) if m[1] else dt.date.fromisoformat(day) - dt.timedelta(days=1 if prev else 0)
        return dt.datetime(d.year, d.month, d.day, int(m[2]), int(m[3]), tzinfo=ZoneInfo(tz)).timestamp()
    except ValueError:
        return None


def _prev_day_lines(tz: str, day: str, lines: list[str], mtime: float) -> set[int]:
    """Индексы строк старого формата «ЧЧ:ММ», которые на деле про предыдущий день. Две приметы: (1) время строки позже
    времени записи файла в тот же день — записать её раньше события нельзя; (2) дальше в файле есть строка с временем
    намного раньше (23:50, потом 00:20) — записи идут по порядку, значит первая — вчерашняя."""
    old = []
    for i, ln in enumerate(lines):
        m = LINE_TIME.match(ln)
        if m and not m[1]:
            old.append((i, int(m[2]) * 60 + int(m[3])))
    m_at = dt.datetime.fromtimestamp(mtime, ZoneInfo(tz))
    m_min = m_at.hour * 60 + m_at.minute if m_at.date().isoformat() == day else None
    out = set()
    for k, (i, t) in enumerate(old):
        later = [t2 for _, t2 in old[k + 1:]]
        if (later and t - min(later) > 12 * 60) or (m_min is not None and t > m_min + 5):
            out.add(i)
    return out


def _period_span(tz: str, period) -> tuple[float, float] | None:
    if not isinstance(period, str):
        return None
    t = PERIOD_TS.fullmatch(period.strip())
    if t:
        return float(t[1]), float(t[2])
    m = PERIOD.fullmatch(period.strip())
    if not m:
        return None
    try:
        return _day_span(tz, m[1])[0], _day_span(tz, m[2] or m[1])[1]
    except ValueError:
        return None


def _files(ctx, s: float, u: float) -> tuple[dict[Path, str], dict, list[str]]:
    """Строки файлов памяти из окна — только расчёт, ничего не пишет. Вернуть (путь → новый текст, сколько убрано по
    файлам, что осталось на ручной разбор)."""
    tz = S.his_tz(ctx)
    mem = state_dir(ctx.cfg) / "memory"
    edits: dict[Path, str] = {}
    cut, review = {}, []
    if not mem.is_dir():
        return edits, cut, review
    for p in sorted(mem.glob("*.md")):
        m = re.fullmatch(r"(?:день-)?(\d{4}-\d{2}-\d{2})", p.stem)
        if not m:
            continue
        day = m.group(1)
        text = p.read_text(encoding="utf-8")
        lines = text.splitlines(keepends=True)
        prev = _prev_day_lines(tz, day, lines, p.stat().st_mtime)
        out, n = [], 0
        for i, ln in enumerate(lines):
            ts = _line_ts(tz, day, ln, i in prev)
            if ts is not None and s - 60 < ts < u:
                n += 1
                continue
            out.append(ln)
        new = "".join(out)
        if "## Резюме дня" in new:
            if _covers(tz, day, s, u):
                new = re.sub(r"\n## Резюме дня.*?(?=\n## |\Z)", "", new, flags=re.S)
                n += 1
            elif _day_span(tz, day)[0] < u and _day_span(tz, day)[1] > s:
                review.append(f"{p.name}: the day summary covers the whole day, not only the window")
        if new != text:
            edits[p] = new
            cut[p.name] = n
    for name in ("друзья.md", "группы.md"):
        p = mem / name
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8")
        out, n, part = [], 0, 0
        for ln in text.splitlines(keepends=True):
            m = NOTE_DATE.match(ln)
            if m and _day_span(tz, m.group(1))[0] < u and _day_span(tz, m.group(1))[1] > s:
                if _covers(tz, m.group(1), s, u):
                    n += 1
                    continue
                part += 1
            out.append(ln)
        if part:
            review.append(f"{name}: {part} note lines are dated inside the window but the window does not cover the whole day")
        if n:
            edits[p] = "".join(out)
            cut[name] = n
    return edits, cut, review


def _stale_files(ctx, s: float) -> list[str]:
    """Файлы памяти, которые модель переписывает ночью, если их правили после начала окна: могут пересказывать окно."""
    out = []
    for rel in REVIEW_FILES:
        p = state_dir(ctx.cfg) / rel
        try:
            if p.is_file() and p.stat().st_mtime >= s:
                out.append(f"{rel}: changed after the window began — it may retell the window, check yourself")
        except OSError:
            continue
    return out


def _backups_with(ctx, s: float, bdir) -> list[str]:
    """Копии, сделанные после начала окна, — в них может лежать стёртое. Только список."""
    root = runtime_dir(ctx.cfg) / "backups"
    if not root.is_dir():
        return []
    out = []
    for p in sorted(root.iterdir()):
        if p == bdir or p.is_symlink():
            continue
        newest = p.stat().st_mtime
        if p.is_dir():
            newest = max([newest] + [x.stat().st_mtime for x in p.rglob("*") if not x.is_symlink()])
        if newest >= s:
            out.append(p.name)
    return out


def _stage(edits: dict[Path, str]) -> dict[Path, Path]:
    """Новые тексты — во временные файлы рядом с настоящими (замена потом одним os.replace)."""
    staged: dict[Path, Path] = {}
    try:
        for p, text in edits.items():
            tmp = p.with_name(f".{p.name}.forget-tmp")
            tmp.write_text(text, encoding="utf-8")
            staged[p] = tmp
    except BaseException:
        _drop(staged)
        raise
    return staged


def _drop(staged: dict[Path, Path]) -> None:
    for tmp in staged.values():
        tmp.unlink(missing_ok=True)


def forget(ctx, since: float, until: float, chats: list[int] | None = None) -> dict:
    """Стереть окно [since, until) отовсюду (см. docstring модуля). chats — только эти чаты (ключи state тогда не трогаются,
    кроме дневника). Вернуть отчёт: сколько и чего убрано, что осталось на ручной разбор, где лежат копии с окном.
    ValueError — окно негодное (ничего не тронуто); ForgetError — упало после копии (база откатилась, файлы — возможно частично)."""
    check_window(since, until, chats)
    db = ctx.db
    tz = S.his_tz(ctx)
    # 1. расчёт и копия — ничего ещё не изменено
    edits, cut, review = ({}, {}, []) if chats else _files(ctx, since, until)
    bdir = runtime_dir(ctx.cfg) / "backups" / f"{COPY_PREFIX}{time.strftime('%Y%m%d-%H%M%S')}"
    bdir.mkdir(parents=True, exist_ok=True)
    rep: dict = {"backup": str(bdir), "copy_until": time.time() + keep_copy_hours(ctx) * 3600}
    try:
        if db.path != ":memory:":
            dst = sqlite3.connect(str(bdir / "db.sqlite"))
            try:
                db.conn.backup(dst)                         # копия базы до чистки
            finally:
                dst.close()
        for p in edits:
            shutil.copy2(p, bdir / p.name)
        staged = _stage(edits)
    except Exception as e:
        raise ForgetError(f"copy failed, nothing was erased: {e}", str(bdir)) from e
    sel = ""
    args: list = [since, until]
    if chats:
        sel = f" AND chat_id IN ({','.join('?' * len(chats))})"
        args += list(chats)
    # 2. база — одна транзакция; замена файлов внутри неё: упала — база откатывается
    try:
        with db.tx():
            rep["summaries_erased"], rev, rep["summaries_left"] = _summaries(db, tz, since, until, chats)   # раньше удаления сообщений: период выводится по ним
            rep["summaries"] = len(rep["summaries_erased"])
            review += rev
            for table in ("messages", "history"):
                rep[table] = db.conn.execute(f"DELETE FROM {table} WHERE ts>=? AND ts<?{sel}", args).rowcount
            rep["pic_sent"] = db.conn.execute(f"DELETE FROM pic_sent WHERE ts>=? AND ts<?{sel}", args).rowcount
            ev = "DELETE FROM events WHERE ts>=? AND ts<?"
            if chats:
                ev += f" AND json_extract(data,'$.chat') IN ({','.join('?' * len(chats))})"
            rep["events"] = db.conn.execute(ev, args).rowcount
            # сессия, начатая в окне, — её хвост стёрт: новая сессия вместо пустой
            reset = [r[0] for r in db.conn.execute(f"SELECT chat_id FROM sessions WHERE started>=? AND started<?{sel}", args)]
            for chat in reset:
                db.new_session(chat)
            rep["sessions"] = len(reset)
            j = db.get("journal", []) or []
            keep = [e for e in j if not (since <= e["ts"] < until and (not chats or e["chat"] in chats))]
            if len(keep) != len(j):
                db.set("journal", keep)
            rep["journal"] = len(j) - len(keep)
            cur = db.get("journal:cursor")
            if isinstance(cur, dict):
                moved = {k: (since if _in(v, since, until) else v) for k, v in cur.items()
                         if not chats or k.lstrip("-").isdigit() and int(k) in chats}
                if any(moved[k] != cur[k] for k in moved):
                    db.set("journal:cursor", {**cur, **moved})
            rep["state"] = []
            if not chats:
                for key, ts in db.conn.execute("SELECT key, ts FROM state").fetchall():
                    if key.startswith(REVIEW_KEYS) and ts >= since:
                        review.append(f"state «{key}» was written after the window began — it may hold a trace of it, check yourself")
                    if not key.startswith(SCRUB_KEYS):
                        continue
                    val = db.get(key)
                    new = scrub(val, since, until)
                    if _in(val, since, until) or (key in RECORDS and _stamped(val, since, until)):
                        db.delete(key)
                        rep["state"].append(key)
                    elif new != val:
                        db.set(key, new)
                        rep["state"].append(key)
            n_day = db.conn.execute(f"SELECT COUNT(*) FROM summaries WHERE kind='day' AND ts>=? AND ts<?{sel}", args).fetchone()[0]
            if n_day:
                review.append(f"{n_day} day summaries made inside the window were kept — they retell the whole day, check yourself")
            if chats:
                mem = state_dir(ctx.cfg) / "memory"
                rep["files"] = {}
                review += [f"{p.name}: shared file, lines carry no chat id — check yourself"
                           for p in sorted(mem.glob("*.md")) if re.fullmatch(r"(?:день-)?\d{4}-\d{2}-\d{2}|друзья|группы", p.stem)] \
                    if mem.is_dir() else []
                _drop(staged)
            else:
                for p, tmp in staged.items():
                    os.replace(tmp, p)
                rep["files"] = cut
                review += _stale_files(ctx, since)
            rep["review"] = review
            db.set(WINDOWS, ((db.get(WINDOWS) or []) + [{"since": since, "until": until, "at": time.time()}])[-100:])
            db.event("forget", since=since, until=until, chats=chats, **{k: v for k, v in rep.items() if k in
                     ("messages", "history", "summaries", "events", "sessions", "journal", "pic_sent")})
    except Exception as e:
        _drop(staged)
        raise ForgetError(f"half-erased: {e}", str(bdir)) from e
    finally:
        memlock.bump()                                  # ночные задачи, ждавшие модель, увидят: стирали — выбросят результат
    rep["backups"] = _backups_with(ctx, since, bdir)
    return rep


def _derived_span(db, r) -> tuple[float, float] | None:
    """Период сводки без записи: от предыдущей сводки того же чата (при сжатии сессия начинается заново) или от первого
    сообщения чата — до времени самой сводки. Нет чата или нечего взять за начало — None (неоднозначно)."""
    if r["chat_id"] is None:
        return None
    prev = db.conn.execute("SELECT MAX(ts) FROM summaries WHERE chat_id=? AND kind!='day' AND ts<?", (r["chat_id"], r["ts"])).fetchone()[0]
    if prev is None:
        prev = db.conn.execute("SELECT MIN(ts) FROM messages WHERE chat_id=? AND ts<=?", (r["chat_id"], r["ts"])).fetchone()[0]
    return (prev, r["ts"]) if prev is not None else None


def _span_text(tz: str, span) -> str:
    if not span:
        return "an unknown period"
    return f"{S.day(tz, span[0])} {S.hm(tz, span[0])} – {S.day(tz, span[1])} {S.hm(tz, span[1])}"


def _summaries(db, tz: str, since: float, until: float, chats) -> tuple[list[str], list[str], list[int]]:
    """Сводки сжатия, сделанные после начала окна, могут пересказывать окно. Период покрытия: записанный в `period`
    («ГГГГ-ММ-ДД», «…..…» или «unix..unix»), иначе выведенный (_derived_span) — тогда сводка пересказывает окно, если в её
    чате за этот период были сообщения окна. Пересекающие окно стираем; не пересекающие оставляем. Не удалось определить
    период — не удаляем молча: в review и в список id для `/forget summaries <id…>`. Вернуть (что стёрто — текстом с периодом,
    review, id без периода)."""
    sel, args = "", [since]
    if chats:
        sel = f" AND (chat_id IN ({','.join('?' * len(chats))}) OR chat_id IS NULL)"
        args += list(chats)
    review, left, drop = [], [], []     # сначала решаем по всем (период зависит от соседних сводок), потом стираем
    for r in db.conn.execute(f"SELECT id, chat_id, kind, period, ts FROM summaries WHERE kind!='day' AND ts>=?{sel} ORDER BY ts", args).fetchall():
        span = _period_span(tz, r["period"])
        if span:
            hit = span[0] < until and span[1] > since
        elif (span := _derived_span(db, r)) is not None:
            lo, hi = max(span[0], since), min(span[1], until)
            hit = lo < hi and any(db.conn.execute(f"SELECT 1 FROM {t} WHERE chat_id=? AND ts>=? AND ts<? LIMIT 1", (r["chat_id"], lo, hi)).fetchone()
                                  for t in ("messages", "history"))
        else:
            left.append(r["id"])
            review.append(f"summary #{r['id']} ({r['kind']}, chat {r['chat_id']}, made {S.day(tz, r['ts'])} {S.hm(tz, r['ts'])}): "
                          "its period is unknown — it may retell the window and was not erased")
            continue
        if hit:
            drop.append((r["id"], span))
    for i, _span in drop:
        db.conn.execute("DELETE FROM summaries WHERE id=?", (i,))
    return [f"summary #{i} for the period {_span_text(tz, span)}" for i, span in drop], review, left


def _copy_db(ctx) -> Path:
    """Папка копии backups/forget-<время> с копией базы (в памяти — пустая папка)."""
    bdir = runtime_dir(ctx.cfg) / "backups" / f"{COPY_PREFIX}{time.strftime('%Y%m%d-%H%M%S')}"
    bdir.mkdir(parents=True, exist_ok=True)
    if ctx.db.path != ":memory:":
        dst = sqlite3.connect(str(bdir / "db.sqlite"))
        try:
            ctx.db.conn.backup(dst)
        finally:
            dst.close()
    return bdir


def forget_summaries(ctx, ids: list[int]) -> tuple[int, Path, list[str]]:
    """Стереть названные сводки (не «day») — владелец решил вручную, без шага «да»: защита — копия базы перед стиранием
    (живёт forget.keepCopyHours). Вернуть (сколько, папка копии, по строке на сводку с её периодом)."""
    if not ids or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
        raise ValueError("give summary ids: /forget summaries 12 13")
    try:
        bdir = _copy_db(ctx)
    except Exception as e:
        raise ForgetError(f"copy failed, nothing was erased: {e}", "") from e
    tz = S.his_tz(ctx)
    try:
        with ctx.db.tx():
            texts = []
            for r in ctx.db.conn.execute(f"SELECT id, chat_id, kind, period, ts FROM summaries WHERE kind!='day' AND id IN "
                                         f"({','.join('?' * len(ids))}) ORDER BY id", ids).fetchall():
                span = _period_span(tz, r["period"]) or _derived_span(ctx.db, r)
                texts.append(f"summary #{r['id']} for the period {_span_text(tz, span)}")
            n = ctx.db.conn.execute(f"DELETE FROM summaries WHERE kind!='day' AND id IN ({','.join('?' * len(ids))})", ids).rowcount
            ctx.db.event("forget_summaries", ids=ids, deleted=n)
    except Exception as e:
        raise ForgetError(f"not erased: {e}", str(bdir)) from e
    return n, bdir, texts


WINDOW = re.compile(r"(\d{1,2}):(\d{2})\s*[-–—]\s*(\d{1,2}):(\d{2})(?:\s+(\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{1,2}(?:\.\d{4})?))?")


def parse_window(ctx, text: str, now: float | None = None) -> tuple[float, float] | str:
    """«14:00–16:30 [дата]» → (since, until) по поясу владельца; строка — причина отказа."""
    m = WINDOW.search(text or "")
    if not m:
        return "Say the window like this: /forget 14:00–16:30 [2026-12-20 or 20.12]"
    tz = ZoneInfo(S.his_tz(ctx))
    now = now or time.time()
    today = dt.datetime.fromtimestamp(now, tz).date()
    d = m.group(5)
    try:
        if d is None:
            day = today
        elif "-" in d:
            day = dt.date.fromisoformat(d)
        else:
            p = d.split(".")
            day = dt.date(int(p[2]) if len(p) > 2 else today.year, int(p[1]), int(p[0]))
        a = dt.datetime(day.year, day.month, day.day, int(m[1]), int(m[2]), tzinfo=tz)
        b = dt.datetime(day.year, day.month, day.day, int(m[3]), int(m[4]), tzinfo=tz)
    except ValueError:
        return "That is not a valid time or date."
    if b <= a:
        b += dt.timedelta(days=1)                      # окно через полночь: 23:30–00:20
    if d is None and b.timestamp() > now:
        a, b = a - dt.timedelta(days=1), b - dt.timedelta(days=1)    # «23:00–23:50» в 00:10 — это вчера
    if (b - a) > dt.timedelta(hours=MAX_WINDOW_H):
        return f"The window is longer than {MAX_WINDOW_H} h — split it into parts."
    return a.timestamp(), b.timestamp()


def _count(ctx, s: float, u: float) -> str:
    q = lambda t: ctx.db.conn.execute(f"SELECT COUNT(*) FROM {t} WHERE ts>=? AND ts<?", (s, u)).fetchone()[0]
    return f"messages {q('messages')}, model history {q('history')}, events {q('events')}"


def drop_copies(ctx) -> list[str]:
    """Удалить сразу все копии «забыть период» (backups/forget-*). Вернуть имена. Если что-то не удалилось — OSError со списком
    того, что осталось (удалённое при этом уже удалено)."""
    root = runtime_dir(ctx.cfg) / "backups"
    gone, failed = [], []
    if root.is_dir():
        for p in sorted(root.iterdir()):
            if not p.name.startswith(COPY_PREFIX) or p.is_symlink():
                continue
            try:
                shutil.rmtree(p) if p.is_dir() else p.unlink()
                gone.append(p.name)
            except OSError as e:
                failed.append(f"{p.name} ({e.strerror or e})")
    if failed:
        raise OSError(f"deleted {len(gone)}; not deleted: {', '.join(failed)}")
    return gone


def _fmt_until(ctx, ts: float) -> str:
    tz = S.his_tz(ctx)
    return f"{S.day(tz, ts)} {S.hm(tz, ts)}"


@hook("incoming", order=0)
async def forget_cmd(ctx, msg):
    t = (msg.text or "").strip()
    low = t.lower()
    if not ctx.is_owner or msg.is_group or not re.match(r"/(забыть|forget)\b", low):
        return None
    send = lambda text: ctx.engine.channel.send_text(ctx.chat_id, text)
    arg = re.sub(r"^/\S+\s*", "", t)
    waiting = ("Waiting for a background memory job (diary, nightly memory) — will run when it finishes.")
    if arg.lower() in ("копию", "копия", "copy"):
        if lock().locked():
            await send(waiting)
        async with lock():
            try:
                gone = drop_copies(ctx)
            except OSError as e:
                await send(f"Not everything was deleted: {e}")
                return "drop"
        await send(f"Deleted copies with erased data: {', '.join(gone)}." if gone else "There are no copies to delete.")
        return "drop"
    sm = re.fullmatch(r"(?:summaries|сводки)((?:\s+\d+)+)", arg.lower())
    if sm:
        if lock().locked():
            await send(waiting)
        async with lock():
            try:
                n, bdir, texts = forget_summaries(ctx, [int(x) for x in sm[1].split()])
            except (ValueError, ForgetError) as e:
                await send(f"Nothing erased: {e}")
                return "drop"
        await send(f"Erased summaries: {n}" + (" — " + "; ".join(texts) if texts else "") + f". A copy of the database before that: {bdir} (stays until "
                   f"{_fmt_until(ctx, time.time() + keep_copy_hours(ctx) * 3600)}; /forget copy deletes it).")
        return "drop"
    if arg.lower() in ("да", "yes"):
        if lock().locked():
            await send(waiting)
        async with lock():
            p = ctx.db.get(PENDING) or {}
            if not p or time.time() - p.get("at", 0) > CONFIRM_SEC:
                await send("Nothing to confirm: send /forget HH:MM–HH:MM first.")
                return "drop"
            try:
                rep = forget(ctx, p.get("since"), p.get("until"))
            except ValueError as e:
                ctx.db.delete(PENDING)
                await send(f"Refused, nothing was erased: {e}")
                return "drop"
            except ForgetError as e:                    # PENDING остаётся: можно повторить `да` до конца срока
                await send(f"{e} The copy made before: {e.backup}. The database was rolled back; some files may already be "
                           "changed — compare with the copy. Repeat /forget yes to try again.")
                return "drop"
            ctx.db.delete(PENDING)                      # только после успеха
        lines = [f"Forgotten: messages {rep['messages']}, model history {rep['history']}, events {rep['events']}, "
                 f"diary {rep['journal']}, state keys {len(rep['state'])}, files {sum(rep['files'].values())} lines.",
                 f"A copy of the database and changed files before the cleaning: {rep['backup']}. It holds the erased data and "
                 f"stays until {_fmt_until(ctx, rep['copy_until'])}; delete it now: /forget copy (/забыть копию)."]
        if rep["review"]:
            shown = rep["review"][:20]
            lines.append("Left for you to check:\n" + "\n".join(f"- {x}" for x in shown)
                         + (f"\n- … and {len(rep['review']) - 20} more" if len(rep["review"]) > 20 else ""))
        if rep["summaries_erased"]:
            lines.append("Erased compaction summaries: " + "; ".join(rep["summaries_erased"]) + ".")
        if rep["summaries_left"]:
            lines.append("Compaction summaries without a known period were NOT erased (they may retell the window); erase by hand: "
                         f"/forget summaries {' '.join(str(i) for i in rep['summaries_left'])} (also /забыть сводки …).")
        if rep["backups"]:
            lines.append("These backups were made after the window began and may still hold it (not deleted): "
                         + ", ".join(rep["backups"][:10]))
        await send("\n".join(lines))
        return "drop"
    w = parse_window(ctx, arg)
    if isinstance(w, str):
        await send(w)
        return "drop"
    ctx.db.set(PENDING, {"since": w[0], "until": w[1], "at": time.time()})
    tz = S.his_tz(ctx)
    await send(f"Forget {S.day(tz, w[0])} {S.hm(tz, w[0])}–{S.hm(tz, w[1])}? Will be erased: {_count(ctx, *w)}, the diary, notes "
               "and state of that time. A copy is made first and kept "
               f"{keep_copy_hours(ctx):g} h. Send /forget yes within 10 minutes to confirm.")
    return "drop"
