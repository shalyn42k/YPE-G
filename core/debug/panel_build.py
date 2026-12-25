"""Пульт → «📦 Собрать из переписки»: экспорт Telegram → черновик персонажа → проверка → применить (с бэкапом).

Шаги (состояние — в базе, ключ panel:build; переживает перезапуск, сборка продолжается из кеша):
  await_file → (прислал messages.html, result.json или .zip) → who (кто персонаж) → owner (кто ты — для USER.md)
  → ready (оценка: куски, вызовы модели) → running (прогресс) → done (файлы, проверка, применить) | error.

Модель — роль service из settings.json. Файлы: <paths.data>/builder/<время>/ (экспорт, cache/, persona/, stats.json).
Bot API отдаёт ботам файлы до 20 МБ: большой result.json — запакуй в .zip (сжимается раз в 10).
"""
from __future__ import annotations

import asyncio
import fnmatch
import json
import logging
import re
import shutil
import time
import zipfile
from pathlib import Path

from app.persona import RUNTIME          # рабочее (база, сессия, бэкапы, медиа) — при копировании персоны не переносится

log = logging.getLogger("panel.build")

KEY = "panel:build"
_task: asyncio.Task | None = None
MAX_UNZIP = 400 * 1024 * 1024


def B(text: str, data: str) -> dict:
    return {"text": text, "callback_data": data}


def st(ctx) -> dict:
    return ctx.db.get(KEY) or {}


def save(ctx, s: dict) -> None:
    ctx.db.set(KEY, s)


def _root(ctx) -> Path:
    return Path(ctx.cfg.get("paths.data") or "./data") / "builder"


# --- приём файла -----------------------------------------------------------------------------
def unpack(src: Path, dest: Path) -> Path:
    """result.json как есть; messages*.html — в папку export/; .zip — достаём result.json или messages*.html
    (без путей из архива: только имена файлов)."""
    if src.suffix.lower() in (".html", ".htm"):
        out = dest / "export"
        out.mkdir(parents=True, exist_ok=True)
        m = re.fullmatch(r"messages\d*\.html", src.name.lower())
        return Path(shutil.move(str(src), out / (src.name.lower() if m else "messages.html"))).parent
    if src.suffix.lower() != ".zip":
        return src
    total = 0
    with zipfile.ZipFile(src) as z:
        names = [i for i in z.infolist() if not i.is_dir()]
        want = [i for i in names if Path(i.filename).name == "result.json"] or \
               [i for i in names if re.fullmatch(r"messages\d*\.html", Path(i.filename).name)]
        if not want:
            raise ValueError("no result.json or messages.html in the archive")
        out = dest / "export"
        out.mkdir(parents=True, exist_ok=True)
        for i in want:
            total += i.file_size
            if total > MAX_UNZIP:
                raise ValueError("the archive is too big (over 400 MB unpacked)")
            (out / Path(i.filename).name).write_bytes(z.read(i))
    return out / "result.json" if (out / "result.json").exists() else out


def load_export(path: Path):
    from tools.builder.parse import load, speakers
    msgs = sorted(load(path), key=lambda m: m.ts)
    return msgs, speakers(msgs)


async def receive(ctx, api, doc: dict) -> str:
    """Владелец прислал файл. Вернёт текст для меню (ошибка или «принято»)."""
    name = doc.get("file_name") or "export"
    if not re.search(r"\.(json|zip|html?)$", name, re.I):
        return "That's not an export: send messages.html, result.json or a .zip of the export folder."
    if (doc.get("file_size") or 0) > 20 * 1024 * 1024:
        return ("The file is over 20 MB — Telegram bots can't download that. Zip only messages*.html "
                "(or result.json), without photos/ and other media folders — it shrinks about 10×.")
    d = _root(ctx) / time.strftime("%Y%m%d-%H%M%S")
    d.mkdir(parents=True, exist_ok=True)
    src = Path(await api.download(doc["file_id"], d / Path(name).name))
    try:
        path = unpack(src, d)
        msgs, sp = await asyncio.to_thread(load_export, path)
    except Exception as e:
        shutil.rmtree(d, ignore_errors=True)
        return f"Couldn't read the export: {e}"
    sp = [(n, c) for n, c in sp if n][:8]
    if len(sp) < 1 or len(msgs) < 50:
        shutil.rmtree(d, ignore_errors=True)
        return "Too few messages in the export (needs at least a few hundred)."
    save(ctx, {**st(ctx), "step": "who", "dir": str(d), "export": str(path), "speakers": sp, "msgs": len(msgs),
               "span": [msgs[0].ts, msgs[-1].ts], "file": name})
    return ""


# --- экраны --------------------------------------------------------------------------------
def _bar(done: int, total: int) -> str:
    k = 0 if not total else min(10, round(10 * done / total))
    return "▓" * k + "░" * (10 - k) + f" {done}/{total}"


STAGES = {"читаю переписку": "reading the chat", "свожу факты и примеры": "putting facts and examples together",
          "пишу SOUL / STYLE / USER": "writing SOUL / STYLE / USER", "готово": "done"}   # tools/builder пишет по-русски


def screen(ctx):
    s = st(ctx)
    step = s.get("step")
    back = [B("‹ Menu", "main")]
    if step in (None, "await_file"):
        return ("🛠 <b>Build from chat export</b>\n\n"
                "1. Telegram Desktop → the chat with the person → ⋮ → <b>Export chat history</b>\n"
                "2. Any format (HTML by default, or JSON); you can untick the media boxes\n"
                "3. Send it here:\n"
                "   • one <code>messages.html</code> — if the chat is short and it's a single file;\n"
                "   • several files (<code>messages2.html</code>, <code>messages3.html</code>…) — zip all "
                "<code>messages*.html</code> into one <b>.zip</b> (no photos/, stickers/ etc. needed);\n"
                "   • or <code>result.json</code>, if you chose JSON.\n"
                "The bot takes files up to 20 MB.\n\n"
                "I count how the person writes, the model pulls out facts and examples, I build a draft of SOUL / STYLE / "
                "USER / facts — and show it before replacing anything.\n\n⚠️ Only with the consent of the person whose chat "
                "you build from.\n\n⏳ <i>waiting for the file…</i>", [back])
    if step == "who":
        rows = [[B(f"{n} · {c}", f"b:who:{i}")] for i, (n, c) in enumerate(s["speakers"])]
        return (f"📦 <b>{s.get('file')}</b>: {s['msgs']} messages\n\n<b>Who is the persona?</b> (whose manner and character we build)",
                rows + [[B("✖️ Cancel", "b:drop")]])
    if step == "owner":
        others = [(i, n) for i, (n, _) in enumerate(s["speakers"]) if n != s["who"]]
        rows = [[B(n, f"b:own:{i}")] for i, n in others[:6]]
        return (f"Persona: <b>{s['who']}</b>\n\n<b>Which one is you?</b> From this I build USER.md — what the persona knows about you.",
                rows + [[B("skip", "b:own:-")], [B("✖️ Cancel", "b:drop")]])
    if step == "ready":
        model = ctx.engine.llm.refs("service") if hasattr(ctx.engine.llm, "refs") else "service"
        k = s.get("chunks", 0)
        calls = k + 30 + (1 if s.get("owner") else 0)
        return (f"📦 <b>Ready to build</b>\n\npersona: <b>{s['who']}</b>\n"
                f"talks with: <b>{s.get('owner') or '—'}</b>\nmessages: {s['msgs']}, chunks for the model: <b>{k}</b>\n"
                f"model calls ≈ <b>{calls}</b>, tokens ≈ <b>{k * 9 + 60}k</b>\nmodel: <code>{model}</code>\n\n"
                "Running the same again doesn't pay twice — everything is cached.",
                [[B("▶️ Build", "b:run")], [B("✖️ Cancel", "b:drop")]])
    if step == "running":
        alive = _task is not None and not _task.done()
        if not alive:
            return ("⏸ <b>The build stopped</b> (restart?). What's done is saved — I'll continue from there.",
                    [[B("▶️ Continue", "b:run")], [B("✖️ Cancel", "b:drop")]])
        p = s.get("progress") or {}
        stage = STAGES.get(p.get("stage", ""), p.get("stage") or "starting")
        return (f"⏳ <b>Building «{s['who']}»</b>\n\n{stage}\n{_bar(p.get('done', 0), p.get('total', 0))}\n\n"
                "<i>you can close the menu — I'll message when it's ready</i>", [[B("🔄", "b:show"), B("‹ Menu", "main")]])
    if step == "done":
        r = s.get("result") or {}
        files = "\n".join(f"• {f}" for f in r.get("files", []))
        probs = r.get("check") or []
        return (f"✅ <b>Draft «{s['who']}» is built</b>\n\n{files}\n\n"
                f"chunks {r.get('chunks')}, raw facts {r.get('raw_facts')}, model calls {r.get('calls')}\n\n"
                f"<b>Check:</b>\n" + ("\n".join(probs) if probs else "✅ all in place") +
                "\n\nLook through the files before applying: cross out anything private that shouldn't be in the persona.",
                [[B("📄 Send me the files", "b:files")], [B("✅ Apply to the persona…", "b:apply")],
                 [B("🗑 Throw the draft away", "b:drop")], back])
    if step == "apply?":
        return ("⚠️ <b>Apply the draft?</b>\n\nSOUL / STYLE / IDENTITY / USER / examples and same-named facts in the persona "
                "folder get replaced by the draft. Current files go to a backup (data/backups); frequencies (caps, swearing, "
                "short replies, splitting) go to settings.json.\n\nMEMORY, diary, notebook and rules stay untouched.",
                [[B("✅ Yes, apply", "b:apply!")], [B("‹ Back", "b:show")]])
    if step == "error":
        return (f"❌ <b>The build failed</b>\n\n{s.get('error', '')[:800]}", [[B("▶️ Try again", "b:run")], [B("✖️ Cancel", "b:drop")]])
    return ("?", [back])


# --- сборка --------------------------------------------------------------------------------
async def _run(ctx, api, where: tuple[int, int] | None) -> None:
    from tools.builder.__main__ import merged
    from tools.builder.build import Builder, write_persona
    from tools.builder.check import check
    from tools.builder.stats import config_hints
    s = st(ctx)
    out = Path(s["dir"])
    b = Builder(ctx.engine.llm, out, log=lambda *a: log.info(" ".join(map(str, a))))

    async def progress():
        last = None
        while True:
            await asyncio.sleep(4)
            cur = {"stage": b.stage, "done": b.done, "total": b.total}
            if cur != last:
                last = cur
                save(ctx, {**st(ctx), "progress": cur})
                if where:
                    t, kb = screen(ctx)
                    await api("editMessageText", chat_id=where[0], message_id=where[1], text=t, parse_mode="HTML",
                              reply_markup={"inline_keyboard": kb})
    tick = asyncio.create_task(progress())
    try:
        msgs = await asyncio.to_thread(merged, [s["export"]])
        res = await b.run(msgs, s["who"], owner=s.get("owner"))
        res["her_texts"] = [m.text for m in msgs if m.sender == s["who"] and m.text]
        p = await asyncio.to_thread(write_persona, res, out)
        (out / "stats.json").write_text(json.dumps({"stats": res["stats"], "config": config_hints(res["stats"])},
                                                   ensure_ascii=False, indent=2), encoding="utf-8")
        files = sorted(str(f.relative_to(p)) for f in p.rglob("*.md"))
        save(ctx, {**st(ctx), "step": "done", "persona": str(p), "result": {
            "files": files, "chunks": res["chunks"], "raw_facts": res["raw_facts"], "calls": b.calls,
            "check": check(str(p), None)}})
        ctx.db.event("builder_done", who=s["who"], chunks=res["chunks"], calls=b.calls)
    except Exception as e:
        log.exception("сборка")
        save(ctx, {**st(ctx), "step": "error", "error": f"{type(e).__name__}: {e}"})
    finally:
        tick.cancel()
    if where:
        t, kb = screen(ctx)
        await api("sendMessage", chat_id=where[0], text=t, parse_mode="HTML", reply_markup={"inline_keyboard": kb})


def _private_dir(ctx) -> Path:
    """Приватная папка персоны: <paths.data>/personas/<id> — её находят первой (./personas — только для чтения)."""
    pid = ctx.cfg.get("persona.id") or Path(ctx.cfg.get("persona.dir")).name
    return Path(ctx.cfg.get("paths.data") or "./data") / "personas" / pid




def apply(ctx) -> str:
    """Черновик → папка персоны (с бэкапом заменяемых файлов в <paths.state>/backups), частоты → settings.json.
    paths.state = папка персоны (эталон в Obsidian) — пишет прямо туда. Иначе — в <paths.data>/personas/<id>/
    (./personas только для чтения): если её ещё нет, туда сначала копируется персона без рабочих файлов, потом поверх черновик."""
    from app.persona import runtime_dir, state_dir
    s = st(ctx)
    src = Path(s["persona"])
    cur = Path(ctx.cfg.get("persona.dir"))
    if state_dir(ctx.cfg).resolve() == cur.resolve():
        dst = cur
    else:
        dst = _private_dir(ctx)
        if not dst.exists() and cur.is_dir() and cur.resolve() != dst.resolve():
            shutil.copytree(cur, dst, ignore=lambda d, names: [n for n in names if Path(d).resolve() == cur.resolve()
                                                                and (n == "guest" or any(fnmatch.fnmatch(n, p) for p in RUNTIME))])
    bak = runtime_dir(ctx.cfg) / "backups" / f"persona-{time.strftime('%Y%m%d-%H%M%S')}"
    n = 0
    for f in sorted(src.rglob("*.md")):
        rel = f.relative_to(src)
        target = dst / rel
        if target.exists():
            (bak / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, bak / rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(f, target)
        n += 1
    stats = Path(s["dir"]) / "stats.json"
    if stats.exists():
        hints = json.loads(stats.read_text(encoding="utf-8")).get("config") or {}
        for path, val in _flat(hints):
            if path.split(".")[0] in ("style", "behavior"):
                ctx.cfg.set(path, val)
        ctx.cfg.set("builder.stats", str(stats))
    ctx.cfg.set("persona.dir", str(dst), save=False)            # сразу на новую папку; после перезапуска её найдёт поиск
    ctx.persona.root = dst
    ctx.db.event("builder_applied", files=n, backup=str(bak), dir=str(dst))
    out = f"✅ Applied: {n} files" + (f", backup: {bak}" if bak.exists() else "")
    state = state_dir(ctx.cfg).resolve()
    if state != dst.resolve():                                  # рабочая папка — верхний слой: её файлы главнее новых
        shadow = [str(f.relative_to(src)) for f in sorted(src.rglob("*.md")) if (state / f.relative_to(src)).is_file()]
        if shadow:
            out += ("\n⚠️ these files are in the working folder and override the new ones: " + ", ".join(shadow[:20])
                    + (f" and {len(shadow) - 20} more" if len(shadow) > 20 else "") + f" ({state})")
    if not (src / "guest").is_dir():                            # the builder makes no guest/: other people must not get the old character
        old = [str(d / "guest") for d in dict.fromkeys((dst.resolve(), state)) if (d / "guest").is_dir()]
        out += ("\n⚠️ other people still get the previous character from " + ", ".join(old) + ": rewrite or remove it" if old else
                "\n⚠️ no guest/ for the new persona: other people get only the name, age, city and vibe") + " (docs/setup.md, guest/)"
    return out


def _flat(d: dict, pre: str = ""):
    for k, v in d.items():
        if isinstance(v, dict):
            yield from _flat(v, f"{pre}{k}.")
        else:
            yield f"{pre}{k}", v


async def act(ctx, api, data: str, where: tuple[int, int]):
    """Кнопки b:… → (экран, всплывашка)."""
    global _task
    s = st(ctx)
    _, what, *rest = data.split(":") + [""]
    note = None
    if what == "start":
        if s.get("step") in ("running", "done", "ready", "who", "owner", "error"):
            return screen(ctx), None
        save(ctx, {"step": "await_file"})
    elif what == "who":
        save(ctx, {**s, "step": "owner", "who": s["speakers"][int(rest[0])][0]})
    elif what == "own":
        owner = None if rest[0] == "-" else s["speakers"][int(rest[0])][0]
        from tools.builder.build import Builder
        from tools.builder.__main__ import merged
        msgs = await asyncio.to_thread(merged, [s["export"]])
        save(ctx, {**s, "step": "ready", "owner": owner, "chunks": Builder.plan(msgs)})
    elif what == "run":
        if _task is None or _task.done():
            save(ctx, {**s, "step": "running", "progress": {}, "where": list(where)})
            _task = asyncio.get_running_loop().create_task(_run(ctx, api, where))
            note = "▶️ Started"
    elif what == "files":
        p = Path(s.get("persona", ""))
        for f in sorted(p.rglob("*.md")):
            await api.upload("sendDocument", "document", str(f), filename=str(f.relative_to(p)).replace("/", "_"),
                             chat_id=where[0], disable_notification="true")
        cfgd = p / "persona.json"
        if cfgd.exists():
            await api.upload("sendDocument", "document", str(cfgd), chat_id=where[0], disable_notification="true")
        note = "📄 Sent"
    elif what == "apply":
        save(ctx, {**s, "step": "apply?"})
    elif what == "apply!":
        note = apply(ctx)
        save(ctx, {**s, "step": "done", "applied": time.time()})
        return (f"{note}\n\nThe persona already talks the new way (files are re-read by themselves). "
                "Check 📏 Similarity after a day of chats.", [[B("‹ Menu", "main")]]), "✅ Applied"
    elif what == "drop":
        if _task and not _task.done():
            _task.cancel()
        d = s.get("dir")
        if d and Path(d).is_dir() and Path(d).resolve().is_relative_to(_root(ctx).resolve()):
            shutil.rmtree(d, ignore_errors=True)
        ctx.db.delete(KEY)
        from core.debug.panel import scr_main
        return scr_main(ctx), "🗑 Thrown away"
    return screen(ctx), note
