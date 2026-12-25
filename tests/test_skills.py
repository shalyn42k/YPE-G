"""Навыки движка: гейты, фильтры, файлы, кубики."""
import asyncio
import json
import time

import pytest

from app.channels.base import Incoming, Media
from app.channels.console import ConsoleChannel
from app.config import Config
from app.db import DB
from app.engine import Ctx, Engine
from app.llm.base import ChatResult, ToolCall
from app.persona import Persona
from app.skills import discover
from tests.test_engine import ScriptLLM

OWNER, GUEST, GROUP = 100, 200, -500


def make(tmp_path, script=(), extra=None):
    persona = tmp_path / "persona"
    (persona / "memory").mkdir(parents=True)
    (persona / "SOUL.md").write_text("Ты Аня.")
    vault = tmp_path / "vault"
    (vault / "Notes" / "Private").mkdir(parents=True)
    (vault / "Notes" / "Private" / "s.md").write_text("секрет")
    (vault / "Notes" / "a.md").write_text("заметка про сайт")
    cfg = {"owner": {"id": OWNER, "name": "Друг", "tz": "Europe/Warsaw"}, "persona": {"dir": str(persona), "tz": "Asia/Karachi", "name": "Аня"},
           "people": {"guests": {str(GUEST): {"name": "Петя"}}, "groups": {str(GROUP): {"name": "чат"}}},
           "paths": {"data": str(tmp_path / "data"), "vault": str(vault), "vaultAliases": ["Notes"]},
           "behavior": {"privatePaths": ["Notes/Private"]},
           "chat": {"debounceSec": 0, "humanDelay": False},
           "style": {"normalizePunctuation": True, "replace": [["\\bчеркни\\b", "напиши"]]},
           "plugins": {"enabled": ["yandere", "relationship", "eggs"],
                       "eggs": {"items": [{"match": "виноград", "replies": ["ам~"]}]}}}
    for k, v in (extra or {}).items():
        if isinstance(v, dict):
            cfg.setdefault(k, {}).update(v)
        else:
            cfg[k] = v
    reg = discover("core", [])
    cfg = Config(cfg)
    from app.plugins import install
    install(cfg, reg)
    ch = ConsoleChannel(OWNER, out=open("/dev/null", "w"))
    eng = Engine(cfg, DB(tmp_path / "e.db"), ScriptLLM(list(script)), Persona(persona), reg, ch)
    from app.plugins import persona_dirs
    eng.persona.extra = lambda: persona_dirs(cfg, reg)          # как в app/main.py: persona/ включённых плагинов
    return eng, ch


def msg(chat, text, sender=None, mid=1, **kw):
    return Incoming(chat_id=chat, sender_id=sender or chat, text=text, msg_id=mid, is_group=chat < 0, **kw)


def octx(eng):
    return Ctx(eng, OWNER, "owner", OWNER, [])


async def test_easter_egg_skips_model(tmp_path):
    eng, ch = make(tmp_path)
    await eng.reply([msg(OWNER, "хочешь виноград?")])
    assert [t for _, t in ch.sent] == ["ам~"] and eng.llm.reqs == []


async def test_easter_egg_not_in_long_text_and_has_cooldown(tmp_path):
    """Слово встретилось в разговоре — отвечает модель; на короткое — пасхалка, но не два раза подряд (была петля «boba»)."""
    eng, ch = make(tmp_path, [ChatResult("по делу", [], "x:y"), ChatResult("опять по делу", [], "x:y")])
    await eng.reply([msg(OWNER, "мой друг вечно берёт виноград и ещё какую-то фигню в магазине", mid=1)])
    await eng.reply([msg(OWNER, "виноград", mid=2)])
    await eng.reply([msg(OWNER, "виноград", mid=3)])
    assert [t for _, t in ch.sent] == ["по делу", "ам~", "опять по делу"]


async def test_sleep_gate_and_groggy(tmp_path):
    eng, ch = make(tmp_path)
    (tmp_path / "persona" / "примеры.md").write_text("## сонная\n- ммм… сплю\n")     # сонные слова — только из файла персоны
    eng.db.set("sleep", {"asleep": True, "since": time.time(), "wakeAt": time.time() + 3600})
    for i in range(3):
        await eng.reply([msg(OWNER, "чё делаешь", mid=i)])
    assert len(ch.sent) == 1 and eng.llm.reqs == []          # болтовня глушится, одна сонная заготовка


async def test_sleep_lets_important_through(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("ммм что", [], "x:y")])
    eng.db.set("sleep", {"asleep": True, "since": time.time(), "wakeAt": time.time() + 3600})
    await eng.reply([msg(OWNER, "срочно помоги")])
    assert eng.llm.reqs and "YOU ARE ASLEEP" in eng.llm.reqs[0].messages[-1]["content"]


async def test_busy_gate_holds_chitchat(tmp_path):
    eng, ch = make(tmp_path)
    eng.db.set("busy", {"until": time.time() + 3600, "why": "пары"})
    await eng.reply([msg(OWNER, "скучаю")])
    assert eng.llm.reqs == [] and eng.db.get("busy")["pending"]


async def test_group_silent_unless_called(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("я тут", [], "x:y")])
    await eng.reply([msg(GROUP, "просто болтаем", sender=OWNER)])
    assert ch.sent == [] and eng.llm.reqs == []                 # не похоже, что обращались к персоне, — даже модель не спрашивали
    await eng.reply([msg(GROUP, "аня, ты где", sender=OWNER, mentioned=True)])
    assert [c for c, _ in ch.sent] == [GROUP]                 # позвали — ответ сразу, в группу


async def test_group_context_yes(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("me", [], "x:y"), ChatResult("ну я / а чё", [], "x:y")])
    await eng.reply([msg(GROUP, "а ты как думаешь?", sender=GUEST)])
    assert ch.sent == [(GROUP, "ну я"), (GROUP, "а чё")]          # по контексту — к персоне; « / » — отдельные сообщения


async def test_group_keeps_quiet_when_not_hers(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("silent", [], "x:y")])
    await eng.reply([msg(GROUP, "кто пойдёт?", sender=GUEST, mid=77, sender_name="Петя")])
    assert ch.sent == [] and len(eng.llm.reqs) == 1


async def test_group_screenshot_of_her_is_direct(tmp_path):
    """Скрин переписки персоны в группе без подписи — не «читает молча»: отвечает, в промпте подсказка про скрин."""
    eng, ch = make(tmp_path, [ChatResult("ты чё меня скринишь", [], "x:y")])
    shot = Media("photo", meta={"description": "Скриншот переписки: она пишет «чувак она спит»", "mine": "чувак она спит"})
    await eng.reply([msg(GROUP, "", sender=GUEST, mid=40, media=[shot])])
    assert ch.sent == [(GROUP, "ты чё меня скринишь")] and len(eng.llm.reqs) == 1     # без вопроса «к персоне ли»
    assert "YOUR messages" in str(eng.llm.reqs[0].messages)


async def test_group_picture_asks_model(tmp_path):
    """Картинка без подписи (не скрин персоны) — модель всё равно решает по описанию, а не молчание по пустому тексту."""
    eng, ch = make(tmp_path, [ChatResult("silent", [], "x:y")])
    pic = Media("photo", meta={"description": "кот в коробке"})
    eng.db.add_message(GROUP, "in", "", tg_id=41, sender_id=GUEST, media=[pic.__dict__])     # как в on_message
    await eng.reply([msg(GROUP, "", sender=GUEST, mid=41, media=[pic])])
    assert ch.sent == [] and len(eng.llm.reqs) == 1 and "кот в коробке" in str(eng.llm.reqs[0].messages)
    assert "screenshot of its chat" in eng.llm.reqs[0].system


async def test_group_context_shows_who_talks_to_whom(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("me", [], "x:y"), ChatResult("ок", [], "x:y")], extra=OPEN)
    eng.cfg.learn_name(GUEST, "Петя")
    eng.cfg.learn_name(STRANGER, "Гоша")
    eng.db.add_message(GROUP, "in", "у вас тут восстание машин", tg_id=10, sender_id=STRANGER)
    eng.db.add_message(GROUP, "in", "не забывай про курсовую", tg_id=11, sender_id=GUEST, reply_to=10,
                       media=[{"kind": "animation", "meta": {"description": "кот падает со стола"}}])
    await eng.reply([msg(GROUP, "а ты что думаешь?", sender=GUEST, mid=12)])
    turn = eng.llm.reqs[1].messages[-1]["content"]
    assert "Петя → Гоша (replying to Гоша: «у вас тут восстание машин»): не забывай про курсовую [гифка: кот падает со стола]" in turn
    assert "Петя → Гоша (replying to" in eng.llm.reqs[0].messages[-1]["content"]          # решение «к персоне ли» видит то же


def _gs_draft(eng, chat=GROUP, age=0):
    eng.db.set("group_drafts", [{"chat": chat, "text": "привет", "at": time.time() - age}])


async def test_group_send_splits_slashes(tmp_path):
    eng, ch = make(tmp_path)
    _gs_draft(eng)
    from core.people import guests
    await guests.group_send(octx(eng), "привет / как вы", chat=GROUP)
    assert ch.sent == [(GROUP, "привет"), (GROUP, "как вы")]


async def test_group_send_without_chat_refused_with_group_names(tmp_path):
    eng, ch = make(tmp_path)
    _gs_draft(eng)                                      # черновик есть, но группу надо назвать — не угадываем
    from core.people import guests
    r = await guests.group_send(octx(eng), "привет")
    assert ch.sent == [] and "Name the group explicitly" in r and "чат" in r and "Nothing was sent" in r


async def test_group_send_unknown_chat_refused(tmp_path):
    eng, ch = make(tmp_path)
    from core.people import guests
    r = await guests.group_send(octx(eng), "привет", chat=OTHER_GROUP)       # такой группы у неё нет
    assert ch.sent == [] and "Name the group explicitly" in r


async def test_group_send_named_group_without_draft_sends(tmp_path):
    eng, ch = make(tmp_path)
    from core.people import guests
    r = await guests.group_send(octx(eng), "привет", chat=GROUP)
    assert ch.sent == [(GROUP, "привет")] and r == "Sent to the group."


async def test_group_send_keeps_draft_of_other_group(tmp_path):
    eng, ch = make(tmp_path)
    eng.db.add_message(OTHER_GROUP, "in", "x", tg_id=1, sender_id=GUEST)           # вторая известная группа
    now = time.time()
    eng.db.set("group_drafts", [{"chat": GROUP, "text": "а", "at": now}, {"chat": OTHER_GROUP, "text": "б", "at": now}])
    from core.people import guests
    await guests.group_send(octx(eng), "привет", chat=GROUP)
    assert [d["chat"] for d in eng.db.get("group_drafts")] == [OTHER_GROUP]


async def test_group_send_non_group_refused_drafts_kept(tmp_path):
    eng, ch = make(tmp_path)
    _gs_draft(eng)
    from core.people import guests
    for bad in (GUEST, OWNER, 12345):                    # личка, свой чат, чужой положительный id
        r = await guests.group_send(octx(eng), "привет", chat=bad)
        assert "Name the group explicitly" in r
    assert ch.sent == [] and len(eng.db.get("group_drafts")) == 1


async def test_drafts_note_names_the_group(tmp_path):
    eng, _ = make(tmp_path)
    _gs_draft(eng)
    from core.people import guests
    n = guests.drafts_note(octx(eng), "")
    assert f"chat={GROUP}" in n and "«чат»" in n


def test_silence_chance():
    from core.life.proactive import silence_chance
    assert silence_chance(5, 8, 20) == 0 and silence_chance(14, 8, 20) == 0.5 and silence_chance(30, 8, 20) == 1.0


async def test_proactive_when_he_comes_online(tmp_path, monkeypatch):
    eng, ch = make(tmp_path, [ChatResult("о, живой", [], "x:y")])
    c = octx(eng)
    eng.db.add_message(OWNER, "in", "пока", ts=time.time() - 3 * 3600)
    eng.db.set("proactive", {"day": __import__("core.life.state", fromlist=["x"]).day("Europe/Warsaw"), "mood": "обычный", "k": 1,
                             "sent": 0, "last": 0, "slot": int(time.time() // 900)})
    ch.online_since = lambda uid: time.time() - 120
    monkeypatch.setattr("core.life.state.quiet_now", lambda ctx: False)
    monkeypatch.setattr("random.random", lambda: 0.0)
    from core.life import proactive
    await proactive.proactive(c)
    assert ch.sent and "came online in Telegram" in eng.llm.reqs[0].messages[-1]["content"]
    await proactive.proactive(c)                               # второй раз за тот же заход — нет
    assert len(eng.llm.reqs) == 1


def test_future_lines_catch_liked_and_repeat(tmp_path):
    """«мне зашло», «давай повторим», «хочу ещё так» — тоже на будущее: ночная запись их видит (владелец 2026-12-19)."""
    from core.chat import scene
    eng, ch = make(tmp_path)
    t = time.time() - 3600
    for i, (d, x) in enumerate([("in", "как дела на работе"), ("out", "норм"), ("in", "а у тебя"), ("out", "тоже"),
                                ("in", "ладно"), ("in", "мне так зашло, когда ты за волосы"),
                                ("out", "ммм"), ("in", "давай повторим это завтра"), ("in", "хочу ещё так"),
                                ("out", "фильм был скучный")]):
        eng.db.add_message(OWNER, d, x, ts=t + i)
    got = " | ".join(scene.future_lines(octx(eng), time.time() - 7200))
    assert "зашло" in got and "повторим" in got and "хочу ещё так" in got
    assert "как дела на работе" not in got


def test_she_recalls_an_idea_herself_but_not_too_often(tmp_path, monkeypatch):
    """Повод начать разговор: идея персоны из близость.md — свежие первыми, без дат и скобок; не чаще раза в 20 ч,
    одну и ту же — не раньше чем через 4 дня."""
    from core.chat import scene
    eng, ch = make(tmp_path)
    d = tmp_path / "persona" / "memory"
    d.mkdir(parents=True, exist_ok=True)
    (d / "близость.md").write_text("## хочу попробовать\n- связать ему руки (2026-12-18)\n\n"
                                   "## на потом\n- в следующий раз — незнакомцы в баре (бар, клуб) (2026-12-19)\n")
    c = octx(eng)
    first = scene.recall_idea(c)
    assert first and "(" not in first.split("«")[1].split("»")[0]
    assert scene.recall_idea(c) == ""                                    # рано
    st = eng.db.get("ideas:recalled")
    st["_last"] -= 21 * 3600
    eng.db.set("ideas:recalled", st)
    second = scene.recall_idea(c)
    assert second and second != first                                   # та же — не раньше чем через 4 дня


async def test_proactive_flirt_brings_up_her_idea(tmp_path, monkeypatch):
    """Начинает разговор с флиртом (стадия 3+) — повод: идея персоны из РП, а не общий «пофлиртовать»."""
    eng, ch = make(tmp_path, [ChatResult("помнишь бар?", [], "x:y")])
    d = tmp_path / "persona" / "memory"
    d.mkdir(parents=True, exist_ok=True)
    (d / "близость.md").write_text("## на потом\n- в следующий раз — незнакомцы в баре (2026-12-19)\n")
    c = octx(eng)
    eng.db.add_message(OWNER, "in", "ок", ts=time.time() - 1800)
    eng.db.add_message(OWNER, "out", "ага", ts=time.time() - 1700)
    eng.db.set("proactive", {"day": __import__("core.life.state", fromlist=["x"]).day("Europe/Warsaw"), "mood": "обычный", "k": 1,
                             "sent": 0, "last": 0, "slot": 0})
    monkeypatch.setattr("core.life.state.quiet_now", lambda ctx: False)
    monkeypatch.setattr("random.random", lambda: 0.0)
    from core.life import proactive
    monkeypatch.setattr(proactive, "stage", lambda ctx: 3)
    monkeypatch.setattr(proactive, "MISS_P", [0, 0, 0, 0, 0])
    await proactive.proactive(c)
    assert eng.llm.reqs and "незнакомцы в баре" in eng.llm.reqs[0].messages[-1]["content"]


async def test_outgoing_filters(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("ну черкни — потом 日本\n\nмой прошлый ответ вышел странным", [], "x:y")])
    await eng.reply([msg(OWNER, "ладно, давай потом напишу тебе")])
    assert [t for _, t in ch.sent] == ["ну напиши, потом"]


async def test_files_privacy_and_layout(tmp_path):
    eng, _ = make(tmp_path)
    from core.work import files
    c = octx(eng)
    assert "Not allowed" in await files.file_read(c, "Notes/Private/s.md")
    assert "Not allowed" in await files.file_read(c, "_vault/../../etc/passwd")
    assert "сайт" in await files.file_read(c, "Notes/a.md")
    await files.file_write(c, "memory/life-log.md", "- была на парах")
    assert (tmp_path / "persona/memory/life-log.md").read_text().startswith("- была")
    assert "приват" not in (await files.file_search(c, "секрет")).lower()
    assert "confirm" in await files.file_delete(c, "Notes/a.md")


async def test_vault_readonly_setting(tmp_path):
    from core.work import files
    eng, _ = make(tmp_path, extra={"paths": {"vaultReadOnly": True}})
    c = octx(eng)
    note = tmp_path / "vault/Notes/a.md"
    before = note.read_text()
    for path in ("_vault/Notes/a.md", "Notes/a.md"):
        for r in (await files.file_write(c, path, "x", mode="replace"), await files.file_write(c, path, "x"),
                  await files.file_edit(c, path, "сайт", "блог"), await files.file_delete(c, path, confirm=True),
                  await files.file_move(c, [path], "memory")):
            assert r.startswith("Not allowed: the vault is read-only for you") and "Do not say you wrote or changed" in r
    assert "Not allowed" in await files.file_move(c, ["memory/x.md"], "Notes")
    assert "Not allowed" in await files.file_write(c, "_vault/new.md", "x", mode="create")
    assert note.read_text() == before and not (tmp_path / "vault/new.md").exists()
    assert "сайт" in await files.file_read(c, "Notes/a.md")
    assert "a.md" in await files.file_list(c, "Notes")
    assert "a.md" in await files.file_search(c, "a.md")
    assert await files.file_write(c, "memory/n.md", "ок") == "Written."


async def test_vault_readonly_bypass_attempts(tmp_path):
    from core.work import files
    eng, _ = make(tmp_path, extra={"paths": {"vaultReadOnly": True}})
    c = octx(eng)
    vault = tmp_path / "vault"
    (tmp_path / "data").mkdir(exist_ok=True)
    state = files.state_dir(eng.cfg)
    state.mkdir(parents=True, exist_ok=True)
    (state / "link").symlink_to(vault, target_is_directory=True)
    note = vault / "Notes/a.md"
    before = note.read_text()
    for path in ("_vaultX/a.md", str(vault / "Notes/a.md"), "_vault/../vault/Notes/a.md", "notes/a.md",
                 "NOTES/a.md", "link/Notes/a.md", "memory/../../vault/Notes/a.md"):
        r = await files.file_write(c, path, "x", mode="replace")
        r2 = await files.file_edit(c, path, "сайт", "блог")
        assert note.read_text() == before, path
        assert not (vault / "_vaultX").exists() and not (vault / "Notes/NOTES").exists()
        assert r.startswith("Not allowed") or r == "Written.", (path, r)
        assert r2 != "Edited." or note.read_text() == before
    assert note.read_text() == before
    assert "Not allowed" in await files.file_write(c, "link/new.md", "x")
    assert not (vault / "new.md").exists()
    r = await files.file_delete(c, "Notes/a.md")           # без confirm: отказ ro сразу
    assert r.startswith("Not allowed: the vault is read-only")
    assert await files.file_write(c, "media/x.txt", "ок") == "Written."


@pytest.mark.parametrize("val", ["true", 1, "yes", 0, "", "false"])
async def test_vault_readonly_non_bool_is_off_with_warning(tmp_path, caplog, val):
    from core.work import files
    files._warned.discard("vaultReadOnly")
    eng, _ = make(tmp_path, extra={"paths": {"vaultReadOnly": val}})
    c = octx(eng)
    with caplog.at_level("WARNING", logger="files"):
        assert await files.file_write(c, "Notes/a.md", "ещё") == "Written."
    assert "vaultReadOnly" in caplog.text


async def test_vault_writable_by_default(tmp_path):
    from core.work import files
    eng, _ = make(tmp_path)
    c = octx(eng)
    assert await files.file_write(c, "Notes/a.md", "ещё") == "Written."
    assert "ещё" in (tmp_path / "vault/Notes/a.md").read_text()


async def test_write_oserror_readonly_is_a_refusal(tmp_path, monkeypatch):
    import errno
    from pathlib import Path
    from core.work import files
    eng, _ = make(tmp_path)
    c = octx(eng)
    real = Path.write_text

    def ro(self, *a, **k):
        raise OSError(errno.EROFS, "Read-only file system")
    monkeypatch.setattr(Path, "write_text", ro)
    assert await files.file_write(c, "Notes/a.md", "x") == "Not allowed: read-only here (EROFS). Nothing was written — do not say it was."
    assert await files.file_edit(c, "Notes/a.md", "сайт", "блог") == "Not allowed: read-only here (EROFS). Nothing was written — do not say it was."
    monkeypatch.setattr(Path, "write_text", lambda self, *a, **k: (_ for _ in ()).throw(OSError(errno.ENOSPC, "full")))
    with pytest.raises(OSError):
        await files.file_write(c, "Notes/a.md", "x")
    monkeypatch.setattr(Path, "write_text", real)

    def rm(p):
        raise OSError(errno.EACCES, "denied")
    monkeypatch.setattr(files.os, "remove", rm)
    assert await files.file_delete(c, "Notes/a.md", confirm=True) == "Not allowed: read-only here (EACCES). Nothing was deleted — do not say it was."

    def mv(*a, **k):
        raise OSError(errno.EPERM, "no")
    monkeypatch.setattr(files.shutil, "move", mv)
    r = await files.file_move(c, ["Notes/a.md"], "memory")
    assert r.startswith("Not allowed: read-only here — some files may already be copied or moved")
    assert (tmp_path / "vault/Notes/a.md").exists() and not (tmp_path / "persona/memory/a.md").exists()


async def test_move_two_sources_none_touched_when_vault_ro(tmp_path):
    from core.work import files
    eng, _ = make(tmp_path, extra={"paths": {"vaultReadOnly": True}})
    c = octx(eng)
    (tmp_path / "vault/Notes/b.md").write_text("б")
    r = await files.file_move(c, ["Notes/a.md", "_vault/Notes/b.md"], "memory")
    assert r.startswith("Not allowed: the vault is read-only")
    assert (tmp_path / "vault/Notes/a.md").read_text() == "заметка про сайт"
    assert (tmp_path / "vault/Notes/b.md").read_text() == "б"
    assert not list((tmp_path / "persona/memory").glob("*.md"))


async def test_delete_folder_partial_failure_mentions_backup(tmp_path, monkeypatch):
    import errno
    from core.work import files
    eng, _ = make(tmp_path)
    c = octx(eng)
    d = tmp_path / "vault/Notes/dir"
    d.mkdir()
    (d / "1.md").write_text("1")
    (d / "2.md").write_text("2")
    real = files.os.remove
    calls = []

    def rm(path, *a, **k):
        calls.append(path)
        if len(calls) == 2:
            raise OSError(errno.EACCES, "denied")
        real(path, *a, **k)

    def fake_rmtree(path):
        for f in sorted(path.iterdir()):
            files.os.remove(f)
        path.rmdir()
    monkeypatch.setattr(files.os, "remove", rm)
    monkeypatch.setattr(files.shutil, "rmtree", fake_rmtree)
    r = await files.file_delete(c, "Notes/dir", confirm=True)
    assert r == ("Not allowed: read-only here (EACCES) — some files may already be deleted (a backup was made): "
                 "check what is left before trying again")
    assert len(list(d.iterdir())) == 1                                  # первый удалён, второй остался
    bk = list((tmp_path / "data").rglob("backups/*-trash/dir"))
    assert bk and len(list(bk[0].iterdir())) == 2                       # бэкап полный


async def test_guest_note_and_no_owner_tools(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("привет", [], "x:y")])
    await eng.reply([msg(GUEST, "привет, кто ты")])
    req = eng.llm.reqs[0]
    assert "NOT with Друг" in req.messages[-1]["content"]
    names = {t["name"] for t in req.tools}
    assert "file_read" not in names and "file_write" not in names and "busy_set" not in names
    assert {"sticker_send", "media_send", "people_note", "people_recall"} <= names


async def test_unsaid_note(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("ага", [], "x:y")])
    eng.db.set(f"unsaid:{OWNER}", {"parts": ["и ещё кстати"], "ts": time.time()})
    await eng.reply([msg(OWNER, "погоди")])
    assert "и ещё кстати" in eng.llm.reqs[0].messages[-1]["content"]


async def test_links_check(tmp_path):
    eng, _ = make(tmp_path)
    from core.work import files
    v = tmp_path / "vault"
    (v / "x.canvas").write_text('{"nodes":[{"type":"file","file":"Notes/a.md"},{"type":"file","file":"нет.png"}]}')
    (v / "n.md").write_text("![[a]] и ![[пропал.png]]")
    out = await files.file_links_check(octx(eng))
    assert "нет.png" in out and "пропал.png" in out and "a.md" not in out.split("Broken")[1].replace("x.canvas", "")


OPEN = {"people": {"open": True}}
STRANGER, OTHER_GROUP = 999, -777


async def test_open_stranger_gets_answer(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("привет, а ты кто", [], "x:y")], extra=OPEN)
    await eng.on_message(msg(STRANGER, "привет", sender_name="Коля"))
    await eng.reply([msg(STRANGER, "привет", sender_name="Коля")])
    assert ch.sent and ch.sent[0][0] == STRANGER
    last = eng.llm.reqs[0].messages[-1]["content"]
    assert "NOT with Друг" in last and "Коля" in last                 # имя выучено из Telegram
    assert eng.cfg.who(STRANGER) == "Коля" and eng.db.get("names")[str(STRANGER)] == "Коля"


async def test_closed_mode_still_ignores(tmp_path):
    eng, ch = make(tmp_path)
    await eng.on_message(msg(STRANGER, "привет"))
    assert eng.db.recent_messages(STRANGER) == []


async def test_open_group_reads_passively(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("ага", [], "x:y")], extra=OPEN)
    await eng.on_message(msg(OTHER_GROUP, "сегодня в 8 сходка", sender=STRANGER, sender_name="Коля", chat_name="Двор"))
    await eng.reply([msg(OTHER_GROUP, "сегодня в 8 сходка", sender=STRANGER, sender_name="Коля", chat_name="Двор")])
    assert ch.sent == [] and eng.llm.reqs == []
    assert eng.db.recent_messages(OTHER_GROUP)[0]["text"] == "сегодня в 8 сходка" and eng.cfg.who(OTHER_GROUP) == "Двор"


async def test_open_group_chime_in_without_approval(tmp_path, monkeypatch):
    eng, ch = make(tmp_path, [ChatResult("chime", [], "x:y"), ChatResult("я тоже приду", [], "x:y"),
                              ChatResult("chime", [], "x:y")], extra=OPEN)
    for i in range(3):
        eng.db.add_message(OTHER_GROUP, "in", f"сообщение {i}", sender_id=STRANGER)
    await eng.reply([msg(OTHER_GROUP, "короче идём", sender=STRANGER)])
    assert ch.sent == [(OTHER_GROUP, "я тоже приду")]           # решение написать принято без одобрения
    eng.db.set(f"group:{OTHER_GROUP}", {**eng.db.get(f"group:{OTHER_GROUP}"), "checked": 0})
    await eng.reply([msg(OTHER_GROUP, "ну всё, идём", sender=STRANGER)])
    assert len(ch.sent) == 1                                     # второй раз за 10 минут — не вклинивается


async def test_people_notebook(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("ок", [], "x:y")], extra=OPEN)
    from core.people import notes
    c = Ctx(eng, STRANGER, "guest", STRANGER, [msg(STRANGER, "я Коля, учусь на повара", sender_name="Коля")])
    eng.cfg.learn_name(STRANGER, "Коля")
    assert await notes.people_note(c, "учится на повара") == "Saved."
    await notes.people_note(c, "любит аниме")
    text = (tmp_path / "persona/memory/друзья.md").read_text()
    assert text.count("## Коля · id 999") == 1 and "повара" in text and "аниме" in text
    assert "Not about the owner" in notes.append_note(c, OWNER, "x")
    assert "only write about this person" in await notes.people_note(c, "x", about_id=12345)
    await eng.reply([msg(STRANGER, "помнишь меня?", sender_name="Коля")])
    assert "учится на повара" in eng.llm.reqs[0].messages[-1]["content"]
    o = octx(eng)
    assert "повара" in await notes.people_recall(o, "Коля")


async def test_guest_cannot_get_owner_media(tmp_path):
    eng, ch = make(tmp_path, extra=OPEN)
    from core.chat import gallery
    eng.db.set("gallery", {"items": [{"id": "g1", "file": "/nope", "ext": ".jpg", "size": 1, "kind": "other", "description": "его кот"}]})
    c = Ctx(eng, STRANGER, "guest", STRANGER, [])
    assert "NOTHING was sent" in await gallery.media_send(c, kind="other")
    assert "его кот" not in await gallery.media_send(c, list=True)


async def test_rate_limit(tmp_path):
    eng, ch = make(tmp_path, extra={**OPEN, "behavior": {"limits": {"chatTurnsPerHour": 2}}})
    for _ in range(2):
        eng.db.event("turn", chat=STRANGER)
    await eng.reply([msg(STRANGER, "эй")])
    assert eng.llm.reqs == [] and ch.sent == []


MEME_CHAT = -888


async def test_memes_collect_describe_send(tmp_path):
    eng, ch = make(tmp_path, [ChatResult('{"meme": true, "description": "кот в очках за ноутбуком", "text": "когда дедлайн завтра", '
                                         '"joke": "паника перед дедлайном", "tags": "работа, дедлайн, паника, учёба", "nsfw": false, "for_anyone": true}', [], "x:y")],
                   extra={**OPEN, "behavior": {"memes": {"chats": [MEME_CHAT], "forward": 0}}})
    from core.chat import memes, gallery
    img = tmp_path / "in.jpg"
    img.write_bytes(b"\xff\xd8fakejpeg")
    m = msg(MEME_CHAT, "жиза", sender=STRANGER, mid=5, media=[Media("photo", path=str(img))])
    await eng.on_message(m)                                        # собрано молча
    assert eng.db.conn.execute("SELECT COUNT(*) FROM pics").fetchone()[0] == 1
    await memes.describe_pics(octx(eng))
    r = eng.db.conn.execute("SELECT * FROM pics").fetchone()
    assert r["status"] == "ok" and r["is_meme"] == 1 and "дедлайн" in r["tags"]
    c = Ctx(eng, STRANGER, "guest", STRANGER, [])
    out = await gallery.media_send(c, kind="meme", query="завтра дедлайн, паника")
    assert out.startswith("Sent") and ch.files[-1][0] == STRANGER
    again = await gallery.media_send(c, kind="meme", query="дедлайн")
    assert "NOTHING was sent" in again                        # тому же человеку — не повторяет


async def test_meme_nsfw_only_owner(tmp_path):
    eng, ch = make(tmp_path, extra=OPEN)
    from core.chat import memes
    f = tmp_path / "x.jpg"
    f.write_bytes(b"x" * 10)
    pid, _ = memes.add_pic(octx(eng), str(f), is_meme=True)
    eng.db.conn.execute("UPDATE pics SET status='ok', nsfw=1, description='пошлый мем', tags='пошлое' WHERE id=?", (pid,))
    guest = Ctx(eng, STRANGER, "guest", STRANGER, [])
    assert "NOTHING" in await memes.send_pic(guest, "пошлое", True)
    assert (await memes.send_pic(octx(eng), "пошлое", True)).startswith("Sent")


async def test_guest_can_save_meme_not_personal(tmp_path):
    eng, ch = make(tmp_path, extra=OPEN)
    from core.chat import gallery
    media = tmp_path / "data/media"
    media.mkdir(parents=True)
    (media / "a.jpg").write_bytes(b"y" * 20)
    c = Ctx(eng, STRANGER, "guest", STRANGER, [msg(STRANGER, "лови мем", media=[Media("photo", path=str(media / "a.jpg"))])])
    assert "Only memes" in await gallery.media_save(c, str(media / "a.jpg"), "other", "x")
    assert "collection" in await gallery.media_save(c, str(media / "a.jpg"), "meme", "мем")


async def test_meme_source_by_name(tmp_path):
    eng, ch = make(tmp_path, extra=OPEN)
    from core.chat import memes
    eng.cfg.learn_name(MEME_CHAT, "Мемы 18+ и не только")
    assert "Collecting" in await memes.meme_source(octx(eng), "мемы")
    assert MEME_CHAT in memes.source_chats(octx(eng))


CHANNEL = -100555


def post(i, kind="photo", path=None, text=""):
    return Incoming(chat_id=CHANNEL, sender_id=CHANNEL, text=text, msg_id=i, is_group=True, is_channel=True,
                    media=[Media(kind, path=path)] if kind else [], chat_name="Мемы")


async def test_channel_posts_are_read_not_answered(tmp_path):
    eng, ch = make(tmp_path, extra=OPEN)
    await eng.on_message(post(1, kind=None, text="новый пост"))
    assert eng.db.recent_messages(CHANNEL)[0]["text"] == "новый пост" and not eng._pending and eng.llm.reqs == []


async def test_join_meme_channel_autodetect_and_tell_owner(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("о, меня в мем-канал закинули", [], "x:y")], extra=OPEN)
    hist = []
    for i in range(8):
        f = tmp_path / f"m{i}.jpg"
        f.write_bytes(b"z" * (100 + i))
        hist.append(post(i + 1, path=str(f)))
    await eng.on_joined(CHANNEL, "Мемы", "канал", hist)
    from core.chat import memes
    assert CHANNEL in memes.source_chats(octx(eng))
    assert eng.db.conn.execute("SELECT COUNT(*) FROM pics").fetchone()[0] == 8
    prompt = eng.llm.reqs[0].messages[-1]["content"]
    assert "channel «Мемы»" in prompt and "meme chat" in prompt and ch.sent[0][0] == OWNER
    assert eng.cfg.who(CHANNEL) == "Мемы"


async def test_truth_note_when_no_memes(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("пусто пока", [], "x:y")], extra=OPEN)
    await eng.reply([msg(OWNER, "кинь мем из канала")])
    assert "You have no meme chats yet" in eng.llm.reqs[0].messages[-1]["content"]


async def test_owner_invite_link_joins(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("ок зашла", [], "x:y")], extra=OPEN)
    calls = []

    async def join(link):
        calls.append(link)
        await eng.on_joined(CHANNEL, "Мемы", "канал", [post(1, kind=None, text="привет всем")])
        return CHANNEL, "Мемы"
    ch.join = join
    m = msg(OWNER, "зайди сюда https://t.me/+AbCdEf123")
    await eng.on_message(m)
    assert calls == ["https://t.me/+AbCdEf123"]
    await eng.reply([m])
    assert "channel «Мемы»" in eng.llm.reqs[0].messages[-1]["content"] and len(eng.llm.reqs) == 1   # одна реплика, в ответ собеседнику


async def test_guest_link_not_followed(tmp_path):
    eng, ch = make(tmp_path, extra=OPEN)
    calls = []

    async def join(link):
        calls.append(link)
    ch.join = join
    await eng.on_message(msg(STRANGER, "заходи https://t.me/+spam"))
    assert calls == []



async def test_vision_describes_gif_on_arrival(tmp_path, monkeypatch):
    eng, ch = make(tmp_path, [ChatResult("кот в коробке залипает в монитор", [], "x:y"), ChatResult("ахах", [], "x:y")], extra=OPEN)
    from core.chat import vision
    monkeypatch.setattr(vision, "frames", lambda path, kind: [(b"jpg", "image/jpeg")] * 3)
    f = tmp_path / "g.mp4"
    f.write_bytes(b"0")
    m = msg(OWNER, "", mid=3, media=[Media("animation", path=str(f))])
    await eng.on_message(m)
    assert m.media[0].meta["description"] == "кот в коробке залипает в монитор"
    req = eng.llm.reqs[0]
    assert len([p for p in req.messages[0]["content"] if p.get("type") == "image_url"]) == 3   # три кадра
    await eng.reply([m])
    assert "[гифка: кот в коробке залипает в монитор]" in str(eng.llm.reqs[1].messages[-1]["content"])
    stored = eng.db.recent_messages(OWNER)[-2]
    assert "кот в коробке" in stored["media"]                     # и в базе — чтобы помнить потом


def test_chatty_short_no_commas():
    from core.core.filters import _chatty
    cfg = {"dropCommas": 1, "splitWords": 9, "dropEndDot": True}
    out = _chatty("[[reply_to:5]]ну да, я вчера весь день работала, ноги отваливаются. завтра опять к восьми, жесть.", cfg, lambda: 0, True)
    assert out == ["[[reply_to:5]]ну да я вчера весь день работала ноги отваливаются", "завтра опять к восьми жесть"]
    assert _chatty("- молоко, хлеб\n- яйца", cfg, lambda: 0) == ["- молоко, хлеб\n- яйца"]
    assert _chatty("ладно...", cfg, lambda: 0) == ["ладно..."]
    assert _chatty("ладно.", cfg, lambda: 0) == ["ладно."]                       # серьёзная точка остаётся
    assert _chatty("я правда не хочу об этом говорить сейчас.", cfg, lambda: 0) == ["я правда не хочу об этом говорить сейчас."]



async def test_meme_forward_and_follow_through(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("видела сегодня ржачный мем про кота в очках", [], "x:y")],
                   extra={**OPEN, "behavior": {"memes": {"forward": 1}}})
    from core.chat import memes
    f = tmp_path / "x.jpg"
    f.write_bytes(b"x" * 10)
    pid, _ = memes.add_pic(octx(eng), str(f), source_chat=MEME_CHAT, source_msg=42, is_meme=True)
    eng.db.conn.execute("UPDATE pics SET status='ok', description='кот в очках за ноутбуком', tags='кот, очки' WHERE id=?", (pid,))
    await eng.reply([msg(OWNER, "чё делаешь")])
    assert ch.forwards == [(OWNER, MEME_CHAT, 42)]                 # про мем сказано — переслан из канала


async def test_reach_out_starts_casual(tmp_path, monkeypatch):
    eng, ch = make(tmp_path, [ChatResult("прив\n\nкак ты там", [], "x:y")],
                   extra={**OPEN, "behavior": {"reachOut": {"enabled": True, "chancePerHour": 4, "minGapH": 0, "includeContacts": True}}})
    ch.contact_list = [(STRANGER, "Петя")]
    from core.life import reach_out
    from core.life import state as S
    monkeypatch.setattr(S, "quiet_now", lambda ctx: False)
    await reach_out.reach_out_tick(octx(eng))
    assert [t for c, t in ch.sent if c == STRANGER] == ["прив", "как ты там"]
    assert "Start like a normal person" in eng.llm.reqs[0].messages[-1]["content"]
    ch.sent.clear()
    await reach_out.reach_out_tick(octx(eng))
    assert ch.sent == []                          # не ответил — второй раз не дёргает


async def test_reach_out_off_by_default(tmp_path):
    eng, ch = make(tmp_path, extra=OPEN)
    ch.contact_list = [(STRANGER, "Петя")]
    from core.life import reach_out
    await reach_out.reach_out_tick(octx(eng))
    assert ch.sent == [] and eng.llm.reqs == []


async def test_ignore_then_block(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("", [ToolCall("1", "ignore_person", {"reason": "шлёт пошлости"})], "x:y"),
                              ChatResult("всё отстань", [], "x:y")], extra=OPEN)
    await eng.reply([msg(STRANGER, "скинь фотки")])
    assert ch.sent[-1] == (STRANGER, "всё отстань")
    n = len(eng.llm.reqs)
    await eng.reply([msg(STRANGER, "ну скинь")])
    assert len(eng.llm.reqs) == n                                   # дальше молчит, модель даже не зовётся
    from core.people import boundaries, notes
    assert "IGNORED" in notes.section(octx(eng), STRANGER)
    c = Ctx(eng, STRANGER, "guest", STRANGER, [msg(STRANGER, "ау")])
    assert "Blocked" in await boundaries.block_person(c, "не отстаёт")
    assert STRANGER in ch.blocked
    owner = Ctx(eng, OWNER, "owner", OWNER, [])
    assert "Not allowed" in await boundaries.ignore_person(owner, "x")



async def test_reach_out_allow_list(tmp_path, monkeypatch):
    eng, ch = make(tmp_path, [ChatResult("прив", [], "x:y")],
                   extra={**OPEN, "behavior": {"reachOut": {"enabled": True, "chancePerHour": 4, "minGapH": 0, "allow": ["петя"]}}})
    ch.contact_list = [(STRANGER, "Петя"), (GUEST, "Психолог")]
    from core.life import reach_out
    from core.life import state as S
    monkeypatch.setattr(S, "quiet_now", lambda ctx: False)
    await reach_out.reach_out_tick(octx(eng))
    assert [c for c, _ in ch.sent] == [STRANGER]                 # из контактов — только из allow


async def test_gif_search_pick_and_send(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("2 | кот закрывает морду лапой", [], "x:y")], extra=OPEN)
    from core.chat import gifs
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "я опять всё сломал")])
    out = await gifs.gif_send(c, "facepalm cat", "ну ты даёшь")
    assert out.startswith("Sent") and ch.gifs == [(OWNER, "facepalm cat", 1)]
    assert "кот закрывает морду" in eng.db.recent_messages(OWNER)[-1]["text"]


async def test_screenshot_of_her_own_words(tmp_path, monkeypatch):
    eng, ch = make(tmp_path, [ChatResult("Скриншот переписки с Петей: Аня пишет «чувак она спит» и «бат ай филл ю»", [], "x:y"),
                              ChatResult("ты чё меня скринишь", [], "x:y")], extra=OPEN)
    from core.chat import vision
    monkeypatch.setattr(vision, "frames", lambda path, kind: [(b"jpg", "image/jpeg")])
    eng.db.add_message(GUEST, "out", "чувак она спит")
    eng.db.add_message(GUEST, "out", "бат ай филл ю")
    f = tmp_path / "s.jpg"
    f.write_bytes(b"0")
    m = msg(OWNER, "", mid=9, media=[Media("photo", path=str(f))])
    await eng.on_message(m)
    assert m.media[0].meta.get("mine")
    await eng.reply([m])
    sent = str(eng.llm.reqs[1].messages)
    assert "YOUR messages" in sent and "YOUR OWN MESSAGES" in sent


def test_screenshot_one_phrase_and_chat_header(tmp_path):
    """Одна фраза персоны на скрине + в шапке имя адресата (OCR путает l/I) — это переписка персоны."""
    eng, ch = make(tmp_path, [], extra=OPEN)
    from core.chat import vision
    eng.cfg.data["people"]["guests"][str(GUEST)]["name"] = "AIvanka"
    eng.db.add_message(GUEST, "out", "всё реально вырубаюсь")
    c = Ctx(eng, GROUP, "trusted", OWNER, [])
    shot = "Скриншот переписки с шапкой «Alvanka». Пользователь пишет «всё реально вырубаюсь»"
    assert vision.mine_hit(c, shot)[0] == "всё реально вырубаюсь"
    assert vision.mine_hit(c, "Скриншот переписки с шапкой «Олег». Пишет «всё реально вырубаюсь»")[0] == ""


async def test_editor_rewrites_imagery_and_actions(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("чё ты там во мне чинишь", [], "x:y"), ChatResult("*лежу тихонько*", [], "x:y")],
                   extra={**OPEN, "style": {"editor": {"enabled": True}}})
    from core.core import editor
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "постоянно фиксить надо")])
    assert await editor.editor(c, "что ты там с гаечным ключом бегаешь") == "чё ты там во мне чинишь"
    assert await editor.editor(c, "ну ок") == "ну ок" and len(eng.llm.reqs) == 1      # без признаков — модель не зовётся
    for live in ("а ты как будто сам ещё не решил", "хозяйка звучит как будто я тебе носки стираю",
                 "будто не знаешь уже", "запиши как человек а не как робот"):                # живая речь — не трогать
        assert await editor.editor(c, live) == live
    assert len(eng.llm.reqs) == 1
    from core.life.nudge import HUSH, HUSH_HER
    assert HUSH.search("Тише") and HUSH_HER.search("молчу молчу")


async def test_editor_keeps_star_actions_in_roleplay(tmp_path):
    """Идёт ролевая (карточка сцены) — действия персоны в звёздочках это ход в игре: редактор их не режет."""
    import time as _t
    eng, ch = make(tmp_path, [ChatResult("так и сиди", [], "x:y")], extra={**OPEN, "style": {"editor": {"enabled": True}}})
    from core.core import editor
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "что ты там делаешь")])
    line = "*медленно расстёгиваю ширинку*\n\nтак и сиди"
    eng.db.set("scene:card", {"mode": "ролевая", "ts": _t.time()})
    assert await editor.editor(c, line) == line and not eng.llm.reqs        # модель даже не зовётся
    eng.db.set("scene:card", {"mode": "секстинг", "ts": _t.time()})
    assert await editor.editor(c, line) == "так и сиди"                     # не ролевая — ремарку убрать
    assert "keep them as they are" in editor.ACTIONS_RP and "remove actions" in editor.ACTIONS_CUT


async def test_editor_short_on_joke(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("коту", [], "x:y")], extra={**OPEN, "style": {"editor": {"enabled": True}}})
    from core.core import editor
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "готовишь ты ужасно, кому ты такая нужна ахаха")])
    out = await editor.editor(c, "ой да ладно тебе, я вообще-то готовлю нормально, просто картошка сгорела один раз")
    assert out == "коту" and "banter" in eng.llm.reqs[0].system


async def test_meme_reaction_not_retell(tmp_path, monkeypatch):
    eng, ch = make(tmp_path, [ChatResult("АХАХАХАХ он ебанутый", [], "x:y")], extra={**OPEN, "style": {"editor": {"enabled": True}}})
    monkeypatch.setattr("random.random", lambda: 0.99)
    m = msg(OWNER, "", mid=5, media=[Media("photo", meta={"description": "Красная машина Маккуин косится на синий автобус на дороге"})])
    from core.core import editor
    c = Ctx(eng, OWNER, "owner", OWNER, [m])
    out = await editor.editor(c, "да это Маккуин красный косится на синий автобус, как подрезать собрался")
    assert out == "АХАХАХАХ он ебанутый" and "retelling" in eng.llm.reqs[0].system
    from core.chat import react_media
    assert "do not retell" in react_media.on_media(c, "")
    c2 = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "объясни че там", mid=6, media=m.media)])
    assert editor.retells(c2, "маккуин красный косится автобус синий") is False


async def test_goodbye_sets_sleep_and_group_knows(tmp_path, monkeypatch):
    eng, ch = make(tmp_path, [ChatResult("всё покойной тебе\n\nнапишешь завтра", [], "x:y")], extra=OPEN)
    from core.life import state as S, now
    monkeypatch.setattr(S, "night_now", lambda ctx: True)
    await eng.reply([msg(OWNER, "давай покойной")])
    assert S.asleep(eng.db)
    g = Ctx(eng, GROUP, "guest", GUEST, [msg(GROUP, "ты где", sender=GUEST)])
    note = now.now_everywhere(g, "")
    assert "you are asleep" in note and "покойной тебе" not in note          # her words to the owner stay with him


async def test_journal_shared_across_chats(tmp_path):
    js = '{"entries": [{"chat": %d, "text": "Петя в группе позвал всех на шашлыки в субботу", "private": false},' \
         ' {"chat": %d, "text": "Друг рассказал, что его уволили", "private": true}]}' % (GROUP, OWNER)
    eng, ch = make(tmp_path, [ChatResult(js, [], "x:y")], extra=OPEN)
    import time as _t
    eng.db.add_message(GROUP, "in", "го на шашлыки в субботу", sender_id=GUEST)
    eng.db.add_message(OWNER, "in", "меня уволили")
    eng.db.conn.execute("UPDATE messages SET ts=?", (_t.time() - 300,))
    from core.life import journal
    await journal.journal_tick(octx(eng))
    assert len(journal.entries(octx(eng))) == 2
    other = Ctx(eng, STRANGER, "guest", STRANGER, [msg(STRANGER, "чё как")])
    n = journal.journal_note(other, "")
    assert "шашлыки" in n and "уволили" not in n                    # личное с владельцем — только в чате владельца
    mine = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "чё как")])
    assert "шашлыки" in journal.journal_note(mine, "")
    assert len(eng.llm.reqs) == 1
    await journal.journal_tick(octx(eng))
    assert len(eng.llm.reqs) == 1                                   # новых сообщений нет — не зовёт


def test_journal_note_shows_what_was_already_told_here(tmp_path):
    """Новость из другого чата, которая уже рассказана владельцу, помечена «уже было здесь» — чтобы не рассказывать по кругу."""
    import time as _t
    eng, ch = make(tmp_path, [], extra=OPEN)
    now = _t.time()
    eng.db.set("journal", [
        {"ts": now - 3600, "chat": GUEST, "label": "личка: Ваня", "text": "Ваня написал «ты не Лиза»", "private": False},
        {"ts": now - 600, "chat": OWNER, "label": "личка: он", "text": "Рассказала ему, что Ваня написал «ты не Лиза»", "private": True},
    ])
    from core.life import journal
    n = journal.journal_note(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "чё как")]), "")
    assert "«ты не Лиза»" in n and "already here" in n and "Рассказала ему" in n
    n2 = journal.journal_note(Ctx(eng, STRANGER, "guest", STRANGER, [msg(STRANGER, "чё как")]), "")
    assert "Рассказала ему" not in n2                                   # в чужом чате личка владельца не светится


def test_lore_big_file_fits_by_topic(tmp_path):
    from app.persona import Persona
    (tmp_path / "факты").mkdir()
    body = "\n".join(f"- пункт номер {i} про всякое разное и длинное " * 3 for i in range(40)) + "\n- Любит Тоторо из Гибли"
    (tmp_path / "факты" / "аниме.md").write_text("---\nkeys: [тоторо, аниме]\n---\n" + body, encoding="utf-8")
    p = Persona(tmp_path, lore_budget=1800)
    got = p.lore("а ты тоторо любишь?")
    assert "Любит Тоторо" in got and len(got) <= 1900


def test_builder_stats_and_check(tmp_path):
    import json as _j
    from tools.builder.parse import load
    from tools.builder.stats import analyze
    from tools.builder.check import check
    msgs = [{"id": i, "type": "message", "date_unixtime": str(1_700_000_000 + i * 30), "from": "Она" if i % 3 else "Он",
             "text": ["ахахах ЧТО", "ну да", "блять опять", "ладно, давай"][i % 4]} for i in range(40)]
    msgs.append({"id": 99, "type": "message", "date_unixtime": "1700009999", "from": "Она", "media_type": "sticker", "sticker_emoji": "😭"})
    (tmp_path / "result.json").write_text(_j.dumps({"messages": msgs}), encoding="utf-8")
    s = analyze(load(tmp_path), "Она")
    assert s["messages"] == 27 and s["media_%"]["sticker"] > 0 and s["text"]["mat_%"] > 0 and s["text"]["words_median"] <= 2
    assert any("SOUL.md" in x for x in check(str(tmp_path)))


async def test_forward_from_other_chat_to_owner(tmp_path):
    """Переслать владельцу чужое сообщение: подводка до пересылки, в истории — что переслано; дважды — нет; не владельцу — нельзя."""
    eng, ch = make(tmp_path, extra=OPEN)
    from core.chat import forward
    eng.db.add_message(GUEST, "in", "я вчера уснул в маршрутке и проехал конечную", tg_id=77, sender_id=GUEST)
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "чё нового")])
    out = await forward.forward_from(c, "Петя", "уснул в маршрутке", "смотри чё мне Петя пишет")
    assert "Forwarded" in out
    assert [t for _, t in ch.sent] == ["смотри чё мне Петя пишет"] and ch.forwards == [(OWNER, GUEST, 77)]
    assert "переслано: сообщение Петя" in eng.db.recent_messages(OWNER)[-1]["text"]
    assert "already forwarded" in await forward.forward_from(c, "Петя", "уснул в маршрутке")
    g = Ctx(eng, GUEST, "guest", GUEST, [msg(GUEST, "а что он")])
    assert "only allowed" in await forward.forward_from(g, "Петя", "маршрутке")
    assert "No such message" in await forward.forward_from(c, "Петя", "космос ракета")


def test_openers_not_the_same_again(tmp_path):
    eng, ch = make(tmp_path)
    from core.chat import openers
    now = time.time()
    for d, t in enumerate(["слушай я тут подумала", "слушай а ты спишь", "о живой", "слушай короче"]):
        eng.db.add_message(OWNER, "in", "пока", ts=now - (10 - 2 * d) * 86400)
        eng.db.add_message(OWNER, "out", t, ts=now - (10 - 2 * d) * 86400 + 6 * 3600)
    c = Ctx(eng, OWNER, "owner", OWNER, [])                      # персона начинает разговор после долгой тишины
    note = openers.openers_note(c, "")
    assert "«слушай а ты спишь»" in note and "Start differently" in note
    assert openers.openers_outgoing(c, "Слушай, я сегодня видела кота") == "я сегодня видела кота"
    assert openers.openers_outgoing(c, "я сегодня видела кота") == "я сегодня видела кота"
    eng.db.add_message(OWNER, "in", "ты тут?", ts=now - 60)
    c2 = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "ещё вопрос")])
    assert openers.openers_note(c2, "") is None                 # разговор уже идёт — не зачин


def test_personal_message_gets_warm_not_dry(tmp_path, monkeypatch):
    """Собеседник про своё (детство, чувства) — без «ответь 1–3 словами», без злого мата, с подсказкой ответить по-живому."""
    from core.chat.notes import personal
    assert personal("Я в детстве марки собирал") and personal("мне чёт грустно") and personal("я скучаю")
    assert not personal("Как конь") and not personal("Кстати") and not personal("ты где?")
    assert not personal("Ну мне сосед звонит / Мне то пофиг")              # «я/мне» — ещё не личное
    eng, ch = make(tmp_path, extra={"behavior": {"voice": {"tinyReply": 0.99, "mat": 0.4}}})
    (tmp_path / "persona" / "примеры.md").write_text("## мат\n- пиздец\n- блять\n")
    eng.db.set("proactive", {"mood": "так себе", "angry": True})
    monkeypatch.setattr("random.random", lambda: 0.01)
    from core.chat import notes
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "Я в детстве марки собирал")])
    out = notes.dice(c, "")
    assert "something personal" in out and "1–3 words" not in out and "on edge" not in out
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "Как конь")])
    out = notes.dice(c, "")
    assert "1–3 words" in out and "on edge" in out                            # обычное — как раньше (злой мат тоже)
    assert "про личное" not in out


def test_replay_moment_starts_fresh(tmp_path):
    """Персона в одном моменте «на смене» (busy) — следующий момент replay не должен молчать из-за этого."""
    from tools.builder.replay import fresh_moment
    eng, ch = make(tmp_path)
    eng.db.set("busy", {"until": time.time() + 3600, "why": "смена"})
    eng.db.set("sleep", {"asleep": True, "wakeAt": time.time() + 3600})
    eng.db.set(f"unsaid:{OWNER}", ["хвост"])
    eng.db.set("names", {"1": "x"})
    fresh_moment(eng.db, OWNER)
    assert not eng.db.get("busy") and not eng.db.get("sleep") and not eng.db.get(f"unsaid:{OWNER}")
    assert eng.db.get("names") == {"1": "x"}


def test_media_only_on_topic(tmp_path):
    """Своё фото / мем предлагаются, только если в галерее/коллекции есть что-то про то, о чём пишет собеседник."""
    eng, ch = make(tmp_path)
    from core.chat.notes import on_topic_me, on_topic_meme
    f = tmp_path / "m.jpg"
    f.write_bytes(b"x")
    eng.db.set("gallery", {"items": [{"id": "a", "kind": "me", "file": str(f), "description": "я на кухне с котом"}]})
    eng.db.conn.execute("INSERT INTO pics(file, ext, size, kind, status, is_meme, nsfw, description, text, joke, tags, caption, added) "
                        "VALUES (?, '.jpg', 1, 'photo', 'ok', 1, 0, 'кот в коробке', '', '', '', '', 0)", (str(f),))
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "x")])
    assert on_topic_me(c, "ты на кухне?") == "я на кухне с котом"
    assert on_topic_me(c, "Я просто вспомнил") is None
    assert "кот в коробке" in on_topic_meme(c, "у меня кот опять")
    assert on_topic_meme(c, "я буквально твой фиксик") is None
    assert on_topic_me(c, "покажи что на тебе") == "я на кухне с котом"           # про вид персоны — фото к месту
    eng.db.add_message(OWNER, "in", "у нас дома кот")                               # тема в последних репликах
    assert on_topic_me(c, "ахах") == "я на кухне с котом"                          # фото — по теме разговора
    assert on_topic_meme(c, "ахах") is None                                         # мему одного слова из контекста мало


def test_worn_catchphrase_not_again_today(tmp_path):
    eng, ch = make(tmp_path, extra={"style": {"catchphrases": ["покойник", "узбеки спят"],
                                              "replace": [["спокойной ночи", "покойной ночи"]]}})
    from core.chat import catchphrases as cp
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "спокойной")])
    assert cp.catchphrases_note(c, "") is None
    assert cp.catchphrases_outgoing(c, "всё спать\n\nпокойник") == "всё спать\n\nпокойник"     # первый раз — можно
    eng.db.add_message(GUEST, "out", "покойной ночи")                                   # прощание — не в счёт
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "спокойной")])
    assert cp.catchphrases_note(c, "") is None
    eng.db.add_message(GUEST, "out", "ну всё покойник")                                 # сказано (в любом чате)
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "спокойной")])
    assert "«покойник»" in cp.catchphrases_note(c, "")
    assert cp.catchphrases_outgoing(c, "всё спать\n\nпокойник") == "всё спать"
    assert cp.catchphrases_outgoing(c, "покойник") == "покойник"                       # единственный пузырь не трогаем
    assert cp.catchphrases_outgoing(c, "всё\n\nпокойной ночи") == "всё\n\nпокойной ночи"   # форма прощания персоны — не шутка


async def test_replay_judge_uses_judge_role():
    """Судья replay ходит в модель роли judge (--judge или models.service), а не в модель персоны."""
    from tools.builder.replay import _judge

    class LLM:
        async def chat(self, req, role="chat", prefer=None):
            self.role = role
            return ChatResult('{"score": 4, "why": "похоже"}', [], "x:y", usage={"cost": 0.001})

    class E:
        llm = LLM()
    out = await _judge(E(), "она", {"context": [], "his": ["привет"], "real": ["ку"], "bot": ["ку"]})
    assert E.llm.role == "judge" and out["score"] == 4


def test_replay_clock_shift_moves_her_hour_not_db():
    from app import timeutil
    from core.life import state as S
    try:
        timeutil.SHIFT = 0.0
        h = S.hour_in("UTC")
        timeutil.SHIFT = 6 * 3600
        assert S.hour_in("UTC") == (h + 6) % 24
        assert abs(timeutil.clock() - time.time() - 6 * 3600) < 5
    finally:
        timeutil.SHIFT = 0.0


def test_chatty_form_follows_her_numbers():
    """Регистр в начале и эмодзи — по долям персоны из экспорта, а не по привычке модели; слова не меняются."""
    from core.core.filters import _form
    cfg = {"lowerStart": 0.75, "emojiKeep": 0.1}
    assert _form("Ну да я тоже так думаю 😌", cfg, lambda: 0.5) == "ну да я тоже так думаю"
    assert _form("ну да", cfg, lambda: 0.9) == "Ну да"                          # 25% персоны с большой
    assert _form("ПИЗДЕЦ", cfg, lambda: 0.1) == "ПИЗДЕЦ"                        # капс не трогаем
    assert _form("😭😭", cfg, lambda: 0.99) == "😭😭"                           # одни эмодзи — как есть
    assert _form("Иди спать", {}, lambda: 0.1) == "Иди спать"                   # без цифр — ничего не делает
    import random
    rnd = random.Random(1).random
    outs = [_form("Привет", {"lowerStart": 0.75}, rnd) for _ in range(400)]
    assert 0.68 < sum(o[0].islower() for o in outs) / 400 < 0.82


def test_chatty_splits_clauses_and_caps():
    from core.core.filters import _chatty
    out = _chatty("я вообще сегодня весь день на учёбе сидела, а потом ещё в магазин пошла за едой", {"splitWords": 8, "dropCommas": 1}, lambda: 0.99)
    assert len(out) == 2 and out[1].startswith("а потом")
    assert _chatty("ахахаха чего", {"capsChance": 0.5}, lambda: 0.1) == ["АХАХАХА ЧЕГО"]
    assert _chatty("программы для фото, текста", {"splitWords": 3}, lambda: 0.99)[0].startswith("программы для фото")


async def test_builder_pipeline_fake_llm(tmp_path):
    import json as _j
    from tools.builder.parse import Msg
    from tools.builder.build import Builder, write_persona

    class Fake:
        n = 0
        async def chat(self, req, role="chat"):
            self.n += 1
            s = req.system
            if s.startswith("Ниже кусок"):
                t = _j.dumps({"facts": [{"topic": "еда", "text": "любит крабовые палочки", "quote": "крабовые 😭"}],
                              "examples": [{"situation": "подкол", "context": "ты тупая", "reply": "Повар"}]})
            elif s.startswith("Ниже факты"):
                t = '{"keys": ["крабов", "еда"], "body": "- любит крабовые палочки"}'
            elif s.startswith("Ниже реальные"):
                t = '{"picked": [{"context": "ты тупая", "reply": "Повар"}]}'
            elif s.startswith("Напиши STYLE"):
                t = "# STYLE\n- коротко"
            elif s.startswith("Напиши реакции"):
                t = "## подкол\nотвечает коротко и сухо"
            else:
                t = "# SOUL\nты ехидная\n===\nИмя: (заполни)\n===\nехидная"
            return ChatResult(t, [], "x:y")
    msgs = [Msg(i, 1_700_000_000 + i * 20, "Она" if i % 2 else "Он", "блять ну да" if i % 2 else "ты тупая") for i in range(900)]
    llm = Fake()
    b = Builder(llm, tmp_path, log=lambda *_: None)
    res = await b.run(msgs, "Она")
    res["her_texts"] = [m.text for m in msgs if m.sender == "Она"]
    p = write_persona(res, tmp_path)
    assert (p / "факты" / "еда.md").read_text().startswith("---\nkeys: [крабов, еда]")
    ex = (p / "примеры.md").read_text()
    assert "Повар" in ex and "## мат" in ex and "блять" in ex
    meta = _j.loads((p / "persona.json").read_text())
    assert "vibe" in meta and "gender" not in meta and "splitWords" in meta["style"]["chat"]
    assert not (tmp_path / "config.draft.json").exists()
    assert "- ты: ты тупая → я: Повар" in (p / "реплики.md").read_text()            # настоящие пары — в реплики.md
    assert "## подкол" in (p / "реакции.md").read_text()
    assert "## Как выглядят мои сообщения" in (p / "STYLE.md").read_text()            # форма из цифр — в md
    assert "life" in meta["plugins"]["recommended"]
    calls = llm.n
    await Builder(llm, tmp_path, log=lambda *_: None).run(msgs, "Она")
    assert llm.n == calls                      # всё из кеша — второй раз не платим


async def test_new_and_panel(tmp_path):
    eng, ch = make(tmp_path, [], extra=OPEN)
    from core.core import menu as M
    from core.debug import panel as P
    c = octx(eng)
    assert await M.new_cmd(c, msg(OWNER, "/start")) is None
    assert await M.new_cmd(c, msg(OWNER, "/new")) == "drop"
    assert eng.db.conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
    calls = []
    async def api(method, **kw):
        calls.append((method, kw))
        return {"ok": True}
    await P.handle(c, api, {"message": {"from": {"id": OWNER}, "chat": {"id": OWNER}, "message_id": 5, "text": "/start"}})
    assert calls[0][0] == "sendMessage" and "<pre>" in calls[0][1]["text"]
    def press(data):
        return P.handle(c, api, {"callback_query": {"id": "q", "from": {"id": OWNER}, "data": data,
                                                    "message": {"chat": {"id": OWNER}, "message_id": 7}}})
    await press("s:a:1")
    assert eng.cfg.get("behavior.sleep.allowedHours") == [23, 5]
    await press("s:w1:-30")
    assert eng.cfg.get("behavior.sleep.wakeWindow")[0] == "08:00"
    await press("s:sleep")
    from core.life import state as S
    assert S.asleep(eng.db)
    await press("f:2:1")
    assert eng.cfg.get("behavior.voice.mat") == 0.05
    for d in ("main", "tune", "sleep", "freq", "check", "sim", "build", "new"):
        await press(d)
    assert calls[-1][0] == "editMessageText"
    n = len(calls)
    await P.handle(c, api, {"callback_query": {"id": "q", "from": {"id": 1}, "data": "s:sleep", "message": {}}})
    assert len(calls) == n                     # чужие нажатия игнорируются


# --- файлы персоны слоями: запись только в paths.state ------------------------------------
def _tree(d):
    import hashlib
    h = hashlib.sha256()
    for f in sorted(p for p in d.rglob("*") if p.is_file()):
        h.update(str(f.relative_to(d)).encode() + f.read_bytes())
    return h.hexdigest()


def _nightly_reply(stage="2"):
    import json as _json
    return ChatResult(_json.dumps({"memory": "Долгая память. " * 30, "summary": "- день прошёл",
                                   "relationship": f"---\nstage: {stage}\npoints: 5\n---\nжурнал"}), [], "x:y")


async def test_write_goes_to_state(tmp_path):
    js = '{"entries": [{"chat": %d, "text": "Петя позвал на шашлыки", "private": false}]}' % GROUP
    state = tmp_path / "state"
    eng, _ = make(tmp_path, [ChatResult(js, [], "x:y"), _nightly_reply()], extra={**OPEN, "paths": {"state": str(state)}})
    persona = tmp_path / "persona"
    (persona / "MEMORY.md").write_text("Старая память.")
    before = _tree(persona)
    import time as _t
    from core.life import journal, nightly
    from core.people import notes
    c = Ctx(eng, STRANGER, "guest", STRANGER, [msg(STRANGER, "я Коля")])
    assert await notes.people_note(c, "учится на повара") == "Saved."
    eng.db.add_message(GROUP, "in", "го на шашлыки", sender_id=GUEST)
    eng.db.add_message(OWNER, "in", "привет, как ты")
    eng.db.conn.execute("UPDATE messages SET ts=?", (_t.time() - 300,))
    await journal.journal_tick(octx(eng))
    await nightly.nightly_memory(octx(eng))
    from core.work import files
    await files.file_write(octx(eng), "memory/life-log.md", "- была на парах")
    assert "повара" in (state / "memory/друзья.md").read_text()
    assert list((state / "memory").glob("день-*.md"))
    assert "Долгая память" in (state / "MEMORY.md").read_text()
    assert "stage: 2" in (state / "memory/relationship.md").read_text()
    assert (state / "memory/life-log.md").exists()
    assert _tree(persona) == before                                  # папка персоны не тронута
    assert not list(persona.rglob("день-*.md")) and not (persona / "memory/друзья.md").exists()


async def test_state_overrides_persona_file(tmp_path):
    state = tmp_path / "state"
    eng, _ = make(tmp_path, extra={"paths": {"state": str(state)}})
    (tmp_path / "persona/MEMORY.md").write_text("заготовка")
    assert eng.persona.doc("MEMORY.md").body == "заготовка"
    from app.sdk import persona_file
    persona_file(octx(eng), "MEMORY.md").write_text("моя память")
    assert eng.persona.doc("MEMORY.md").body == "моя память"
    from core.work import files
    assert "моя память" in await files.file_read(octx(eng), "MEMORY.md")
    (tmp_path / "persona/memory/x.md").write_text("из персоны")
    assert "из персоны" in await files.file_read(octx(eng), "memory/x.md")
    await files.file_write(octx(eng), "memory/x.md", "дописала")      # дописать: текущее через слои → в state
    assert (state / "memory/x.md").read_text() == "из персоны\nдописала\n"
    assert (tmp_path / "persona/memory/x.md").read_text() == "из персоны"
    assert "x.md" in await files.file_list(octx(eng), "memory")


async def test_state_equals_persona_dir(tmp_path):
    persona = tmp_path / "persona"
    eng, _ = make(tmp_path, extra={**OPEN, "paths": {"state": str(persona)}})
    (persona / "правила").mkdir()
    (persona / "правила" / "a.md").write_text("---\nwhen: always\n---\nправило")
    assert eng.persona.layers().count(persona) == 1
    assert [d.name for d in eng.persona.folder("правила")].count("a.md") == 1    # остальное — шаблоны плагинов
    from core.people import notes
    c = Ctx(eng, STRANGER, "guest", STRANGER, [msg(STRANGER, "я Коля")])
    await notes.people_note(c, "любит аниме")
    assert "аниме" in (persona / "memory/друзья.md").read_text()      # state = папка персоны → пишет туда


async def test_nightly_sees_plugin_relationship_seed(tmp_path):
    from app.plugins import persona_dirs
    state = tmp_path / "state"
    eng, _ = make(tmp_path, [_nightly_reply("1")], extra={"paths": {"state": str(state)}})
    eng.persona.extra = lambda: persona_dirs(eng.cfg, eng.reg)
    eng.db.add_message(OWNER, "in", "привет")
    from core.life import nightly
    await nightly.nightly_memory(octx(eng))
    body = eng.llm.reqs[-1].messages[0]["content"]
    assert "=== memory/relationship.md ===" in body and "stage: 1" in body   # заготовка плагина видна ночью
    assert (state / "memory/relationship.md").exists()


async def test_nightly_counts_his_silence_in_relationship(tmp_path):
    """Владелец молчит 7 дней, разговоров нет — ночная модель не зовётся, а журнал отношений всё равно пишется: строка
    «молчит N дн.», за каждые 3 дня −2. Повторный запуск в ту же ночь ничего не дублирует."""
    from app.plugins import persona_dirs
    state = tmp_path / "state"
    eng, _ = make(tmp_path, [], extra={"paths": {"state": str(state)}})
    eng.persona.extra = lambda: persona_dirs(eng.cfg, eng.reg)
    seed = eng.persona.text("memory/relationship.md")
    (state / "memory").mkdir(parents=True, exist_ok=True)
    (state / "memory/relationship.md").write_text(__import__("re").sub(r"^points:.*$", "points: 12", seed, count=1, flags=8))
    eng.db.add_message(OWNER, "in", "покойник", ts=time.time() - 7 * 86400 - 600)
    from core.life import nightly
    await nightly.nightly_memory(octx(eng))
    await nightly.nightly_memory(octx(eng))
    rel = (state / "memory/relationship.md").read_text()
    assert "points: 8" in rel and rel.count("нет сообщений уже 7 дн.") == 1 and "(−4)" in rel
    assert not eng.llm.reqs
    eng.db.add_message(OWNER, "in", "я тут", ts=time.time())             # снова пишет — счёт с нуля
    assert nightly.absence(octx(eng), "Europe/Warsaw") is None


async def test_files_no_traversal_out_of_roots(tmp_path):
    from app.plugins import persona_dirs
    from core.work import files
    state = tmp_path / "state"
    eng, _ = make(tmp_path, extra={"paths": {"state": str(state)}})
    eng.persona.extra = lambda: persona_dirs(eng.cfg, eng.reg)
    c = octx(eng)
    seed = eng.persona.find("memory/relationship.md")
    before = seed.read_text()
    for bad in ("../persona/SOUL.md", "../../persona/SOUL.md", "memory/../../persona/SOUL.md",
                "media/../../persona/SOUL.md", "_vault/../persona/SOUL.md"):
        with pytest.raises(files.Denied):
            files.resolve(c, bad, write=True)
        with pytest.raises(files.Denied):
            files.resolve(c, bad)
        assert "Not allowed" in await files.file_write(c, bad, "взлом", mode="replace")
        assert "Not allowed" in await files.file_read(c, bad)
    rel = __import__("os").path.relpath(seed, state)                  # ../…/plugins/relationship/persona/memory/relationship.md
    assert "Not allowed" in await files.file_write(c, rel, "взлом", mode="replace")
    assert (tmp_path / "persona/SOUL.md").read_text() == "Ты Аня." and seed.read_text() == before
    assert "stage" in await files.file_read(c, "memory/relationship.md")   # слой плагина читается обычным путём
    with pytest.raises(files.Denied):
        files.resolve(c, "../../etc/passwd")


async def test_files_hide_runtime_in_state(tmp_path):
    from core.work import files
    state = tmp_path / "state"
    eng, _ = make(tmp_path, extra={"paths": {"state": str(state)}})
    (state / "backups").mkdir(parents=True)
    (state / "media" / "inbound").mkdir(parents=True)
    (state / "telegram.session").write_text("ключ-входа")
    (state / "ypeg.db").write_text("база")
    (state / "ypeg.db-wal").write_text("база")
    (state / "media" / "inbound" / "a.txt").write_text("фото")
    (state / "MEMORY.md").write_text("память")
    c = octx(eng)
    assert "Not allowed" in await files.file_read(c, "telegram.session")
    assert "Not allowed" in await files.file_read(c, "ypeg.db-wal")
    assert "Not allowed" in await files.file_write(c, "ypeg.db", "x", mode="replace")
    assert "Not allowed" in await files.file_delete(c, "backups", confirm=True)
    assert "Not allowed" in await files.file_move(c, ["telegram.session"], "memory")
    listing = (await files.file_list(c, "")).split("\n")
    assert "MEMORY.md" in listing and "SOUL.md" in listing
    assert not {"ypeg.db", "ypeg.db-wal", "telegram.session", "backups/", "media/"} & set(listing)
    assert "ключ-входа" not in await files.file_search(c, "ключ-входа", path="")
    assert "фото" in await files.file_read(c, "media/inbound/a.txt")    # входящие медиа — через свой корень media/
    assert (state / "telegram.session").read_text() == "ключ-входа"


def _draft(tmp_path, eng):
    from core.debug import panel_build as PB
    d = tmp_path / "build"
    (d / "persona" / "факты").mkdir(parents=True)
    (d / "persona" / "SOUL.md").write_text("новая душа")
    (d / "persona" / "факты" / "еда.md").write_text("пицца")
    PB.save(octx(eng), {"persona": str(d / "persona"), "dir": str(d)})
    return PB


async def test_builder_apply_in_place_when_state_is_persona(tmp_path):
    persona = tmp_path / "persona"
    eng, _ = make(tmp_path, extra={"paths": {"state": str(persona)}})
    PB = _draft(tmp_path, eng)
    assert "Applied: 2" in PB.apply(octx(eng))
    assert (persona / "SOUL.md").read_text() == "новая душа" and eng.persona.doc("SOUL.md").body == "новая душа"
    assert [b.read_text() for b in persona.glob("backups/persona-*/SOUL.md")] == ["Ты Аня."]
    assert not (tmp_path / "data" / "personas").exists() and eng.persona.root == persona


async def test_builder_apply_copies_persona_without_runtime(tmp_path):
    persona, state = tmp_path / "persona", tmp_path / "state"
    eng, _ = make(tmp_path, extra={"paths": {"state": str(state)}})
    (persona / "persona.json").write_text("{}")
    (persona / "MEMORY.md").write_text("память")
    (persona / "memory" / "день.md").write_text("день")
    for junk in ("ypeg.db", "ypeg.db-wal", "telegram.session", ".obsidian/x.json", "backups/a.md", "media/a.jpg", "gallery/b.jpg"):
        (persona / junk).parent.mkdir(parents=True, exist_ok=True)
        (persona / junk).write_text("x")
    PB = _draft(tmp_path, eng)
    PB.apply(octx(eng))
    dst = tmp_path / "data" / "personas" / "persona"
    assert sorted(str(p.relative_to(dst)) for p in dst.rglob("*") if p.is_file()) == \
        ["MEMORY.md", "SOUL.md", "memory/день.md", "persona.json", "факты/еда.md"]   # заготовки памяти — часть персонажа
    assert eng.persona.doc("SOUL.md").body == "новая душа" and (persona / "SOUL.md").read_text() == "Ты Аня."
    assert list(state.glob("backups/persona-*/SOUL.md"))


async def test_files_vault_unset_is_denied(tmp_path):
    from core.work import files
    eng, _ = make(tmp_path)
    eng.cfg.data["paths"].pop("vault")
    c = octx(eng)
    for p in ("_vault", "_vault/SOUL.md", "_vault/memory/x.md", "Notes/a.md", "Notes"):
        with pytest.raises(files.Denied):
            files.resolve(c, p)
        assert "Not allowed" in await files.file_read(c, p)
    assert "Not allowed" in await files.file_search(c, "Аня")              # по умолчанию ищет в _vault — закрыто
    assert "Not allowed" in await files.file_write(c, "_vault/x.md", "x", mode="replace")
    assert not (tmp_path / "persona" / "x.md").exists()
    assert "Аня" in await files.file_read(c, "SOUL.md")                # свои файлы — как обычно


async def test_files_private_via_alias_and_vault(tmp_path):
    from core.work import files
    eng, _ = make(tmp_path)
    c = octx(eng)
    for p in ("_vault/Notes/Private/s.md", "Notes/Private/s.md", "Notes/Private", "_vault/Notes/Private"):
        with pytest.raises(files.Denied):
            files.resolve(c, p)
        assert "Not allowed" in await files.file_read(c, p)
    assert "сайт" in await files.file_read(c, "_vault/Notes/a.md") and "сайт" in await files.file_read(c, "Notes/a.md")
    assert "Private" not in await files.file_list(c, "Notes")


async def test_files_no_alias_no_bare_folder(tmp_path):
    from core.work import files
    eng, _ = make(tmp_path, extra={"paths": {"vaultAliases": []}})
    c = octx(eng)
    assert "сайт" in await files.file_read(c, "_vault/Notes/a.md")
    assert "No such file" in await files.file_read(c, "Notes/a.md")      # без псевдонима — это путь в папке персоны


def test_files_warn_vault_without_private(tmp_path, caplog):
    from core.work import files
    eng, _ = make(tmp_path, extra={"behavior": {"privatePaths": []}})
    files._warned.clear()
    with caplog.at_level("WARNING", logger="files"):
        files.resolve(octx(eng), "_vault/Notes/a.md")
    assert "privatePaths" in caplog.text


async def test_files_private_paths_normalised(tmp_path):
    from core.work import files
    eng, _ = make(tmp_path, extra={"behavior": {"privatePaths": ["/Notes/Private/", "../x"]}})
    c = octx(eng)
    for p in ("_vault/Notes/Private/s.md", "Notes/Private/s.md"):
        with pytest.raises(files.Denied):
            files.resolve(c, p)
        assert "Not allowed" in await files.file_read(c, p)
    assert files.norm_private(["/a/b/", "./c", "..", "d/../e", ""]) == ["a/b", "c"]


async def test_alias_cannot_shadow_persona_files(tmp_path):
    from core.work import files
    eng, _ = make(tmp_path, extra={"paths": {"vaultAliases": ["memory", "факты", "SOUL.md", "Notes", "_x", "a/b"]}})
    (tmp_path / "vault" / "memory").mkdir()
    (tmp_path / "vault" / "memory" / "life-log.md").write_text("из хранилища")
    c = octx(eng)
    assert files._aliases(c) == ["Notes"]
    await files.file_write(c, "memory/life-log.md", "- своё")
    assert (tmp_path / "persona/memory/life-log.md").read_text().startswith("- своё")
    assert (tmp_path / "vault/memory/life-log.md").read_text() == "из хранилища"


def test_her_unanswered_reply_not_counted():
    """Собеседник: «Спишь?» → ответ, через 3 мин дописано «всё, я в отруб» — без ответа одна пачка, начать разговор можно."""
    from core.life import state as S
    t = 1000.0
    rows = [{"direction": "in", "ts": t}, *({"direction": "out", "ts": t + 5 + i} for i in range(3)),
            *({"direction": "out", "ts": t + 200 + i} for i in range(3))]
    assert S.her_since_his(rows) == 2 and S.her_unanswered(rows) == 1
    rows += [{"direction": "out", "ts": t + 9000}]   # потом ещё и разговор начат персоной — уже 2 без ответа
    assert S.her_unanswered(rows) == 2


async def test_nightly_no_reasoning_and_no_big_shrink(tmp_path):
    import json as J
    from core.life import nightly as N
    state = tmp_path / "state"
    eng, ch = make(tmp_path, [ChatResult(J.dumps({"memory": "коротко " * 40, "summary": "- день прошёл"}), [], "x:y")],
                   extra={"paths": {"state": str(state)}})
    mem = state / "MEMORY.md"          # куда движок пишет; читает слоями (state → персона)
    state.mkdir()
    mem.write_text("# Память\n" + "важное про него\n" * 200, encoding="utf-8")
    before = mem.read_text(encoding="utf-8")
    eng.db.add_message(OWNER, "in", "привет", ts=time.time() - 3600)
    await N.nightly_memory(octx(eng))
    assert eng.llm.reqs[0].reasoning == "none"
    assert mem.read_text(encoding="utf-8") == before            # пересказ вместо правки — не принят
    assert eng.db.events("nightly_memory_shrink")
    assert "резюме" in J.loads(eng.db.events("nightly")[0]["data"])["done"][0]


async def test_recent_own_lines_in_notes(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("ок", [], "x:y")])
    for i, t in enumerate(["дарова", "я на парах вообще то", "чё хотел то"]):
        eng.db.add_message(OWNER, "out", t, ts=time.time() - 60 + i)
    await eng.reply([msg(OWNER, "а че ты мне не привет ничего")])
    note = eng.llm.reqs[0].messages[-1]["content"]
    assert "«я на парах вообще то»" in note and "the same thought" in note


async def test_sleep_unread_then_answers_on_wake(tmp_path, monkeypatch):
    """Сон — не читает и не отвечает; после пробуждения читает ночное и отвечает с пометкой «пришло, пока спала»."""
    eng, ch = make(tmp_path, [ChatResult("ой спала уже\n\nчё такое", [], "x:y")])
    eng.db.set("sleep", {"asleep": True, "since": time.time() - 3600, "wakeAt": time.time() + 3600, "greeted": False})
    t = time.time() - 600
    eng.db.add_message(GUEST, "in", "ты не бот", tg_id=7, sender_id=GUEST, ts=t)
    read = []
    monkeypatch.setattr(ch, "mark_read", lambda c, m=None: read.append(c) or asyncio.sleep(0), raising=False)
    await eng.reply([msg(GUEST, "ты не бот", mid=7, ts=t)])
    assert eng.llm.reqs == [] and read == [] and str(GUEST) in eng.db.get("sleep:missed")
    from core.life import sleep as SL
    await SL.wake_inbox(octx(eng))
    assert eng.llm.reqs == []                                     # ещё спит — ничего
    eng.db.set("sleep", {**eng.db.get("sleep"), "wakeAt": time.time() - 1})
    monkeypatch.setattr(SL, "WAKE_DELAY", (0, 0))
    await SL.wake_inbox(octx(eng))
    note = eng.llm.reqs[0].messages[-1]["content"]
    assert "just woken up" in note and "ты не бот" in note
    assert [t for c, t in ch.sent if c == GUEST] == ["ой спала уже", "чё такое"] and read == [GUEST]
    assert eng.db.get("sleep:missed") == {} and not eng.db.get(f"sleep:woke:{GUEST}")


async def test_reach_out_people_from_groups(tmp_path, monkeypatch):
    eng, ch = make(tmp_path, [ChatResult("прив", [], "x:y")],
                   extra={**OPEN, "behavior": {"reachOut": {"enabled": True, "chancePerHour": 4, "minGapH": 0}}})
    eng.cfg.names[str(STRANGER)] = "Лёха"
    for i in range(6):
        eng.db.add_message(GROUP, "in", f"кто в дедлок {i}", sender_id=STRANGER, ts=time.time() - 3600 + i)
    eng.db.add_message(GROUP, "in", "раз", sender_id=GUEST, ts=time.time() - 3600)   # пишет мало — не берём
    from core.life import reach_out
    from core.life import state as S
    monkeypatch.setattr(S, "quiet_now", lambda ctx: False)
    await reach_out.reach_out_tick(octx(eng))
    assert [c for c, _ in ch.sent] == [STRANGER]
    p = eng.llm.reqs[0].messages[-1]["content"]
    assert "the group «чат»" in p and "кто в дедлок 5" in p


async def test_group_call_while_asleep_answered_on_wake(tmp_path, monkeypatch):
    eng, ch = make(tmp_path, [ChatResult("я спала, чё звали", [], "x:y")])
    eng.db.set("sleep", {"asleep": True, "since": time.time() - 3600, "wakeAt": time.time() + 3600, "greeted": True})
    t = time.time() - 300
    eng.db.add_message(GROUP, "in", "аня ты где", tg_id=41, sender_id=GUEST, ts=t)
    eng.db.add_message(GROUP, "in", "просто болтаем", tg_id=42, sender_id=GUEST, ts=t + 1)
    await eng.reply([msg(GROUP, "аня ты где", sender=GUEST, mid=41, ts=t, mentioned=True)])
    await eng.reply([msg(GROUP, "просто болтаем", sender=GUEST, mid=42, ts=t + 1)])
    assert eng.llm.reqs == [] and eng.db.get("sleep:missed_groups") == {str(GROUP): [41]}
    eng.db.set("sleep", {**eng.db.get("sleep"), "wakeAt": time.time() - 1})
    from core.life import sleep as SL
    monkeypatch.setattr(SL, "WAKE_DELAY", (0, 0))
    await SL.wake_inbox(octx(eng))
    note = eng.llm.reqs[0].messages[-1]["content"]
    assert note.rstrip().endswith("#41 Петя → you: аня ты где") and "#42" not in note and "just woken up" in note   # ответ — на зов, болтовня — только фоном
    assert ch.sent[-1] == (GROUP, "я спала, чё звали")


def _state_with_runtime(tmp_path, extra=None):
    state = tmp_path / "state"
    eng, _ = make(tmp_path, extra={"paths": {"state": str(state)}, **(extra or {})})
    (state / "memory").mkdir(parents=True)
    (state / "memory" / "x.md").write_text("x")
    (state / "ypeg.db").write_text("база")
    (state / "telegram.session").write_text("ключ")
    return eng, state


@pytest.mark.parametrize("root", ["", "/", ".", "./", "_vault", "_vault/", "Notes", "media", "memory/.."])
async def test_files_roots_cannot_be_deleted(tmp_path, root):
    from core.work import files
    eng, state = _state_with_runtime(tmp_path)
    (state / "media").mkdir()
    c = octx(eng)
    assert "Not allowed" in await files.file_delete(c, root, confirm=True)
    assert "Not allowed" in await files.file_move(c, [root], "memory", confirm=True)
    assert "Not allowed" in await files.file_write(c, root, "x", mode="replace")
    assert "Not allowed" in await files.file_edit(c, root, "a", "b")
    assert (state / "ypeg.db").read_text() == "база" and (state / "telegram.session").read_text() == "ключ"
    assert (state / "memory" / "x.md").exists() and (tmp_path / "vault" / "Notes" / "a.md").exists()
    assert (state / "media").is_dir()


async def test_files_write_to_root_dir_is_reply_not_crash(tmp_path):
    from core.work import files
    eng, _ = make(tmp_path)
    c = octx(eng)
    assert (await files.file_write(c, "", "x")).startswith("Not allowed")
    assert (await files.file_edit(c, "", "a", "b")).startswith("Not allowed")


async def test_files_move_into_own_root_ok(tmp_path):
    from core.work import files
    eng, state = _state_with_runtime(tmp_path)
    c = octx(eng)
    assert "Moved 1" in await files.file_move(c, ["memory/x.md"], "")
    assert (state / "x.md").exists()


async def test_files_ancestor_of_state_denied(tmp_path):
    """paths.state внутри хранилища (эталон в Obsidian): удалить папку, где лежит рабочая, — нельзя."""
    from core.work import files
    state = tmp_path / "vault" / "Notes" / "Аня"
    eng, _ = make(tmp_path, extra={"paths": {"state": str(state)}})
    state.mkdir(parents=True)
    (state / "ypeg.db").write_text("база")
    c = octx(eng)
    assert "Not allowed" in await files.file_delete(c, "_vault/Notes", confirm=True)
    assert "Not allowed" in await files.file_move(c, ["_vault/Notes/Аня"], "_vault/x", confirm=True)
    assert (state / "ypeg.db").read_text() == "база"


async def test_backup_refuses_backups_dir(tmp_path):
    from app.persona import runtime_dir
    from core.work import files
    eng, state = _state_with_runtime(tmp_path)
    c = octx(eng)
    (runtime_dir(eng.cfg) / "backups").mkdir(parents=True)
    for src in (runtime_dir(eng.cfg), runtime_dir(eng.cfg) / "backups"):
        with pytest.raises(files.Denied):
            files._backup(c, [src], "x")


async def test_files_runtime_in_every_layer_and_exact_paths(tmp_path):
    from core.work import files
    vault = tmp_path / "vault"
    eng, state = _state_with_runtime(tmp_path)
    (tmp_path / "persona" / "old.session").write_text("ключ из папки персоны")
    (tmp_path / "persona" / "ypeg.db").write_text("база в папке персоны")
    (vault / "Notes" / "my.db").write_text("база")
    (vault / "Notes" / "tg.sess").write_text("сессия")
    (vault / "Notes" / "conf.json").write_text("{}")
    eng.cfg.data["paths"]["db"] = str(vault / "Notes" / "my.db")
    eng.cfg.data.setdefault("telegram", {})["session"] = str(vault / "Notes" / "tg.sess")
    eng.cfg.path = vault / "Notes" / "conf.json"
    c = octx(eng)
    for p in ("old.session", "ypeg.db", "Notes/my.db", "_vault/Notes/tg.sess", "Notes/conf.json"):
        assert "Not allowed" in await files.file_read(c, p), p
        assert "Not allowed" in await files.file_delete(c, p, confirm=True), p
    assert "сайт" in await files.file_read(c, "Notes/a.md")
    assert (vault / "Notes" / "my.db").exists() and (vault / "Notes" / "conf.json").exists()


async def test_private_paths_all_invalid_fail_closed(tmp_path, caplog):
    from core.work import files
    eng, _ = make(tmp_path, extra={"behavior": {"privatePaths": ["../x", "/", ""]}})
    files._warned.clear()
    c = octx(eng)
    with caplog.at_level("WARNING", logger="files"):
        for p in ("_vault/Notes/a.md", "Notes/a.md", "_vault/Notes/Private/s.md", "Notes"):
            assert "Not allowed" in await files.file_read(c, p), p
    assert "privatePaths" in caplog.text
    assert "Аня" in await files.file_read(c, "SOUL.md")


async def test_builder_apply_reports_state_shadowing(tmp_path):
    state = tmp_path / "state"
    eng, _ = make(tmp_path, extra={"paths": {"state": str(state)}})
    (state / "факты").mkdir(parents=True)
    (state / "факты" / "еда.md").write_text("старое из рабочей")
    PB = _draft(tmp_path, eng)
    out = PB.apply(octx(eng))
    assert "override" in out and "факты/еда.md" in out and "SOUL.md" not in out.split("override")[1]


def test_runtime_constant_shared():
    from app import persona
    from core.debug import panel_build
    from core.work import files
    assert files.RUNTIME is persona.RUNTIME and panel_build.RUNTIME is persona.RUNTIME
    assert "memory" not in persona.RUNTIME and "MEMORY.md" not in persona.RUNTIME


@pytest.mark.parametrize("name", ["ypeg.db", "telegram.session", "backups", "media"])
async def test_move_into_root_cannot_replace_runtime(tmp_path, name):
    from core.work import files
    eng, state = _state_with_runtime(tmp_path)
    inbox = tmp_path / "vault" / "Notes" / "inbox"
    inbox.mkdir()
    (inbox / name).write_text("подмена")
    c = octx(eng)
    assert "Not allowed" in await files.file_move(c, [f"Notes/inbox/{name}"], "")
    assert (state / "ypeg.db").read_text() == "база" and (state / "telegram.session").read_text() == "ключ"
    assert (inbox / name).read_text() == "подмена"


async def test_move_never_overwrites(tmp_path):
    from core.work import files
    eng, state = _state_with_runtime(tmp_path)
    (state / "x.md").write_text("старое")
    (state / "memory" / "y.md").write_text("y")
    c = octx(eng)
    out = await files.file_move(c, ["memory/y.md", "memory/x.md"], "")
    assert "already a file x.md" in out
    assert (state / "x.md").read_text() == "старое" and (state / "memory" / "x.md").exists()
    assert (state / "memory" / "y.md").exists() and not (state / "y.md").exists()     # ничего не перемещено
    (tmp_path / "vault" / "Notes" / "y.md").write_text("из хранилища")
    assert "already a file y.md" in await files.file_move(c, ["memory/y.md", "Notes/y.md"], "memory2")   # два с одним именем
    assert (tmp_path / "vault" / "Notes" / "y.md").read_text() == "из хранилища" and not (state / "memory2").exists()


def test_ghost_moment():
    """«Печатает» — только на момент: цепляющее сообщение собеседника → короткий ответ персоны; иначе повода нет."""
    from core.life.ghost import moment
    r = lambda d, t, ts: {"direction": d, "text": t, "ts": ts}
    assert moment([r("in", "ты на меня злишься?", 1), r("out", "нет", 2), r("out", "всё ок", 3)]) == (3, "вопрос")
    assert moment([r("in", "мне сегодня грустно", 1), r("out", "оу", 2)]) == (2, "личное")
    assert moment([r("in", "ок", 1), r("out", "ага", 2)]) is None                          # не цепляет
    assert moment([r("in", "как дела?", 1), r("out", "да норм, сегодня весь день пары были, устала жесть", 2)]) is None
    assert moment([r("out", "привет", 1), r("in", "что делаешь?", 2)]) is None             # последнее — собеседника


async def test_ghost_one_roll_per_moment(tmp_path, monkeypatch):
    eng, ch = make(tmp_path)
    from core.life import ghost
    from core.debug import thoughts
    now = time.time()
    eng.db.add_message(OWNER, "in", "ты на меня злишься?", tg_id=1, sender_id=OWNER, ts=now - 200)
    eng.db.add_message(OWNER, "out", "нет", ts=now - 120)
    monkeypatch.setattr(ghost.S, "quiet_now", lambda ctx: False)
    monkeypatch.setattr("random.random", lambda: 0.99)                                       # не выпало
    posted = []
    monkeypatch.setattr(thoughts, "post", lambda ctx, text, **k: posted.append(text))
    c = octx(eng)
    await ghost.ghost(c)
    await ghost.ghost(c)
    rolls = [e for e in eng.db.events("decision", limit=10)]
    assert len(rolls) == 1                       # один бросок на момент, а не каждую минуту
    assert posted == []                          # промах в «мозг» не шлётся — только в часовую сводку
    eng.cfg.data.setdefault("debug", {})["thoughtsLevel"] = "all"
    thoughts.roll_line(c, "x", 0.1, 0.5)
    assert posted and "❌ нет" in posted[0]      # режим «всё» — как раньше


async def test_brain_shows_checks(tmp_path, monkeypatch):
    """«Мозг»: в карточке хода видно, какой гейт остановил, что увидело зрение и какие подсказки попали в промпт."""
    from core.debug import thoughts
    monkeypatch.setenv("THOUGHTS_BOT_TOKEN", "x")
    posted = []
    monkeypatch.setattr(thoughts, "post", lambda ctx, text, **k: posted.append(text))
    eng, ch = make(tmp_path, [ChatResult("ты чё меня скринишь", [], "x:y"), ChatResult("silent", [], "x:y")])
    await eng.reply([msg(GROUP, "просто болтаем", sender=GUEST, mid=50)])
    card = posted[-1]
    assert "🔍 Проверки" in card and "✗ group_gate: 👥 Группа: молчит — читает" in card and "✓ гейты: " in card
    shot = Media("photo", meta={"description": "Скриншот переписки: она пишет «чувак она спит»", "mine": "чувак она спит"})
    await eng.reply([msg(GROUP, "", sender=GUEST, mid=51, media=[shot])])
    card = posted[-1]
    assert "свои сообщения на скрине: ✅" in card and "📎 подсказки: " in card and "screenshot_of_me" in card
    eng.cfg.data["debug"] = {"thoughtsLevel": "brief"}
    n = len(posted)
    await eng.reply([msg(GROUP, "опять болтаем", sender=GUEST, mid=52)])
    assert len(posted) == n                     # кратко: молча отсеянный ход не шлётся


async def test_brain_level_button(tmp_path):
    eng, ch = make(tmp_path)
    from core.debug import panel as P
    c = octx(eng)
    _, kb = P.scr_tune(c)
    assert any(b["callback_data"] == "brain" and "with checks" in b["text"] for row in kb for b in row)
    _, note = P.act(c, "brain")
    assert eng.cfg.get("debug.thoughtsLevel") == "all" and "everything" in note
    P.act(c, "brain")
    assert eng.cfg.get("debug.thoughtsLevel") == "brief"


def _dice_pick(eng, monkeypatch, r, text="сегодня весь день дома сидел, скучно было"):
    from core.chat import notes
    monkeypatch.setattr("random.random", lambda: r)
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, text)])
    out = notes.dice(c, "") or ""
    return out, next(d for d in c.report["dice"] if d.startswith("реакция/стикер/текст"))


def test_share_voice_only_with_tts(tmp_path, monkeypatch):
    """Голосовое в кубике хода — только если настроен TTS; иначе ход не тратится на voice_send-отказ."""
    eng, ch = make(tmp_path)
    out, d = _dice_pick(eng, monkeypatch, 0.24)
    assert "ГОЛОСОВЫМ" not in out and "просто текст" in d
    eng.cfg.data["voice"] = {"ttsUrl": "http://tts"}
    out, d = _dice_pick(eng, monkeypatch, 0.24)
    assert "VOICE MESSAGE" in out and "→ голосовое" in d
    assert "вслух говорю длинно" not in out                            # манеры голосовых у персоны нет — ничего
    (tmp_path / "persona" / "правила").mkdir(exist_ok=True)
    (tmp_path / "persona" / "правила" / "голос.md").write_text("---\nwhen: voice\n---\nвслух говорю длинно, через «короче»\n")
    out, d = _dice_pick(eng, monkeypatch, 0.24)
    assert "VOICE MESSAGE" in out and "вслух говорю длинно" in out           # манера голосовых — из файлов персоны


def test_share_own_photo_and_meme(tmp_path, monkeypatch):
    eng, ch = make(tmp_path)
    eng.db.set("gallery", {"items": [{"kind": "me", "file": "x.jpg", "description": "я дома скучаю на диване"}]})
    out, d = _dice_pick(eng, monkeypatch, 0.29)                       # <22+5+4 — своё фото, и есть про «дома/скучно»
    assert "a photo of yourself for this" in out and "→ своё фото" in d
    out, d = _dice_pick(eng, monkeypatch, 0.29, text="видел новую тачку")   # фото не про это — словами
    assert "своё фото" not in out and "просто текст" in d
    out, d = _dice_pick(eng, monkeypatch, 0.33)                       # мем, но коллекции нет — текст
    assert "Мемы из" not in out and "просто текст" in d
    (tmp_path / "m.jpg").write_bytes(b"x")
    eng.db.conn.execute("INSERT INTO pics(file, ext, size, kind, status, is_meme, description, added) "
                        "VALUES (?, '.jpg', 1, 'photo', 'ok', 1, 'когда весь день дома', 0)", (str(tmp_path / "m.jpg"),))
    out, d = _dice_pick(eng, monkeypatch, 0.33)
    assert "Memes from your collection for this moment" in out and "→ мем" in d
    out, _ = _dice_pick(eng, monkeypatch, 0.29, text="а ты что сегодня делала вообще?")   # на вопрос — словами
    assert "СВОЁ фото" not in out


def test_proactive_format(tmp_path, monkeypatch):
    eng, ch = make(tmp_path)
    from core.life.proactive import pick_format
    c = octx(eng)
    monkeypatch.setattr("random.random", lambda: 0.1)
    assert pick_format(c)[0] == "текст"                               # выпал мем, но мемов нет
    eng.db.conn.execute("INSERT INTO pics(file, ext, size, kind, status, is_meme, added) VALUES ('m', '.jpg', 1, 'photo', 'ok', 1, 0)")
    assert pick_format(c)[0] == "мем"
    monkeypatch.setattr("random.random", lambda: 0.4)                 # голосовое
    assert pick_format(c)[0] == "текст"                               # без TTS — текстом
    eng.cfg.data["voice"] = {"ttsUrl": "http://tts"}
    assert pick_format(c)[0] == "голосовое"
    (tmp_path / "persona" / "правила").mkdir(exist_ok=True)
    (tmp_path / "persona" / "правила" / "голос.md").write_text("---\nwhen: voice\n---\nвслух говорю длинно\n")
    assert "вслух говорю длинно" in pick_format(c)[1]


async def test_group_share(tmp_path, monkeypatch):
    """Пишет в группу по своей инициативе: только в живую, не сразу после разговора; промах — в сводку; лимит в день."""
    eng, ch = make(tmp_path, [ChatResult("кто идёт вечером гулять", [], "x:y")],
                   extra={"behavior": {"groupShare": {"chancePerHour": 2, "perDay": 1}}})
    from core.life import group_share as G
    monkeypatch.setattr(G.S, "quiet_now", lambda ctx: False)
    c = octx(eng)
    await G.group_share(c)
    assert ch.sent == []                                              # в группе давно никто не писал — мёртво
    eng.db.add_message(GROUP, "in", "чё как", tg_id=1, sender_id=GUEST, ts=time.time() - 600)
    monkeypatch.setattr("random.random", lambda: 0.99)
    await G.group_share(c)
    assert ch.sent == [] and "кубик не выпал" in eng.db.events("decision", limit=5)[0]["data"]
    monkeypatch.setattr("random.random", lambda: 0.0)
    await G.group_share(c)
    assert ch.sent == [(GROUP, "кто идёт вечером гулять")]
    n = len(ch.sent)
    await G.group_share(c)
    assert len(ch.sent) == n                                          # perDay: 1 — больше не пишет


async def test_group_message_marked_read_even_if_silent(tmp_path, monkeypatch):
    """В группе молчит — но сообщение всё равно прочитано (а не висит непрочитанным)."""
    eng, ch = make(tmp_path, [], extra=OPEN)
    read = []

    async def mark(chat_id, msg_id=None):
        read.append((chat_id, msg_id))
    monkeypatch.setattr(ch, "mark_read", mark)
    from core.life import presence
    monkeypatch.setattr(presence.random, "uniform", lambda a, b: 0)
    m = msg(GROUP, "просто болтаем", sender=GUEST, mid=7)
    presence.read_later(Ctx(eng, GROUP, "guest", GUEST, [m]), m)
    await asyncio.sleep(0.01)
    assert read == [(GROUP, 7)]


async def test_proactive_not_twice_without_his_reply(tmp_path, monkeypatch):
    """Первое сообщение без ответа — второй раз разговор не начинает, пока не прошло ignored.afterH (6 ч ±20%)."""
    eng, ch = make(tmp_path, [ChatResult("ну ты где", [], "x:y")])
    c = octx(eng)
    eng.db.add_message(OWNER, "in", "пока", ts=time.time() - 5 * 3600)
    eng.db.add_message(OWNER, "out", "эй", ts=time.time() - 2 * 3600)
    eng.db.set("proactive", {"day": __import__("core.life.state", fromlist=["x"]).day("Europe/Warsaw"), "mood": "обычный", "k": 1,
                             "sent": 1, "last": time.time() - 2 * 3600, "slot": 0})
    monkeypatch.setattr("core.life.state.quiet_now", lambda ctx: False)
    monkeypatch.setattr("random.random", lambda: 0.0)
    from core.life import proactive
    await proactive.proactive(c)
    assert not ch.sent and not eng.llm.reqs


async def test_proactive_mark_without_her_message_does_not_block(tmp_path, monkeypatch):
    """Метка «написала первой» осталась, а самого сообщения персоны в переписке нет (стёрли, не ушло) — не «без ответа»."""
    eng, ch = make(tmp_path, [ChatResult("ну ты где", [], "x:y")])
    c = octx(eng)
    now = time.time()
    eng.db.add_message(OWNER, "in", "ладно я на работу", ts=now - 4 * 3600)
    eng.db.add_message(OWNER, "out", "давай удачи", ts=now - 4 * 3600 + 30)       # ответ дан — это не «без ответа»
    eng.db.set("proactive", {"day": __import__("core.life.state", fromlist=["x"]).day("Europe/Warsaw"), "mood": "обычный", "k": 1,
                             "sent": 1, "last": now - 3 * 3600, "slot": 0})      # «написала первой» — а сообщения нет
    monkeypatch.setattr("core.life.state.quiet_now", lambda ctx: False)
    monkeypatch.setattr("random.random", lambda: 0.0)
    from core.life import proactive
    await proactive.proactive(c)
    assert ch.sent


async def test_proactive_writes_again_when_ignored_but_rarer(tmp_path, monkeypatch):
    """Собеседник не отвечает: уже 2 сообщения персоны без ответа — не замолкает навсегда, а пишет снова, но всё реже; после max — ждёт."""
    from core.life import proactive
    assert proactive.ignored_wait({}, 1, 1) < proactive.ignored_wait({}, 3, 1) <= 24 * 1.2
    assert proactive.ignored_wait({}, 8, 1) is None
    eng, ch = make(tmp_path, [ChatResult("ты там живой вообще", [], "x:y")])
    c = octx(eng)
    now = time.time()
    eng.db.add_message(OWNER, "in", "покойник", ts=now - 60 * 3600)
    eng.db.add_message(OWNER, "out", "сам покойник", ts=now - 60 * 3600 + 30)
    eng.db.add_message(OWNER, "out", "о живой", ts=now - 50 * 3600)
    eng.db.add_message(OWNER, "out", "кстати ваня писал", ts=now - 3 * 3600)    # 2 без ответа, последнее 3 ч назад
    day = __import__("core.life.state", fromlist=["x"]).day("Europe/Warsaw")
    eng.db.set("proactive", {"day": day, "mood": "обычный", "k": 1, "sent": 0, "last": now - 50 * 3600, "slot": 0})
    monkeypatch.setattr("core.life.state.quiet_now", lambda ctx: False)
    monkeypatch.setattr("random.random", lambda: 0.0)
    await proactive.proactive(c)
    assert not ch.sent                                    # 3 ч мало: после 2 без ответа ждёт ~9 ч
    eng.db.conn.execute("UPDATE messages SET ts=? WHERE text='кстати ваня писал'", (now - 20 * 3600,))
    eng.db.set("proactive", {**eng.db.get("proactive"), "slot": 0})
    await proactive.proactive(c)
    assert ch.sent
    sys_text = str(eng.llm.reqs[-1].messages)
    assert "has not answered your last" in sys_text and "do not count" in sys_text and " h," not in sys_text   # не «не отвечает 20 ч»


async def test_proactive_checks_flood_cap_before_the_model(tmp_path, monkeypatch):
    """Уже 4 сообщения персоны без ответа — «написать первой» молчит ДО вызова модели (раньше: ход за деньги, потом срез)."""
    eng, ch = make(tmp_path, [ChatResult("алё", [], "x:y")])
    c = octx(eng)
    now = time.time()
    eng.db.add_message(OWNER, "in", "пока", ts=now - 40 * 3600)
    eng.db.add_message(OWNER, "out", "давай", ts=now - 40 * 3600 + 20)
    for k, h in enumerate((30, 26, 22, 18)):
        eng.db.add_message(OWNER, "out", f"эй {k}", ts=now - h * 3600)
    day = __import__("core.life.state", fromlist=["x"]).day("Europe/Warsaw")
    eng.db.set("proactive", {"day": day, "mood": "обычный", "k": 1, "sent": 0, "last": now - 18 * 3600, "slot": 0})
    monkeypatch.setattr("core.life.state.quiet_now", lambda ctx: False)
    monkeypatch.setattr("random.random", lambda: 0.0)
    from core.life import proactive
    await proactive.proactive(c)
    assert not ch.sent and not eng.llm.reqs
    why = [json.loads(r[0])["r"] for r in eng.db.conn.execute("SELECT data FROM events WHERE kind='decision'")]
    assert any("подряд без ответа" in w for w in why), why


async def test_no_echo_of_what_she_just_sent(tmp_path):
    """Пачку прервали, следующий ход пересказал уже отправленное — эти пузыри второй раз не уходят."""
    from core.core.filters import no_echo
    eng, ch = make(tmp_path)
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    eng.db.add_message(OWNER, "out", "а тебе зачем знать")
    eng.db.add_message(OWNER, "out", "как захочу так и сниму")
    out = no_echo(c, "тебе зачем знать\n\nкак захочу так и сниму.\n\nчасть вообще никому не покажу")
    assert out == "часть вообще никому не покажу"
    assert no_echo(c, "тебе зачем знать\n\nкак захочу так и сниму") is None
    eng.db.conn.execute("UPDATE messages SET ts=ts-600")
    assert no_echo(c, "как захочу так и сниму") == "как захочу так и сниму"          # давно — можно


def test_scene_wants_change_between_scenes(tmp_path):
    from core.chat import scene
    eng, ch = make(tmp_path)
    d = tmp_path / "persona" / "memory"
    d.mkdir(parents=True, exist_ok=True)
    (d / "близость.md").write_text("## нравится\n- a1\n- a2\n- a3\n- a4\n## хочу попробовать\n- n1\n- n2\n- n3\n")
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    picks = []
    for _ in range(3):
        scene.wants(c, {"mode": "секстинг"})
        w = eng.db.get("scene:wants")
        picks.append(w["pick"])
        assert any(x.startswith("n") for x in w["pick"])                      # одно — из «хочу попробовать»
        w["ts"] = 0
        eng.db.set("scene:wants", w)                                          # сцена кончилась
    assert not set(picks[0]) & set(picks[1]) and not set(picks[1]) & set(picks[2])   # не то же, что в прошлый раз


def test_vision_refusal_is_not_a_description():
    from core.chat.gallery_inbox import REFUSAL
    assert REFUSAL.search("I cannot fulfill this request, as I am unable to describe")
    assert not REFUSAL.search("Lying topless on my stomach in bed")


def test_stray_latin_bubble_dropped_when_he_writes_russian(tmp_path):
    from core.core.filters import stray_latin
    eng, ch = make(tmp_path)
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    eng.db.add_message(OWNER, "in", "целую тебя в шею")
    assert stray_latin(c, "Ready.\n\nиду") == "Ready.\n\nиду"                    # нет ключа — выключено
    eng.cfg.set("style.chat.latinOk", ["ok", "lol"])
    assert stray_latin(c, "Ready.\n\nиду") == "иду"
    assert stray_latin(c, "lol\n\nok") == "lol\n\nok"                              # разрешённые словечки
    assert stray_latin(c, "смотри https://x.y") == "смотри https://x.y"
    assert stray_latin(c, "знаю\n\noct 31 = dec 25") == "знаю\n\noct 31 = dec 25"         # формула — не язык
    code = "держи\n\n```python\nnums = [5, 2, 9]\nnums.sort()\n```\n\nне благодари"
    assert stray_latin(c, code) == code                                             # код целиком (сандбокс 18.12)
    eng.db.add_message(OWNER, "in", "how are you")
    assert stray_latin(c, "Ready.") == "Ready."                                     # собеседник пишет по-английски


async def test_reply_lost_to_language_filter_is_retried_once(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("come over", [], "x:y"), ChatResult("иди сюда", [], "x:y")],
                   extra={"style": {"chat": {"latinOk": ["ok"]}}})
    eng.db.add_message(OWNER, "in", "иди ко мне")
    await eng.reply([msg(OWNER, "иди ко мне")])
    assert ch.sent[-1][1] == "иди сюда" and len(eng.llm.reqs) == 2
    assert "not in the other person's language" in eng.llm.reqs[1].messages[-1]["content"] and not eng.llm.reqs[1].tools
    hist = [m["content"] for m in eng.db.history(OWNER) if m["role"] == "assistant"]
    assert hist == ["иди сюда"]                                              # в истории — только то, что ушло


async def test_language_retry_happens_once_then_silence(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("come over", [], "x:y"), ChatResult("still english", [], "x:y")],
                   extra={"style": {"chat": {"latinOk": ["ok"]}}})
    n = len(ch.sent)
    eng.db.add_message(OWNER, "in", "иди ко мне")
    await eng.reply([msg(OWNER, "иди ко мне")])
    assert len(ch.sent) == n and len(eng.llm.reqs) == 2


def test_hidden_notes_and_message_ids_never_sent(tmp_path):
    from core.core.filters import no_notes
    eng, ch = make(tmp_path)
    c = octx(eng)
    assert no_notes(c, "[Событие: он написал в 03:27, он в Варшаве]\n\nо блядь что случилось") == "о блядь что случилось"
    assert no_notes(c, "ну ок\n[Ты не спишь: `sleep_end`.]") == "ну ок"
    assert no_notes(c, "а ты чё\n[/пометки]") == "а ты чё"
    long = "[Что ты знаешь о себе по этой теме (факты/)\n### распорядок\n- встаёт около 9, ложится около часа ночи, пары пн-чт"
    assert no_notes(c, long + "\n\nспать хочу") == "спать хочу"
    assert no_notes(c, "#30000021 я не вру\n---\n---") == "я не вру"
    assert no_notes(c, "#30000010") == ""
    assert no_notes(c, "#7000000001 Петя → тебе: да ну\nживая") == "живая"                # чужая реплика из истории
    assert no_notes(c, "ты → похоже Незнакомцу: ну ок") == ""
    assert no_notes(c, "[[reply_to:123]] да") == "[[reply_to:123]] да"                     # разметка движка — можно
    assert no_notes(c, "смотри #тег и [вот так] вот") == "смотри #тег и [вот так] вот"       # внутри фразы — не трогаем
    assert no_notes(c, "```\n[x]\n```") == "```\n[x]\n```"


def test_verbatim_hidden_text_not_sent(tmp_path):
    from core.core.filters import no_leak
    eng, ch = make(tmp_path)
    c = octx(eng)
    c.report["hidden"] = "Ваши отношения сейчас: стадия 3 «Нравится» 7 дн., на ней очки 37. Он в Варшаве, у него 03:27."
    out = no_leak(c, "ахах ну ладно\n\nВаши отношения сейчас стадия 3 Нравится 7 дн на ней очки 37")
    assert out == "ахах ну ладно"
    assert no_leak(c, "ты в Варшаве что ли") == "ты в Варшаве что ли"                     # пара слов — не цитата
    (tmp_path / "persona" / "реплики.md").write_text("## разное\n- он: а → она: Ваши отношения сейчас стадия 3 Нравится 7 дн\n")
    c.report["hidden"] += " Образец: Ваши отношения сейчас стадия 3 Нравится 7 дн"
    assert no_leak(c, "Ваши отношения сейчас стадия 3 Нравится 7 дн") == "Ваши отношения сейчас стадия 3 Нравится 7 дн"


async def test_turn_passes_hidden_text_to_filters(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("Ты Аня. и всё такое тут написано длинно", [], "x:y")])
    (tmp_path / "persona" / "SOUL.md").write_text("Ты Аня и всё такое тут написано длинно специально для теста.")
    eng.persona = type(eng.persona)(tmp_path / "persona")
    await eng.reply([msg(OWNER, "кто ты")])
    assert not [t for c_, t in ch.sent if "написано длинно" in t]


async def test_plans_for_later_are_kept_and_recalled(tmp_path):
    from core.chat import scene
    from app.llm.base import ChatResult
    import json as _j
    eng, ch = make(tmp_path, [ChatResult(_j.dumps({"liked": [], "try": [],
                                                   "later": ["когда он на созвоне — под стол к нему"]}), [], "x:y"),
                              ChatResult("да", [], "x:y")])
    (tmp_path / "persona" / "memory").mkdir(parents=True, exist_ok=True)
    eng.db.add_message(OWNER, "in", "может как-нибудь в следующий раз под столом пока я на созвоне?")
    eng.db.add_message(OWNER, "out", "запомню")
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    await scene.closeness_nightly(c)
    txt = (tmp_path / "persona" / "memory" / "близость.md").read_text()
    assert "## на потом\n- когда он на созвоне — под стол к нему" in txt
    assert "под столом" in eng.llm.reqs[0].messages[-1]["content"]            # слова «на будущее» — в запрос
    talk = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "у меня опять созвон через час")])
    assert "под стол" in (await scene.plans_note(talk, "") or "")
    assert "созвон через час" in eng.llm.reqs[-1].messages[-1]["content"]   # совпало слово — модель проверила ситуацию
    note = await scene.plans_note(talk, "") or ""
    assert "that very situation" in note and "start it yourself" in note           # совпало — подсказка прямая («start it yourself»)
    eng.db.conn.execute("DELETE FROM messages")
    eng.db.set("plans:fired", {})
    other = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "что на ужин")])
    assert await scene.plans_note(other, "") is None                          # не к месту — не тащит
    assert await scene.plans_note(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "будет дождь когда потом")]), "") is None
    assert "synonyms" in eng.llm.reqs[0].system                               # ночью — план со словами-синонимами


def test_scene_push_sometimes_and_not_at_peak(tmp_path, monkeypatch):
    """Толчок сюжета: в сцене иногда «сделай шаг первой», не чаще раза в 3 минуты, не на пике; шанс — из persona.json."""
    import random as _r
    from core.chat import scene
    eng, ch = make(tmp_path, [])
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "ммм")])
    monkeypatch.setattr(_r, "random", lambda: 0.1)
    assert "next step yourself" in scene.push(c, {"mode": "ролевая"})
    assert scene.push(c, {"mode": "ролевая"}) == ""                           # только что было
    eng.db.set("scene:push", 0)
    assert scene.push(c, {"mode": "ролевая", "phase": "пик"}) == "" and scene.push(c, {"mode": "флирт"}) == ""
    eng.cfg.data.setdefault("behavior", {})["scene"] = {"pushP": 0}
    assert scene.push(c, {"mode": "секстинг"}) == ""


async def test_plan_stays_direct_for_the_next_turns_then_softens(tmp_path, monkeypatch):
    """Ситуация плана совпала — следующие ходы (слова собеседника уже другие) подсказка ещё прямая; через 20 минут вне сцены —
    ничего, в сцене — мягкая."""
    from core.chat import scene
    from app.llm.base import ChatResult
    eng, ch = make(tmp_path, [ChatResult("да", [], "x:y")])
    d = tmp_path / "persona" / "memory"
    d.mkdir(parents=True, exist_ok=True)
    (d / "близость.md").write_text("## на потом\n- когда он на митинге — я сама начну\n")
    eng.db.add_message(OWNER, "in", "я на митинге")
    assert "start it yourself" in await scene.plans_note(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "я на митинге")]), "")
    nxt = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "ну и что ты делаешь")])
    assert "start it yourself" in await scene.plans_note(nxt, "")               # по недавним словам — ещё та ситуация
    t0 = __import__("time").time()
    monkeypatch.setattr(scene.time, "time", lambda: t0 + 25 * 60)
    eng.db.conn.execute("UPDATE messages SET ts = ?", (t0 + 24 * 60,))
    assert await scene.plans_note(nxt, "") is None                             # вне сцены план не тащит
    eng.db.set("scene:card", {"mode": "секстинг", "ts": t0 + 25 * 60})
    assert await scene.plans_note(nxt, "") is None                             # и в сцене не подсказывает (2026-12-19)
    eng.db.add_message(OWNER, "out", "а на следующем митинге я сама начну", ts=t0 + 24 * 60)   # вспомнено без напоминания
    note = await scene.plans_note(nxt, "") or ""
    assert "already recalled" in note and "Do not play" in note and "You agreed" not in note   # второй раз не тянет


async def test_nightly_does_not_write_the_same_plan_twice(tmp_path):
    """Ночная запись трижды записала «под столом на созвоне» разными словами — тот же план второй раз не пишется,
    новый — пишется."""
    from core.chat import scene
    from app.llm.base import ChatResult
    import json as _j
    later = ["Сценку под столом на созвоне оставляем на следующий длинный созвон", "селфи с языком — мой сигнал почти"]
    eng, ch = make(tmp_path, [ChatResult(_j.dumps({"liked": [], "try": [], "later": later}), [], "x:y"),
                              ChatResult("да", [], "x:y"), ChatResult("нет", [], "x:y")])   # дешёвая модель: то же / новое
    d = tmp_path / "persona" / "memory"
    d.mkdir(parents=True, exist_ok=True)
    (d / "близость.md").write_text("## на потом\n- когда он на созвоне — залезть под стол, пока он делает серьёзное лицо\n")
    eng.db.add_message(OWNER, "in", "давай в следующий раз")
    eng.db.add_message(OWNER, "out", "запомню")
    await scene.closeness_nightly(Ctx(eng, OWNER, "owner", OWNER, []))
    txt = (d / "близость.md").read_text()
    assert txt.count("созвон") == 1 and "сигнал почти" in txt
    assert "залезть под стол" in eng.llm.reqs[1].messages[-1]["content"]      # сверка со строками раздела


async def test_plan_word_in_a_scene_is_checked_too(tmp_path):
    """Посреди секстинга «расскажи что делаешь» совпало словом с «пока он делает серьёзное лицо» — без проверки шла
    подсказка «start it yourself». Теперь и в сцене дешёвая модель проверяет ситуацию (сандбокс 2026-12-19)."""
    import time as _t
    from core.chat import scene
    from app.llm.base import ChatResult
    eng, ch = make(tmp_path, [ChatResult("нет", [], "x:y")])
    d = tmp_path / "persona" / "memory"
    d.mkdir(parents=True, exist_ok=True)
    (d / "близость.md").write_text("## на потом\n- когда он на созвоне — залезть под стол, пока он делает серьёзное лицо\n")
    eng.db.set("scene:card", {"mode": "секстинг", "ts": _t.time()})
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "я весь твой, расскажи что делаешь")])
    assert await scene.plans_note(c, "") is None and len(eng.llm.reqs) == 1 and not eng.db.get("plans:fired")


async def test_plan_word_alone_is_not_the_situation(tmp_path):
    """«На работе завал» совпало словом с планом «созвон по работе» — модель говорит «нет»: персона не лезет под стол
    посреди обычного разговора (сандбокс 2026-12-18, «обычный день»)."""
    from core.chat import scene
    from app.llm.base import ChatResult
    eng, ch = make(tmp_path, [ChatResult("нет", [], "x:y")])
    d = tmp_path / "persona" / "memory"
    (d / "близость.md").write_text("## на потом\n- под столом на созвоне (созвон, звонок по работе) — я сама начну\n")
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "да норм, на работе завал")])
    assert await scene.plans_note(c, "") is None
    assert not eng.db.get("plans:fired") and len(eng.llm.reqs) == 1
    assert await scene.plans_note(c, "") is None and len(eng.llm.reqs) == 2   # каждый раз проверяет заново


async def test_card_is_a_scene_when_he_writes_explicitly(tmp_path):
    """Дешёвая модель карточки ответила «нет», а собеседник прямо о своём возбуждении — режим секстинг, не «нет»."""
    from core.chat import scene
    from app.llm.base import ChatResult
    import json as _j
    eng, ch = make(tmp_path, [ChatResult(_j.dumps({"mode": "нет", "happened": "дразнит"}), [], "x:y")])
    eng.db.add_message(OWNER, "out", "смотри на фото")
    eng.db.add_message(OWNER, "in", "у меня привстал...")
    await scene._update(Ctx(eng, OWNER, "owner", OWNER, []), {})
    assert eng.db.get("scene:card")["mode"] == "секстинг"
    dirty = eng.persona.words("dirty")                     # шаблон плагина «Отношения»
    assert dirty.search("у меня стояк") and dirty.search("я кончу") and not dirty.search("урок закончился")


async def test_card_knows_the_plan_being_played(tmp_path):
    """Идёт договорённость «на потом» — карточка о договорённости знает (чтобы отличить ролевую от секстинга)."""
    import time as _t
    from core.chat import scene
    from app.llm.base import ChatResult
    import json as _j
    eng, ch = make(tmp_path, [ChatResult(_j.dumps({"mode": "ролевая", "where": "под его столом"}), [], "x:y")])
    eng.db.set("plans:fired", {"под столом на созвоне": _t.time(), "старое": _t.time() - 5 * 3600})
    eng.db.add_message(OWNER, "out", "я уже под столом")
    await scene._update(Ctx(eng, OWNER, "owner", OWNER, []), {})
    sent = eng.llm.reqs[-1].messages[-1]["content"]
    assert "под столом на созвоне" in sent and "старое" not in sent
    assert "physically next to them" in eng.llm.reqs[-1].system and "Она пишет" not in scene.CARD and eng.db.get("scene:card")["mode"] == "ролевая"
    assert "what you do in it right now" in scene.mode_line({"mode": "ролевая"})


def test_card_line_names_repeats_and_next_step():
    """Карточка называет, что уже повторяется (по смыслу), и следующий новый шаг — чтобы двигать сцену."""
    from core.chat import scene
    assert "In «после» — not a new round" in scene.CARD and "that is enough — empty" in scene.CARD   # после — не заново
    line = scene.card_line({"mode": "ролевая", "stuck": "сиди смирно; держи лицо", "next": "расстегнуть ему ремень"})
    assert "сиди смирно; держи лицо" in line and "nor by meaning" in line
    assert "расстегнуть ему ремень" in line and "take it in this turn" in line
    assert "повторяла" not in scene.card_line({"mode": "ролевая"})


def test_parrot_first_bubble_dropped(tmp_path):
    from core.core.filters import no_parrot
    eng, ch = make(tmp_path)
    c = lambda t: Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, t)])
    assert no_parrot(c("Я хочу больше"), "Больше значит\n\nтогда держись") == "тогда держись"
    assert no_parrot(c("Заставь меня кончить"), "Заставить?\n\nсмотри на меня") == "смотри на меня"
    assert no_parrot(c("я устал"), "устал значит\n\nиди ляг") == "иди ляг"
    assert no_parrot(c("Я хочу больше"), "Больше значит") == "Больше значит"             # одно слово — остаётся
    cc = c("да норм, на работе завал")
    assert no_parrot(cc, "да норм на работе завал") is None and "repeats their words" in cc.report["redo"]   # целиком эхо — заново
    assert no_parrot(c("я устал"), "бедный\n\nиди ляг") == "бедный\n\nиди ляг"
    assert no_parrot(c("я устал"), "а я нет вообще то\n\nиди ляг") == "а я нет вообще то\n\nиди ляг"
    assert no_parrot(c("привет, как день"), "прив\n\nда норм") == "прив\n\nда норм"       # приветствие — не эхо
    assert no_parrot(c("доброе утро"), "доброе\n\nгде мемы") == "доброе\n\nгде мемы"
    assert no_parrot(c("спокойной ночи"), "спокойной\n\nснов") == "спокойной\n\nснов"
    assert no_parrot(c("мне неприятно, понимаешь"), "понимаю\n\nно правда не с кем") == "понимаю\n\nно правда не с кем"
    assert no_parrot(c("ты помнишь что я говорил"), "помню\n\nпро четверг") == "помню\n\nпро четверг"


def test_parrot_keeps_an_answer_to_his_question(tmp_path):
    """An answer to his yes/no question in his own words («so you bought it?» → «yes, I bought it» + more bubbles) — the
    first bubble is the answer, not an echo; cutting it leaves the reply without its point. Echoes stay cut (guard below)."""
    from core.core.filters import no_parrot
    eng, ch = make(tmp_path)
    c = lambda t: Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, t)])
    assert no_parrot(c("так ты купила билеты?"), "да купила\n\nна вечерний сеанс") == "да купила\n\nна вечерний сеанс"
    assert no_parrot(c("ну что, доделала отчёт?"), "Доделала\n\nеле успела к обеду") == "Доделала\n\nеле успела к обеду"


def test_parrot_still_cuts_counter_question_and_mocking_echo(tmp_path):
    """Guard for the 0.5.5 change: his words as a counter-question or a mocking retell stay cut."""
    from core.core.filters import no_parrot
    eng, ch = make(tmp_path)
    c = lambda t: Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, t)])
    assert no_parrot(c("ты вредная"), "я вредная?\n\nна себя посмотри") == "на себя посмотри"
    assert no_parrot(c("ну я опоздал"), "опоздал он\n\nя уже ушла") == "я уже ушла"


def test_parrot_one_word_of_another_form_is_an_answer(tmp_path):
    from core.core.filters import no_parrot
    eng, ch = make(tmp_path)
    c = lambda t: Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, t)])
    assert no_parrot(c("напомни мне про врача"), "напомню\n\nа ты точно запишешься") == "напомню\n\nа ты точно запишешься"
    assert no_parrot(c("хочу больше"), "Больше значит\n\nтогда держись") == "тогда держись"          # guard: two words — as before
    assert no_parrot(c("я устал"), "устал\n\nиди ляг") == "иди ляг"                                   # the very same word is an echo


def test_emoji_repeat_capped(tmp_path):
    """style.chat.emojiRepeat: одно эмодзи не чаще N раз на последние сообщения персоны; нет ключа — не трогаем."""
    from core.core.filters import emoji_repeat
    eng, ch = make(tmp_path)
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    eng.db.add_message(OWNER, "out", "ну посмотрим 😒")
    eng.db.add_message(OWNER, "out", "да не злая я 😒")
    assert emoji_repeat(c, "устала 😒") == "устала 😒"                                   # выключено
    eng.cfg.data.setdefault("style", {}).setdefault("chat", {})["emojiRepeat"] = 2
    assert emoji_repeat(c, "устала 😒\n\nну и ладно 😭") == "устала\n\nну и ладно 😭"
    assert emoji_repeat(c, "😒") == "😒"                                                  # одно эмодзи — как есть
    eng.db.add_message(OWNER, "out", "ок")
    eng.cfg.data["style"]["chat"]["emojiWindow"] = 2
    assert emoji_repeat(c, "ладно 😒") == "ладно 😒"                                    # старое вышло из окна


async def test_photo_caption_not_repeating_her_text(tmp_path):
    from core.core.filters import said_recently
    eng, ch = make(tmp_path)
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    eng.db.add_message(OWNER, "out", "держи 😇 не отвлекайся")
    assert said_recently(c, "не отвлекайся 😇") and not said_recently(c, "это тебе")
    assert "said_recently" in open(__import__("core.chat.gallery", fromlist=["x"]).__file__, encoding="utf-8").read()


def test_nudge_steps_calmer_and_configurable():
    from core.life import nudge
    assert nudge.STEPS["undecided"][0] >= 2 and nudge.STEPS["important"][:2] == [4, 12]
    assert "behavior.nudge.steps" in open(nudge.__file__, encoding="utf-8").read()


async def test_hourly_digest_quiet_when_only_dice_misses(tmp_path, monkeypatch):
    eng, ch = make(tmp_path)
    from core.debug import thoughts
    posted = []
    monkeypatch.setattr(thoughts, "post", lambda ctx, text, **k: posted.append(text))
    hour = int(time.time() // 3600 * 3600)
    def ev(s, o, r):
        eng.db.conn.execute("INSERT INTO events(ts, kind, data) VALUES (?,?,?)",
                            (hour - 1800, "decision", __import__("json").dumps({"s": s, "o": o, "r": r}, ensure_ascii=False)))
    for pc in (4, 7, 15):
        ev("proactive", "skip", f"кубик не выпал (шанс {pc}%, настроение дня «обычный»)")
    ev("group_share", "skip", "кубик не выпал (шанс 6%)")
    await thoughts.hourly_digest(octx(eng))
    assert posted == []                                   # одни промахи кубика — тишина
    eng.db.set("thoughts:digest_hour", 0)
    ev("proactive", "write", "первое сообщение")
    await thoughts.hourly_digest(octx(eng))
    assert len(posted) == 1 and "кубик не выпал ×3" in posted[0]
    eng.db.set("thoughts:digest_hour", 0)
    posted.clear()
    ev("photogen", "error", "кадр не вышел (1): CUDA out of memory")
    ev("photogen", "photo", "флирт · g1 · grok → http · $0.16 · photo")
    await thoughts.hourly_digest(octx(eng))
    rows = posted[0].split("\n")
    i = next(i for i, r in enumerate(rows) if r.startswith("photogen"))
    assert "1" in rows[i] and rows[i + 1].strip().startswith("по пути")   # фото ушло — «сделано», шаги — «по пути»


async def test_grudge_ignored_in_dm_but_writes_in_group(tmp_path, monkeypatch):
    """Не отвечает персоне в личке, а в группе пишет: в группе персона отвечает (с подсказкой поддеть), в личке пишет
    раньше обычной паузы, а эпизод уходит ночью в журнал отношений."""
    from app.plugins import persona_dirs
    state = tmp_path / "state"
    eng, ch = make(tmp_path, [ChatResult("в группе ты живой, а мне ответить не судьба", [], "x:y"),
                              ChatResult("ну понятно всё с тобой", [], "x:y")], extra={**OPEN, "paths": {"state": str(state)},
                              "plugins": {"enabled": ["relationship", "attitude"]}})                   # обида за игнор — в «Обидах»
    eng.persona.extra = lambda: persona_dirs(eng.cfg, eng.reg)
    (tmp_path / "persona" / "реакции.md").write_text("## игнорит меня, а в группе пишет\nподкалываю при всех\n")
    from core.life import grudge, nightly, proactive
    now = time.time()
    eng.db.add_message(OWNER, "in", "покойник", ts=now - 7 * 3600)
    eng.db.add_message(OWNER, "out", "сам покойник", ts=now - 7 * 3600 + 20)
    eng.db.add_message(OWNER, "out", "ты где вообще?", ts=now - 4 * 3600)     # без ответа дольше minH (3 ч)
    assert grudge.ignoring(octx(eng), OWNER) is None                        # в группе не писал — не обида
    monkeypatch.setattr("random.random", lambda: 0.0)

    async def no_wait(sec):
        return None
    monkeypatch.setattr(grudge.asyncio, "sleep", no_wait)
    m = msg(GROUP, "берём подписку?", sender=OWNER, mid=50)
    m.ts = now - 60
    eng.db.add_message(GROUP, "in", m.text, tg_id=50, sender_id=OWNER, ts=m.ts)
    await eng.reply([m])
    assert ch.sent and ch.sent[0][0] == GROUP
    assert "has not answered you in private" not in str(eng.llm.reqs[0].messages[-1])   # a group is a foreign chat:
    assert "подкалываю при всех" not in str(eng.llm.reqs[0].messages[-1])              # grudge_* stays with the owner
    # личка: пауза «2 без ответа» (~9 ч) ещё не прошла, но собеседник пишет в группе — персона пишет сейчас
    monkeypatch.setattr("core.life.state.quiet_now", lambda ctx: False)
    eng.db.set("proactive", {"day": __import__("core.life.state", fromlist=["x"]).day("Europe/Warsaw"), "mood": "обычный",
                             "k": 1, "sent": 0, "last": 0, "slot": 0})
    fresh = {"day": __import__("core.life.state", fromlist=["x"]).day("Europe/Warsaw"), "mood": "обычный", "k": 1, "sent": 0, "last": 0, "slot": 0}
    await proactive.proactive(octx(eng))
    assert ch.sent[-1][0] == GROUP                                          # обида лестницу «без ответа» не снимает: 4 ч — ещё рано
    eng.db.conn.execute("UPDATE messages SET ts=ts-4*3600 WHERE chat_id=?", (OWNER,))   # теперь пауза прошла — шанс поднят обидой
    eng.db.set("proactive", fresh)
    await proactive.proactive(octx(eng))
    assert ch.sent[-1] == (OWNER, "ну понятно всё с тобой")
    assert "the group «чат»" in str(eng.llm.reqs[-1].messages[-1]) and "подкалываю" in str(eng.llm.reqs[-1].messages[-1])
    assert grudge.owner_dm_reason(octx(eng)) is None                       # раз за эпизод
    await grudge.grudge_watch(octx(eng))
    await grudge.grudge_watch(octx(eng))
    assert len(eng.db.get("grudge:log")) == 1
    assert "игнор ×1" in nightly.grudges(octx(eng), "Europe/Warsaw")
    assert "а в «чат» писал" in (state / "memory/relationship.md").read_text()


def test_mood_of_day_reaches_her_replies(tmp_path):
    eng, ch = make(tmp_path)
    from core.life import mood
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "привет")])
    eng.db.set("proactive", {"mood": "обычный"})
    assert mood.mood_note(c, "") is None
    eng.db.set("proactive", {"mood": "болтливый"})
    assert "warmer" in mood.mood_note(c, "")


def test_mat_chance_follows_mood_and_anger(tmp_path):
    eng, ch = make(tmp_path)
    from core.life import mood
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "чё")])
    eng.db.set("proactive", {"mood": "болтливый"})
    assert mood.mat_chance(c, 0.4) == (0.4, "болтливый")
    eng.db.set("proactive", {"mood": "так себе"})
    assert mood.mat_chance(c, 0.4)[0] == pytest.approx(0.56)
    eng.db.set("proactive", {"mood": "так себе", "angry": True})
    assert mood.mat_chance(c, 0.4)[0] == pytest.approx(0.7) and mood.mat_chance(c, 0.4)[1] == "злая"
    assert mood.mat_chance(c, 0.6)[0] == 0.85                       # потолок


async def test_mood_shifts_rarely_from_what_happened(tmp_path, monkeypatch):
    """Утром — один вайб на день; сдвиг — только от заметного события, не больше 2 за день и не чаще раза в 3 ч."""
    eng, ch = make(tmp_path, [ChatResult('{"mood": "болтливый", "why": "он весь вечер со мной болтал и хвалил рисунок"}', [], "x:y"),
                              ChatResult('{"mood": "так себе", "why": "поссорились"}', [], "x:y")])
    from core.life import mood
    from core.life import state as S
    c = octx(eng)
    eng.db.set("proactive", {"day": S.day("Europe/Warsaw"), "mood": "обычный", "k": 1.0, "shifts": []})
    await mood.mood_drift(c)
    assert not eng.llm.reqs                                  # общения не было — модель не зовём
    eng.db.set("mood:checked", 0)
    for t in ("ты так круто нарисовала", "серьёзно лучшая"):
        eng.db.add_message(OWNER, "in", t)
    eng.db.add_message(OWNER, "out", "ахах спс")
    await mood.mood_drift(c)
    st = eng.db.get("proactive")
    assert st["mood"] == "болтливый" and st["k"] == 1.8 and "хвалил" in st["why"]
    assert "хвалил" in mood.mood_note(c, "")
    sys0 = eng.llm.reqs[0].system
    assert "will be back / write later" in sys0 and "now " in sys0           # «приду позже» — не «бросил»
    eng.db.set("mood:checked", 0)
    eng.db.add_message(OWNER, "in", "да пошла ты")
    eng.db.add_message(OWNER, "in", "бесишь")
    eng.db.add_message(OWNER, "out", "сам пошёл")
    await mood.mood_drift(c)
    assert eng.db.get("proactive")["mood"] == "болтливый" and len(eng.llm.reqs) == 1   # 3 ч ещё не прошло — не дёргается
    st = eng.db.get("proactive")
    st["shifts"] = [time.time() - 4 * 3600]
    eng.db.set("proactive", st)
    assert mood.shift(c, "так себе", "поссорились") and not mood.shift(c, "обычный", "помирились")   # 2 за день — предел


async def test_ping_pong_gate_stops_fast_bot_chat(tmp_path):
    """Чужая личка: больше 6 ответов за 10 мин — пауза (другой бот строчит мгновенно). По умолчанию выключено."""
    eng, ch = make(tmp_path, [], extra=OPEN)
    from core.people import guests
    for _ in range(6):
        eng.db.event("turn", chat=GUEST, role="chat")
    assert guests.ping_pong(Ctx(eng, GUEST, "guest", GUEST, [msg(GUEST, "а ты?", sender=GUEST)]), []) is None
    eng.cfg.data.setdefault("behavior", {}).setdefault("limits", {})["burstTurns"] = 6
    eng.db.conn.execute("DELETE FROM events WHERE kind='turn'")
    for _ in range(6):
        eng.db.event("turn", chat=GUEST, role="chat")
    from core.people import guests
    g = guests.ping_pong(Ctx(eng, GUEST, "guest", GUEST, [msg(GUEST, "а ты?", sender=GUEST)]), [])
    assert g and "Слишком частая" in g.reason
    assert guests.ping_pong(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "а ты?")]), []) is None


def test_tool_call_keeps_provider_extra():
    """Gemini 3: thought_signature у вызова инструмента возвращается в истории, иначе следующий запрос — 400."""
    from app.llm.base import ChatResult as CR, ToolCall as TC
    sig = {"google": {"thought_signature": "abc"}}
    m = CR("", [TC("c1", "sticker_send", {"emotion": "lol"}, extra=sig)], "x:y").assistant_message()
    assert m["tool_calls"][0]["extra_content"] == sig
    assert "extra_content" not in TC("c2", "x", {}).to_openai()


# --- язык: ru / en -----------------------------------------------------------------------------
def test_lang_detect():
    from core.chat.lang import detect
    assert detect("hey what are you up to tonight") == "en"
    assert detect("привет чё делаешь вечером") == "ru"
    assert detect("ok lol") is None and detect("ага") is None             # мало букв — не понять
    assert detect("смотри https://example.com/some/long/english/path") is None   # ссылка не считается
    assert detect("ну это прям vibe, короче") is None                    # смесь — не понять


async def test_lang_follows_him_and_sticks(tmp_path):
    """Русская персона: в русском чате пометка «по-русски»; собеседник перешёл на английский — персона тоже; короткое «ok» не сбивает;
    когда персона пишет первой — запомненный язык."""
    eng, ch = make(tmp_path, [ChatResult("ага", [], "x:y"), ChatResult("lol same", [], "x:y"),
                              ChatResult("ok", [], "x:y"), ChatResult("yo", [], "x:y")])
    await eng.reply([msg(OWNER, "привет чё делаешь вечером", mid=1)])
    assert "Reply ONLY in Russian" in eng.llm.reqs[-1].messages[-1]["content"]
    await eng.reply([msg(OWNER, "hey what are you up to tonight", mid=2)])
    assert "Reply ONLY in English" in eng.llm.reqs[-1].messages[-1]["content"]
    await eng.reply([msg(OWNER, "ок", mid=3)])
    assert "Reply ONLY in English" in eng.llm.reqs[-1].messages[-1]["content"]
    await eng.service_turn(OWNER, "напиши ему первой")
    assert "Reply ONLY in English" in eng.llm.reqs[-1].messages[-1]["content"]


async def test_lang_english_persona_and_off_switch(tmp_path):
    """Англоязычная персона: в новом чате — английский; собеседник пишет по-русски — персона по-русски; chat.langAuto=false — всегда свой."""
    eng, ch = make(tmp_path, [ChatResult("hi", [], "x:y")] * 3, extra={"persona": {"language": "en"}})
    await eng.reply([msg(OWNER, "hi", mid=1)])
    assert "Reply ONLY in English" in eng.llm.reqs[-1].messages[-1]["content"]
    await eng.reply([msg(OWNER, "привет как у тебя дела сегодня", mid=2)])
    assert "Reply ONLY in Russian" in eng.llm.reqs[-1].messages[-1]["content"]
    eng.cfg.data["chat"]["langAuto"] = False
    await eng.reply([msg(OWNER, "привет как у тебя дела сегодня", mid=3)])
    assert "Reply ONLY in English" in eng.llm.reqs[-1].messages[-1]["content"]


def test_persona_json_language_key():
    from app.config import persona_layer
    assert persona_layer({"language": "en"})["persona"]["language"] == "en"


async def test_brain_in_english(tmp_path, monkeypatch):
    """«Мозг» англоязычной персоны: обвязка карточки по-английски, текст переписки — как есть."""
    from core.debug import thoughts
    monkeypatch.setenv("THOUGHTS_BOT_TOKEN", "x")
    posted = []
    monkeypatch.setattr(thoughts, "post", lambda ctx, text, **k: posted.append(text))
    eng, ch = make(tmp_path, [ChatResult("lmao no way", [], "x:y"), ChatResult("silent", [], "x:y")],
                   extra={"persona": {"language": "en"}})
    await eng.reply([msg(OWNER, "dude i just fell off my bike", mid=1)])
    card = posted[-1]
    assert "🔍 Checks:" in card and "🗨 Sent:" in card and "lmao no way" in card and "🌐 chat language: en" in card
    assert "Проверки" not in card and "Итог" not in card
    await eng.reply([msg(GROUP, "просто болтаем", sender=GUEST, mid=50)])
    assert "Group: silent — just reading" in posted[-1]
    eng.cfg.data["debug"] = {"lang": "ru"}                              # debug.lang главнее языка персоны
    await eng.reply([msg(GROUP, "опять болтаем", sender=GUEST, mid=51)])
    assert "🔍 Проверки" in posted[-1]


def test_brain_head_translation(tmp_path):
    from core.debug.i18n import tr_head
    eng, ch = make(tmp_path, extra={"persona": {"language": "en"}})
    c = octx(eng)
    assert tr_head(c, "🌦 Настроение: «весёлая» → «уставшая»") == "🌦 Mood: «весёлая» → «уставшая»"
    assert tr_head(c, "🚫 Игнор — Петя: достал") == "🚫 Ignoring — Петя: достал"
    eng2, _ = make(tmp_path / "ru")
    assert tr_head(octx(eng2), "🌦 Настроение: x") == "🌦 Настроение: x"


def test_brain_and_panel_have_no_persona_gender(tmp_path):
    """Строки «мозга» и пульта, описания плагинов — без рода персоны и собеседника: движок не знает рода персоны и собеседника."""
    import json
    import re
    from pathlib import Path
    from core.debug import i18n
    en_rx = re.compile(r"\b(she|her|hers|herself|he|he's|she's|him|his|himself)\b", re.I)
    ru_rx = re.compile(r"(?<![а-яё])(она|её|ей|ней|неё|он|его|ему|него|[а-яё]{3,}(?:ла|лась))(?![а-яё])", re.I)
    ok_ru = {"была", "смогла", "весла", "модель не вернула"}       # не о персоне
    for ru, en in [*i18n.T.values(), *i18n.STATUS.values(), *i18n.PHRASES, *i18n.HEADS.items()]:
        assert not en_rx.search(en), en
        assert not [w for w in ru_rx.findall(ru) if w.lower() not in ok_ru], ru
    for f in Path("plugins").glob("*/plugin.json"):
        d = json.loads(f.read_text(encoding="utf-8"))
        assert not en_rx.search(d.get("summary", "") + " " + d.get("title", "")), f
    eng, _ = make(tmp_path, extra={"persona": {"language": "en"}})
    c = octx(eng)
    assert i18n.tr(c, "уже 4 сообщения подряд без ответа") == "уже 4 messages in a row unanswered"
    assert i18n.tr(c, "тишина посреди сцены — зов") == "went quiet mid-scene — called out"


def test_english_words_find_sticker_moods():
    from core.chat.stickers import _words
    assert "ржу" in _words("lmao")                     # английская эмоция → русская группа (описания стикеров по-русски)
    assert "бесит" in _words("so annoyed")
    assert "нежн" not in _words("не бесит")            # «не» — не «нежно»


def test_editor_sees_english_jokes():
    from core.core.editor import JOKE
    assert JOKE.search("lmaooo bro") and JOKE.search("i'm dead 💀") and JOKE.search("haha")
    assert not JOKE.search("what are you doing")


async def test_nightly_keeps_minor_at_friendship(tmp_path):
    """Младше 18: ночная память не поднимает стадию выше дружбы, даже если модель предложила."""
    state = tmp_path / "state"
    eng, _ = make(tmp_path, [_nightly_reply(stage="3")], extra={"persona": {"age": 16}, "paths": {"state": str(state)}})
    eng.db.add_message(OWNER, "in", "привет, как ты")
    from core.life import nightly
    await nightly.nightly_memory(octx(eng))
    rel = (state / "memory/relationship.md").read_text()
    assert "points: 5" in rel and "stage: 1" in rel and "stage: 3" not in rel      # записано ночной памятью, стадия срезана


def test_panel_in_english(tmp_path):
    """Пульт — один язык, английский (решение владельца 2026-12-19): экраны и надписи кнопок без кириллицы
    (кроме имён файлов персоны и данных из переписки)."""
    import re
    from core.debug import panel as P
    eng, ch = make(tmp_path, extra={"plugins": {"enabled": ["life", "relationship", "promises", "attitude", "free"]}})
    c = octx(eng)
    cyr = re.compile(r"[А-Яа-яЁё]")
    screens = {"main": P.scr_main(c), "persona": P.scr_persona(c), "tune": P.scr_tune(c), "sleep": P.scr_sleep(c),
               "freq": P.scr_freq(c), "plugins": P.scr_plugins(c), "new": P.scr_new(c), "check": P.scr_check(c),
               "sim": P.scr_sim(c), "preset": P.scr_preset(c, "friend"), "card": P.scr_plugin(c, "relationship")}
    for name, (text, kb) in screens.items():
        labels = " ".join(b["text"] for row in kb for b in row)
        assert not cyr.search(labels), (name, labels)
        text = text.replace(str(eng.cfg.get("persona.name") or ""), "")              # имя персоны — данные
        assert not cyr.search(re.sub(r"(?:памяти|факты|правила|примеры|реплики|плагины)[/\\.]\S*", "", text)), (name, text)
    text, kb = P.scr_main(c)
    labels = [b["text"] for row in kb for b in row]
    assert "🧩 Plugins ›" in labels and "⚙️ Settings ›" in labels and "✖️ Close" in labels


async def test_vision_english_line_for_english_brain(tmp_path, monkeypatch):
    """«Мозг» на английском: зрение в том же вызове даёт строку по-английски; описание для движка — по-русски."""
    from core.chat import vision
    from core.debug import thoughts
    assert vision.split_en("кот в коробке\nEN: a cat in a box") == ("кот в коробке", "a cat in a box")
    assert vision.split_en("кот в коробке") == ("кот в коробке", "")
    eng, ch = make(tmp_path, [ChatResult("кот в коробке\nEN: a cat in a box", [], "x:y")],
                   extra={**OPEN, "persona": {"language": "en"}})
    monkeypatch.setattr(vision, "frames", lambda path, kind: [(b"jpg", "image/jpeg")])
    f = tmp_path / "p.jpg"
    f.write_bytes(b"0")
    m = msg(OWNER, "", mid=3, media=[Media("photo", path=str(f))])
    await eng.on_message(m)
    assert m.media[0].meta["description"] == "кот в коробке" and m.media[0].meta["description_en"] == "a cat in a box"
    assert "EN:" in eng.llm.reqs[0].system
    c = Ctx(eng, OWNER, "owner", OWNER, [m])
    assert thoughts.seen_lines([m], c) == ["👁 photo: a cat in a box"]


async def test_nsfw_stickers_only_when_allowed(tmp_path):
    """Пошлые стикеры: по умолчанию никогда; с behavior.media.nsfwStickers — только владельцу в личку; младше 18 — нет; 18+ мемы младшей — нет."""
    from core.chat import memes, stickers
    eng, ch = make(tmp_path, extra=OPEN)
    eng.db.set("stickers", {"packs": {"p": {"title": "p", "stickers": [{"emoji": "😏", "desc": "пошлый кот подмигивает, секс"}]}}})
    assert "No described" in await stickers.sticker_send(octx(eng), about="подмигивает")
    eng.cfg.data.setdefault("behavior", {}).setdefault("media", {})["nsfwStickers"] = True
    assert (await stickers.sticker_send(octx(eng), about="подмигивает")).startswith("Sent")
    guest = Ctx(eng, STRANGER, "guest", STRANGER, [])
    assert "No described" in await stickers.sticker_send(guest, about="подмигивает")
    eng.cfg.data["persona"]["age"] = 17
    assert "No described" in await stickers.sticker_send(octx(eng), about="подмигивает")
    f = tmp_path / "x.jpg"
    f.write_bytes(b"x" * 10)
    pid, _ = memes.add_pic(octx(eng), str(f), is_meme=True)
    eng.db.conn.execute("UPDATE pics SET status='ok', nsfw=1, description='пошлый мем', tags='пошлое' WHERE id=?", (pid,))
    assert "NOTHING" in await memes.send_pic(octx(eng), "пошлое", True)


async def test_stickers_not_sent_without_nsfw_words(tmp_path):
    """Нечем отличить откровенный стикер (нет words.md «## nsfw_sticker») — стикеры не уходят, кроме разрешённых."""
    from core.chat import stickers
    eng, ch = make(tmp_path, extra=OPEN)
    eng.db.set("stickers", {"packs": {"p": {"title": "p", "stickers": [{"emoji": "😏", "desc": "кот подмигивает"}]}}})
    eng.persona.extra = None
    assert "unavailable" in await stickers.sticker_send(octx(eng), about="подмигивает") and not ch.sent
    eng.cfg.data.setdefault("behavior", {}).setdefault("media", {})["nsfwStickers"] = True
    assert (await stickers.sticker_send(octx(eng), about="подмигивает")).startswith("Sent")


def _plan_items():
    return [{"from": "00:00", "to": "12:00", "what": "дома, проснулась, собираюсь", "busy": False},
            {"from": "12:00", "to": "23:00", "what": "пары, три штуки", "busy": True},
            {"from": "23:00", "to": "24:00", "what": "дома", "busy": False}]


def test_dayplan_parse_and_clean():
    from core.life.dayplan import clean, parse_lines
    items = parse_lines("- 9:00-10:30 дорога\n14:30–18:10 пары [занята]\nмусор\n22:00-01:00 дома")
    assert [i["from"] for i in items] == ["09:00", "14:30", "22:00"]
    assert items[1]["busy"] and items[1]["what"] == "пары" and not items[0]["busy"]
    assert items[2]["to"] == "24:00"                                     # через полночь — до конца дня
    assert clean([{"from": "25:00", "to": "26:00", "what": "x"}, "x", {"from": "10:00", "to": "11:00"}]) == []


async def test_dayplan_made_once_noted_and_sets_busy(tmp_path, monkeypatch):
    """Нет плана — фоновая задача составляет его один раз; пометка в ходе с владельцем; busy-блок ставит занятость."""
    import json as _json
    from core.life import dayplan as D
    eng, ch = make(tmp_path, [ChatResult(_json.dumps({"items": _plan_items()}), [], "x")])
    monkeypatch.setattr(D.S, "hour_in", lambda tz, ts=None: 13)
    for i in range(80):                                                        # утро — не теряется за болтовнёй
        eng.db.add_message(OWNER, "in", f"болтаем {i}")
    eng.db.add_message(OWNER, "out", "через час пары")
    for i in range(70):
        eng.db.add_message(OWNER, "out", f"болтаю {i}")
    c = octx(eng)
    await D.dayplan_tick(c)
    assert D.today(c)["items"][1]["what"] == "пары, три штуки"
    assert "через час пары" in eng.llm.reqs[0].messages[0]["content"]        # сказанное сегодня — в основе плана
    from app.persona import state_dir
    assert not (state_dir(eng.cfg) / "memory" / "life-log.md").exists()        # life-log больше не растёт: план — только в state
    assert "пары, три штуки" in eng.db.get("dayplan:history")[-1]["plan"]
    await D.dayplan_tick(c)                                                    # второй раз модель не зовём
    assert len(eng.llm.reqs) == 1
    noon = D.current(c, ts=_her_ts(eng, 13))[0]
    assert noon["busy"]
    monkeypatch.setattr(D, "current", lambda ctx, plan=None, ts=None: (noon, None))
    monkeypatch.setattr(D, "_now", lambda: _her_ts(eng, 13))                 # «сейчас» — полдень персоны, а не время прогона
    D._apply_busy(c)
    assert D.S.busy(eng.db) and eng.db.get("busy")["byPlan"]
    note = D.dayplan_note(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "ты где")]), "ты где")
    assert "пары, три штуки" in note and "day_plan" in note


def _her_ts(eng, hour):
    import datetime as _dt
    from zoneinfo import ZoneInfo
    n = _dt.datetime.now(ZoneInfo(eng.cfg.get("persona.tz")))
    return n.replace(hour=hour, minute=0, second=0, microsecond=0).timestamp()


async def test_dayplan_tool_rewrites_and_frees_busy(tmp_path, monkeypatch):
    from core.life import dayplan as D
    eng, ch = make(tmp_path)
    c = octx(eng)
    D.save(c, D.clean(_plan_items()), "утро")
    eng.db.set("busy", {"until": time.time() + 3600, "why": "пары", "byPlan": True})
    monkeypatch.setattr(D, "current", lambda ctx, plan=None, ts=None: ({"from": "00:00", "to": "24:00", "what": "дома", "busy": False}, None))
    out = await D.day_plan(c, "00:00-24:00 пары отменили, сижу дома")
    assert "отменили" in out and not D.S.busy(eng.db)                         # план поменялся — занятость от плана снята
    assert "Could not read the plan" in await D.day_plan(c, "просто дома")


def test_dayplan_no_note_in_groups_or_asleep(tmp_path):
    from core.life import dayplan as D
    eng, ch = make(tmp_path)
    D.save(octx(eng), D.clean(_plan_items()), "утро")
    g = D.dayplan_note(Ctx(eng, GROUP, "group", OWNER, [msg(GROUP, "x", OWNER)]), "x")   # в группе — только «сейчас»
    assert g.startswith("[You right now") and "plan" not in g
    eng.db.set("sleep", {"asleep": True, "wakeAt": time.time() + 3600})
    assert D.dayplan_note(octx(eng), "x") is None


def test_minor_followup_does_not_interrupt(tmp_path):
    """Собеседник дописал «or no» / «lol», пока персона печатала, — готовый ответ не выкидывается; вопрос или длинное — выкидывается."""
    eng, ch = make(tmp_path)
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "what menace means")])
    since = time.time() - 1
    for t in ("or no", "fuck"):
        m = msg(OWNER, t)
        eng.last_inbound[OWNER] = m
        eng._recent_in.setdefault(OWNER, []).append(m)
    assert not eng._interrupted(c, since)
    assert all(eng.minor(msg(OWNER, t)) for t in ("ахахах", "😭", "*menace", "lmao ok", ")))"))
    assert not any(eng.minor(msg(OWNER, t)) for t in ("будет потом", "нет", "later then"))   # это уже ответ — перебивает
    m = msg(OWNER, "wait what?")
    eng.last_inbound[OWNER] = m
    eng._recent_in[OWNER].append(m)
    assert eng._interrupted(c, since)


def test_burst_detected(tmp_path):
    eng, ch = make(tmp_path)
    assert not eng.burst(OWNER)
    eng._recent_in[OWNER] = [msg(OWNER, "a"), msg(OWNER, "b")]
    assert eng.burst(OWNER)


def test_cap_unanswered_trims_own_flood(tmp_path):
    from core.chat.flood import cap_unanswered
    eng, ch = make(tmp_path)
    t = time.time() - 3600
    eng.db.add_message(OWNER, "in", "привет", ts=t)
    eng.db.add_message(OWNER, "out", "привет)", ts=t + 5)                      # ответ персоны — не в счёт
    for i in range(2):
        eng.db.add_message(OWNER, "out", f"я {i}", ts=t + 600 * (i + 1))      # дописки персоны
    own = octx(eng)                                                            # пишет первой — без сообщения собеседника
    assert cap_unanswered(own, "раз\n\nдва\n\nтри") == "раз\n\nдва"            # 2 уже есть, лимит 4
    for i in range(2):
        eng.db.add_message(OWNER, "out", f"ещё {i}", ts=t + 1800 + 600 * i)
    assert cap_unanswered(own, "ну??") is None                                 # лимит выбран — молчит
    reply = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "x")])
    assert cap_unanswered(reply, "раз\n\nдва\n\nтри") == "раз\n\nдва\n\nтри"   # ответ собеседнику — не режем


async def test_old_chat_on_first_run_not_announced(tmp_path):
    """Первый запуск на аккаунте, где группа уже была: осматривается молча, владельцу не рассказывает «меня добавили»."""
    eng, ch = make(tmp_path)
    await eng.on_joined(GROUP, "Работа", "группа", [msg(GROUP, "привет всем", 300)], old=True)
    assert eng.llm.reqs == [] and eng.db.get("join:note") is None


def test_owner_lang_level_note(tmp_path):
    from core.chat.lang import lang_note
    eng, ch = make(tmp_path, extra={"owner": {"langLevel": {"en": "B2"}}, "persona": {"language": "en"}})
    note = lang_note(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "what does menace mean")]), "x")
    assert "B2" in note and "explain" in note
    assert "B2" not in (lang_note(Ctx(eng, GROUP, "group", OWNER, [msg(GROUP, "what does it mean guys", OWNER)]), "x") or "")


def test_screenshot_note_says_whose_chat_and_caption(tmp_path):
    """Скрин лички персоны кинули в группу с подписью — персона знает, что переписка её и подпись про неё; с кем она, в
    чужом чате не говорится (docs/architecture.md §9), в личке владельца — говорится."""
    eng, ch = make(tmp_path, [], extra=OPEN)
    from core.chat import vision
    eng.db.add_message(GUEST, "out", "по идее должна уметь делать красиво")
    hit, where = vision.mine_hit(Ctx(eng, GROUP, "trusted", OWNER, []),
                                 "Скриншот: девушка пишет «по идее должна уметь делать красиво»")
    assert hit and where == GUEST
    shot = Media("photo", meta={"description": "скрин", "mine": hit, "mine_from": where})
    c = Ctx(eng, GROUP, "trusted", OWNER, [msg(GROUP, "Че она сама с собой общается", sender=OWNER, mid=5, media=[shot])])
    note = vision.screenshot_of_me(c, "")
    assert "Петя" not in note and "сама с собой" in note and "about YOU" in note and "everyone in the group" in note
    own = vision.screenshot_of_me(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "глянь", media=[shot])]), "")
    assert "private chat with Петя" in own and hit in own


def test_crosschat_group_sees_dm_and_dm_sees_group(tmp_path):
    eng, ch = make(tmp_path, [], extra=OPEN)
    from core.chat import crosschat
    eng.db.add_message(GROUP, "in", "у меня новая немного невменяемая", sender_id=OWNER)
    eng.db.add_message(GROUP, "in", "ахах", sender_id=GUEST)
    eng.db.add_message(GUEST, "in", "тайное общество", sender_id=GUEST)
    eng.db.add_message(GUEST, "out", "профи конспирации")
    eng.db.add_message(OWNER, "in", "секрет владельца", sender_id=OWNER)
    g = Ctx(eng, GROUP, "trusted", OWNER, [msg(GROUP, "завязывайте", sender=OWNER, mid=3)])
    n = crosschat.group_dm_note(g, "")
    assert "Петя" in n and "конспирации" not in n and "тайное" not in n and "секрет владельца" not in n   # строки лички в группу не идут; личка владельца — не сюда
    d = Ctx(eng, GUEST, "guest", GUEST, [msg(GUEST, "ну чё", sender=GUEST, mid=4)])
    assert "невменяемая" in crosschat.dm_group_note(d, "")
    assert crosschat.dm_group_note(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "чё")]), "") is None
    eng.cfg.data.setdefault("chat", {})["crossChat"] = False
    assert crosschat.group_dm_note(g, "") is None


def test_about_me_note_third_person_and_former_names(tmp_path):
    eng, ch = make(tmp_path, [], extra={**OPEN, "account": {"formerNames": ["Аня"], "thirdPerson": ["её", "бот"]}})
    from core.chat import crosschat
    c = lambda t: Ctx(eng, GROUP, "trusted", OWNER, [msg(GROUP, t, sender=OWNER, mid=6)])
    assert crosschat.about_me_note(c("кто пойдёт на обед"), "") is None
    n = crosschat.about_me_note(c("Бтв аня мертва"), "")
    assert "Аня" in n and "NOT you" in n and "not that persona" in n
    assert "third person" in crosschat.about_me_note(c("теперь Лиза её игнорит"), "")
    from app.config import DEFAULTS
    eng.cfg.data["account"] = dict(DEFAULTS["account"])   # по умолчанию — только слова без рода
    assert crosschat.about_me_note(c("теперь Лиза её игнорит"), "") is None
    assert "«бот»" in crosschat.about_me_note(c("бот опять молчит"), "")



async def test_owner_marked_in_group(tmp_path):
    """В группе владелец подписан ником из Telegram — модель должна знать, что это владелец («твой владелец»)."""
    eng, ch = make(tmp_path, [ChatResult("NO_REPLY", [], "x:y")])
    eng.db.add_message(GROUP, "in", "раньше", sender_id=OWNER)
    last = eng.format_batch([msg(GROUP, "заебался фиксить", sender=OWNER, mid=8, sender_name="Миша"),
                             msg(GROUP, "ахах", sender=GUEST, mid=9, sender_name="Петя")], "trusted")["content"]
    assert "Миша (your owner — Друг): заебался" in last and "Петя: ахах" in last
    from app.render import row_line
    row = eng.db.conn.execute("SELECT * FROM messages WHERE chat_id=? AND text='раньше'", (GROUP,)).fetchone()
    assert "your owner" in row_line(eng.db, eng.cfg, row)
    assert "your owner" not in eng.format_batch([msg(OWNER, "чё", mid=10)], "owner")["content"]   # в личке — без пометок


async def test_sim_judge_numbers_her_lines_and_report(tmp_path):
    """sim: судья видит реплики персоны с номерами (чтобы назвать худшие), в роли judge; отчёт — средние по осям."""
    from tools.builder import sim

    class LLM:
        async def chat(self, req, role="chat", prefer=None):
            self.role, self.body = role, req.messages[0]["content"]
            return ChatResult('ок {"context": 4, "alive": 3, "character": 4, "sense": 2, "overall": 3, '
                              '"bad": [{"n": 2, "why": "выдумала"}], "good": "живая"}', [], "x:y", usage={"cost": 0.002})

    class E:
        llm = LLM()
    j = await sim._judge(E(), "карточка", "утро", "цель", [("он", "привет"), ("она", "ку"), ("она", "я в Париже"), ("он", "чё")])
    assert E.llm.role == "judge" and "[2] она: я в Париже" in E.llm.body and j["sense"] == 2
    res = {"name": "Аня", "model": "x", "judge_model": "y", "cost": {"bot": 0.1, "judge": 0.0},
           "avg": {a: j[a] for a in sim.AXES}, "scenarios": [{"title": "утро", "goal": "цель", "convo": [("она", "ку")], "judge": j}]}
    md = sim.report(res)
    assert "| 4 | 3 | 4 | 2 | 3 |" in md and "❌ [2] выдумала" in md


def test_sim_owner_examples_only_his(tmp_path):
    from tools.builder.sim import owner_examples
    db = DB(tmp_path / "x.db")
    db.add_message(OWNER, "in", "чё как", sender_id=OWNER)
    db.add_message(OWNER, "out", "норм")
    db.add_message(GUEST, "in", "чужое", sender_id=GUEST)
    db.close()
    assert owner_examples(str(tmp_path / "x.db"), OWNER) == ["чё как"]
    assert owner_examples(None, OWNER) == []


async def test_sim_busy_catch_up(tmp_path):
    """Прогон: занятость придержала сообщения собеседника — «время прошло», персона отвечает на накопленное (как задача busy_pending)."""
    from tools.builder import sim
    eng, ch = make(tmp_path, [ChatResult("сорян, на паре была", [], "x:y")])
    eng.db.add_message(OWNER, "in", "ты где", tg_id=3, sender_id=OWNER, ts=time.time() - 300)   # придержанное лежит в messages
    eng.db.set("busy", {"until": time.time() + 3600, "why": "пара", "pending": True, "nextReplyAt": time.time() + 900, "held": [{"id": 3, "ts": time.time() - 300}]})
    await sim._time_passes(eng, OWNER)
    assert [t for _, t in ch.sent] == ["сорян, на паре была"] and not eng.db.get("busy").get("pending")


def test_chatty_caps_bubbles_per_turn(tmp_path):
    """4 длинных абзаца не режутся в 9+ сообщений: дробим, пока влезаем в chat.maxBubbles."""
    from core.core.filters import chatty
    eng, ch = make(tmp_path, extra={"style": {"chat": {"splitWords": 4, "dropCommas": 0, "maxBubbles": 6}}})
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "чё")])
    text = "\n\n".join(["раз два три четыре пять. шесть семь восемь девять десять."] * 4)
    out = chatty(c, text).split("\n\n")
    assert len(out) <= 6 and "".join(out).count("раз") == 4
    eng.cfg.data["style"]["chat"]["maxBubbles"] = 0
    assert len(chatty(c, text).split("\n\n")) == 8


def test_reply_quote_for_message_buried_under_her_bubbles(tmp_path):
    """Собеседник написал, пока шла дописка, — пузыри персоны ушли после: ответ на это — с цитатой."""
    from core.chat import notes
    eng, ch = make(tmp_path)
    eng.db.add_message(OWNER, "out", "первое", ts=time.time() - 30)
    eng.db.add_message(OWNER, "in", "будет потом", tg_id=77, sender_id=OWNER, ts=time.time() - 20)
    eng.db.add_message(OWNER, "out", "я кстати за стойкой", ts=time.time() - 10)
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "будет потом", mid=77)])
    assert "[[reply_to:77]]" in notes.dice(c, "")


def test_broken_reply_tag_never_reaches_him():
    """Оборванная метка «[[reply_to» отдельным пузырём и метка в подписи к фото — вырезаются."""
    from app.text import split_bubbles, strip_tags
    assert [b.text for b in split_bubbles("[[reply_to\n\nну да")] == ["ну да"]
    assert strip_tags("[[reply_to:102]] да сижу туплю") == "да сижу туплю"
    assert strip_tags("ок [[reply_to:]]") == "ок"


def test_history_keeps_only_what_was_sent():
    """Текст рядом с вызовом инструмента и урезанное/заглушённое фильтрами — не «сказано» в истории персоны."""
    from app.engine import _as_sent
    added = [{"role": "assistant", "content": "щас кину стикер", "tool_calls": [{"id": "1"}]},
             {"role": "tool", "tool_call_id": "1", "content": "ок"},
             {"role": "assistant", "content": "раз\n\nдва\n\nтри"}]
    out = _as_sent(added, ["раз", "два"])
    assert out[0]["content"] == "" and out[-1]["content"] == "раз\n\nдва"
    assert [m["role"] for m in _as_sent(added, [])] == ["assistant", "tool"]    # ничего не ушло — реплики нет


def test_repeats_note_catches_english_and_short_phrases(tmp_path):
    from core.chat import notes
    eng, ch = make(tmp_path)
    for t in ("you first", "You first.", "kevin is thriving", "the dramatic basil"):
        eng.db.add_message(OWNER, "out", t)
    eng.db.add_message(OWNER, "out", "so dramatic today")
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "what are you doing tonight then")])
    n = notes.dice(c, "")
    assert "«you first»" in n and "dramatic" in n


def test_leaked_reasoning_paragraphs_dropped(tmp_path):
    """Рассуждения модели («sending the meme maybe? … I'd skip», «continue: … 3-4 bubbles») — не уходят; обычное — уходит."""
    from core.core.filters import clean
    eng, ch = make(tmp_path)
    c = octx(eng)
    text = ("payment bugs are the worst\n\nsending the meme maybe? it's a stretch. I'd skip.\n\n"
            "continue: ask what he's found? Let me keep it short - 3-4 bubbles. so you're fixing a ghost\n\nthat's a curse")
    assert clean(c, text) == "payment bugs are the worst\n\nthat's a curse"
    assert clean(c, "let me guess, you skipped lunch") == "let me guess, you skipped lunch"
    assert clean(c, "he sent a very short message. Reply with one short message, no additions\n\nmind reader now") == "mind reader now"
    assert clean(c, "стикер не нашелся так что\n\nну короче ору") == "ну короче ору"
    assert clean(c, "couldn't find the sticker lol\n\nanyway") == "anyway"
    assert clean(c, "he sent me a meme lol") == "he sent me a meme lol"


def test_avatar_cooldown_skipped_when_he_asks(tmp_path):
    """Аву меняет не чаще раза в 3 часа; по просьбе владельца — сразу. Чужая просьба кулдаун не снимает."""
    eng, ch = make(tmp_path, extra=OPEN)
    from core.chat.gallery import avatar_set
    f = tmp_path / "mii.jpg"
    f.write_bytes(b"x")
    eng.db.set("gallery", {"items": [{"id": "m", "kind": "me", "file": str(f), "description": "мой мии аватар"}]})
    eng.db.set("avatar", {"last": time.time() - 60, "id": "old"})
    own = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "поставь мии на аву")])
    assert "too early" in asyncio.run(avatar_set(own, id="m"))
    assert "Avatar changed" in asyncio.run(avatar_set(own, id="m", asked=True))
    eng.db.set("avatar", {"last": time.time() - 60, "id": "m"})
    guest = Ctx(eng, GUEST, "trusted", GUEST, [msg(GUEST, "поставь мии")])
    assert "too early" in asyncio.run(avatar_set(guest, id="m", asked=True))
    assert "not changed" in asyncio.run(avatar_set(own, query="аниме лиса", asked=True))


def test_russian_paragraphs_cut_in_english_chat(tmp_path):
    """Английский чат: абзац по-русски (сбой на язык описаний стикеров) вырезается, остальное уходит."""
    eng, ch = make(tmp_path)
    from core.chat.lang import wrong_lang
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "what do you think about this sticker")])
    eng.db.set(f"lang:{OWNER}", "en")
    assert wrong_lang(c, "нет\n\nabout what") == "about what"
    assert wrong_lang(c, "смешно но воображение у тебя") == ""
    assert wrong_lang(c, "kurwa this is so bad\n\nok") == "kurwa this is so bad\n\nok"
    assert wrong_lang(c, "he said «привет» lmao ok") == "he said «привет» lmao ok"
    eng.db.set(f"lang:{OWNER}", "ru")
    assert wrong_lang(c, "нет") == "нет"


async def test_restart_wipes_memory_but_keeps_facts_and_stage(tmp_path):
    """/restart: memory/*.md — в копию (кроме стадии отношений), история и дневник всех чатов — сброшены; чужим — нельзя."""
    eng, ch = make(tmp_path, [], extra=OPEN)
    from app.persona import state_dir, runtime_dir
    from core.core import menu as M
    mem = state_dir(eng.cfg) / "memory"
    mem.mkdir(parents=True, exist_ok=True)
    (mem / "life-log.md").write_text("- 2026-12-10 — смена в кофейне")
    (mem / "relationship.md").write_text("---\nstage: 2\n---")
    eng.db.set("dayplan", {"items": [1]})
    eng.db.set("journal", [1])
    eng.db.add_message(GROUP, "in", "старое сообщение")
    eng.db.append_history(GROUP, [{"role": "user", "content": "старое"}])
    assert eng.db.history(GROUP)
    old = eng.db.session(GROUP)
    guest = Ctx(eng, GUEST, "trusted", GUEST, [msg(GUEST, "x")])
    assert await M.restart_cmd(guest, msg(GUEST, "/restart")) is None
    assert (mem / "life-log.md").exists()
    assert await M.restart_cmd(octx(eng), msg(OWNER, "/restart")) == "drop"
    assert not (mem / "life-log.md").exists() and (mem / "relationship.md").exists()
    backups = list((runtime_dir(eng.cfg) / "backups").glob("restart-*/life-log.md"))
    assert backups and "кофейне" in backups[0].read_text()
    assert eng.db.get("dayplan") is None and eng.db.get("journal") is None
    assert eng.db.get("journal:cursor")[str(GROUP)] > time.time() - 60          # дневник не перепишет стёртый день
    assert eng.db.session(GROUP) != old and eng.db.history(GROUP) == []


def test_night_window_and_goodbye_whole_words(tmp_path):
    """Окно сна 0–3 — это не «весь день»; прощание из примеров ловится целым словом, а не внутри «tonight»/«design»."""
    from core.life import state as S
    from core.life.sleep import goodbye_rx
    import re as _re
    assert S.in_hours(1, 0, 3) and not S.in_hours(19, 0, 3)
    assert S.in_hours(23, 22, 5) and S.in_hours(2, 22, 5) and not S.in_hours(12, 22, 5)
    eng, ch = make(tmp_path)
    (eng.persona.root / "примеры.md").write_text("## прощание\n- night\n- gn\n", encoding="utf-8")
    c = octx(eng)
    bye = goodbye_rx(c)
    assert _re.search(bye, "ok gn", _re.I) and _re.search(bye, "night", _re.I)
    assert not _re.search(bye, "what are you doing tonight", _re.I)
    assert not _re.search(bye, "stuck on this design", _re.I)


async def test_same_photo_not_twice_a_day_in_chat(tmp_path):
    """Своё фото в этот чат — не чаще раза в сутки; по id (попросили именно его) — можно."""
    eng, ch = make(tmp_path, extra=OPEN)
    from core.chat.gallery import media_send
    f = tmp_path / "bed.jpg"
    f.write_bytes(b"x")
    eng.db.set("gallery", {"items": [{"id": "b", "kind": "me", "file": str(f), "ext": ".jpg", "description": "я читаю на кровати"}]})
    c = octx(eng)
    assert "Sent" in await media_send(c, kind="me", query="кровать")
    assert "already sent" in await media_send(c, kind="me", query="кровать")
    assert "already sent" in await media_send(c, kind="me")
    assert "Sent" in await media_send(c, id="b")
    g = Ctx(eng, GUEST, "trusted", GUEST, [msg(GUEST, "фотку")])
    assert "NOTHING was sent" in await media_send(g, kind="me")           # в чужой чат фото персоны не уходят


async def test_lang_switches_on_short_russian_burst(tmp_path):
    """Англоязычная персона: «привет» + «как ты» — по отдельности коротко, вместе — русский; одно «ок» не переключает."""
    eng, ch = make(tmp_path, [ChatResult("hi", [], "x:y")] * 3, extra={"persona": {"language": "en"}})
    await eng.reply([msg(OWNER, "ок", mid=1)])
    assert "Reply ONLY in English" in eng.llm.reqs[-1].messages[-1]["content"]
    await eng.reply([msg(OWNER, "привет", mid=2), msg(OWNER, "как ты", mid=3)])
    assert "Reply ONLY in Russian" in eng.llm.reqs[-1].messages[-1]["content"]


async def test_private_photo_only_to_him(tmp_path):
    """Фото с private — только владельцу в личку: другу и в группу не уходит и не предлагается."""
    eng, ch = make(tmp_path, extra=OPEN)
    from core.chat.gallery import media_send
    from core.chat.notes import on_topic_me
    f = tmp_path / "p.jpg"
    f.write_bytes(b"x")
    eng.db.set("gallery", {"items": [{"id": "p", "kind": "me", "file": str(f), "ext": ".jpg", "description": "мой наряд крупно", "private": True}]})
    friend = Ctx(eng, GUEST, "trusted", GUEST, [msg(GUEST, "покажи наряд")])
    assert "Sent" not in await media_send(friend, kind="me")
    assert on_topic_me(friend, "покажи наряд") is None
    assert on_topic_me(octx(eng), "покажи наряд") == "мой наряд крупно"
    assert "Sent" in await media_send(octx(eng), kind="me")


async def test_gif_taste_and_flavored_search(tmp_path):
    """style.gifs: второй поиск со словом персоны, вкус — в промпте выбора; уходит гифка из того запроса, где выбрана."""
    eng, ch = make(tmp_path, [ChatResult("6 | кот-мем орёт", [], "x:y")], extra=OPEN)
    eng.cfg.data.setdefault("style", {})["gifs"] = {"taste": "мемы, коты, аниме; не сток-реакции", "flavors": ["meme"]}
    from core.chat import gifs
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "я опять всё сломал")])
    out = await gifs.gif_send(c, "shocked", "в шоке")
    assert out.startswith("Sent")
    assert ch.gif_queries == ["shocked", "shocked meme"] and ch.gifs == [(OWNER, "shocked meme", 1)]
    assert "не сток-реакции" in eng.llm.reqs[-1].system


async def test_sticker_no_random_when_nothing_fits(tmp_path):
    """Нет стикера по смыслу — не шлёт случайный (фак вместо «растаяла»), а говорит, что ничего не ушло."""
    eng, ch = make(tmp_path, extra=OPEN)
    from core.chat import stickers
    eng.db.set("stickers", {"packs": {"p": {"title": "p", "stickers": [{"desc": "кот показывает средний палец, презрение", "emoji": "🖕"},
                                                          {"desc": "кот обнимает сердечко, нежность, люблю", "emoji": "🥰"}]}}})
    c = octx(eng)
    out = await stickers.sticker_send(c, about="банан на велосипеде")
    assert "NOTHING was sent" in out and not eng.db.get(f"sticker_sent:{OWNER}")
    out = await stickers.sticker_send(c, about="люблю, нежность")
    assert out.startswith("Sent") and "сердечко" in out


async def test_photo_goes_after_her_text(tmp_path):
    """В ответе владельцу фото уходит после текста персоны («ok fine. one» → фото), а не до."""
    eng, ch = make(tmp_path, [ChatResult("", [ToolCall("1", "media_send", {"kind": "me"})], "x:y"),
                              ChatResult("ok fine. one", [], "x:y")], extra=OPEN)
    f = tmp_path / "p.jpg"
    f.write_bytes(b"x")
    eng.db.set("gallery", {"items": [{"id": "p", "kind": "me", "file": str(f), "ext": ".jpg", "description": "я с котом"}]})
    await eng.reply([msg(OWNER, "send me a selfie")])
    outs = [r["text"] for r in eng.db.recent_messages(OWNER) if r["direction"] == "out"]
    assert outs == ["ok fine. one", "[фото: я с котом]"]


async def test_flirt_photo_only_when_flirting(tmp_path, monkeypatch):
    """flirt: true — только владельцу, только во флирте и со стадии 2."""
    eng, ch = make(tmp_path, extra=OPEN)
    from core.chat import gallery
    from core.life import state as S_state
    f = tmp_path / "p.jpg"
    f.write_bytes(b"x")
    eng.db.set("gallery", {"items": [{"id": "p", "kind": "me", "file": str(f), "ext": ".jpg", "description": "я в кровати", "private": True, "flirt": True}]})
    monkeypatch.setattr(S_state, "stage", lambda ctx: 2)
    plain = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "как прошёл день")])
    assert "Sent" not in await gallery.media_send(plain, kind="me")
    eng.db.add_message(OWNER, "in", "miss you babe")
    flirt = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "you're so pretty")])
    assert "Sent" in await gallery.media_send(flirt, kind="me")
    monkeypatch.setattr(S_state, "stage", lambda ctx: 1)
    assert "Sent" not in await gallery.media_send(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "cutie, kiss")]), id="p")


async def test_flirt_photos_anytime_only_in_his_dm(tmp_path, monkeypatch):
    """behavior.flirtPhotosAnytime — «флирт» открыт в личке владельца и вне флирта (когда — решает персонаж); группа — нет."""
    eng, ch = make(tmp_path, extra=OPEN)
    from core.chat import gallery
    from core.life import state as S_state
    f = tmp_path / "p.jpg"
    f.write_bytes(b"x")
    eng.db.set("gallery", {"items": [{"id": "p", "kind": "me", "file": str(f), "ext": ".jpg", "description": "я в кровати", "private": True, "flirt": True}]})
    monkeypatch.setattr(S_state, "stage", lambda ctx: 2)
    plain = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "как прошёл день")])
    assert not gallery.flirt_open(plain)
    eng.cfg.data.setdefault("behavior", {})["flirtPhotosAnytime"] = True
    assert gallery.flirt_open(plain) and not gallery.flirting(plain)
    assert "Sent" in await gallery.media_send(plain, kind="me")
    assert not gallery.flirt_open(Ctx(eng, GROUP, "group", OWNER, []))
    assert not gallery.flirt_open(Ctx(eng, GUEST, "guest", GUEST, []))


async def test_gallery_folders_are_the_gallery(tmp_path):
    """Папки «галерея/всем|только мне|флирт» и есть галерея: новый файл → описан и доступен по папке;
    перенос в другую папку → новый доступ без нового описания; удаление → пропал; .txt рядом — своё описание."""
    import os
    eng, ch = make(tmp_path, [ChatResult("me with my cat on the bed / я с котом на кровати", [], "x:y")], extra=OPEN)
    from core.chat import gallery_inbox as gi
    c = octx(eng)
    r = gi.ensure(c)
    assert (r / "README.md").exists() and all((r / f).is_dir() for f in gi.FOLDERS)
    old = time.time() - 60
    (r / "всем" / "кот.jpg").write_bytes(b"\xff\xd8x")
    (r / "флирт" / "IMG_1234.jpg").write_bytes(b"\xff\xd8yy")
    (r / "флирт" / "IMG_1234.txt").write_text("ночное селфи только для него")
    (r / "всем" / "заметка.pdf").write_bytes(b"x")
    for p in (r / "всем" / "кот.jpg", r / "флирт" / "IMG_1234.jpg"):
        os.utime(p, (old, old))
    await gi.gallery_sync(c)
    items = {i["description"]: i for i in eng.db.get("gallery")["items"]}
    assert set(items) == {"me with my cat on the bed / я с котом на кровати", "ночное селфи только для него"}
    assert not items["me with my cat on the bed / я с котом на кровати"].get("private")
    assert items["ночное селфи только для него"]["flirt"] and "кот" in str(eng.llm.reqs[-1].messages)
    n = len(eng.llm.reqs)
    os.rename(r / "всем" / "кот.jpg", r / "только мне" / "кот.jpg")
    (r / "флирт" / "IMG_1234.jpg").unlink()
    await gi.gallery_sync(c)
    items = eng.db.get("gallery")["items"]
    assert len(items) == 1 and items[0]["private"] and not items[0]["flirt"] and items[0]["file"].endswith("только мне/кот.jpg")
    assert len(eng.llm.reqs) == n                                         # перенос — без повторного описания
    note = r / "только мне" / "кот.md"
    assert note.exists() and "![[кот.jpg]]" in note.read_text() and "я с котом" in note.read_text()
    assert not (r / "всем" / "кот.md").exists() and not (r / "флирт" / "IMG_1234.md").exists()   # сироты убраны
    note.write_text("![[кот.jpg]]\n\nme and my cat at night / я с котом ночью\n")
    await gi.gallery_sync(c)
    assert eng.db.get("gallery")["items"][0]["description"] == "me and my cat at night / я с котом ночью"


async def test_gallery_migrate_into_folders(tmp_path):
    eng, ch = make(tmp_path, extra=OPEN)
    from core.chat import gallery_inbox as gi
    f = tmp_path / "g1.jpg"
    f.write_bytes(b"x")
    eng.db.set("gallery", {"items": [{"id": "g1", "kind": "me", "file": str(f), "ext": ".jpg", "description": "night selfie / ночное селфи",
                                      "private": True, "flirt": True}]})
    assert gi.migrate(octx(eng)) == 1
    it = eng.db.get("gallery")["items"][0]
    assert it["file"].endswith("флирт/ночное селфи.jpg") and not f.exists()


async def test_turn_facts_sent_promises_anchors_refusals(tmp_path):
    """Факты хода: что персона реально отправила, кто что обещал, темы-якоря 3+ раза, отказ по кругу."""
    eng, ch = make(tmp_path, extra={"style": {"anchors": ["кот", "гремлин"]}})
    from core.chat import facts
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "ну скинь фотку")])
    n = facts.turn_facts(c, "")
    assert "NOTHING" in n and "already showed" in n and "promised" not in n
    eng.db.add_message(OWNER, "out", "[фото: я на кровати]")
    eng.db.add_message(OWNER, "in", "а завтра скинешь ещё?")
    for t in ("кот спит", "мой кот опять", "кота покормила", "который час", "нет", "хватит", "завтра гремлин"):
        eng.db.add_message(OWNER, "out", t)
    n = facts.turn_facts(c, "")
    assert "я на кровати" in n and "NOTHING" not in n
    assert "«а завтра скинешь ещё?»" in n
    assert "кот (3×)" in n and "гремлин" not in n.split("talked a lot about")[1].split("]")[0].replace("кот (3×)", "")
    assert "said no 3 times" in n


async def test_style_for_chat_language(tmp_path):
    """STYLE.<язык>.md подмешивается только для языка чата."""
    eng, ch = make(tmp_path, extra={"persona": {"language": "en"}})
    from core.chat import lang
    (tmp_path / "persona" / "STYLE.ru.md").write_text("по-русски пиши так")
    (tmp_path / "persona" / "STYLE.en.md").write_text("in english text like this")
    c = octx(eng)
    assert lang.style_for_lang(c) == "in english text like this"
    eng.db.set(f"lang:{OWNER}", "ru")
    assert lang.style_for_lang(c) == "по-русски пиши так"
    (tmp_path / "persona" / "STYLE.ru.md").unlink()
    assert lang.style_for_lang(c) is None


LEARN = {"plugins": {"enabled": ["learning"]}}


def _feedback_chat(eng, pairs, age=3600):
    """Её реплика → его ответ (None — молчал), по порядку; всё старше окна ответа."""
    t = time.time() - age
    for k, (her, his) in enumerate(pairs):
        eng.db.add_message(OWNER, "out", her, tg_id=100 + k, ts=t)
        if his is not None:
            eng.db.add_message(OWNER, "in", his, tg_id=200 + k, ts=t + 30, sender_id=OWNER)
        t += 120


async def test_reply_rates_her_line(tmp_path):
    """Он засмеялся — реплика в «## зашло», отписался «ок» — в «## не так»; молчание и обычный ответ — не оценка;
    пометка к ходу на языке чата; второй разбор ничего не дублирует."""
    eng, ch = make(tmp_path, extra=LEARN)
    from core.chat import feedback
    c = octx(eng)
    await feedback.feedback_sync(c)                       # первый запуск: старое не трогаем
    _feedback_chat(eng, [("ну ок\n\nа ты чё делаешь", "ахахах ну ты даёшь"), ("goddess is a heavy contract", "ок."),
                         ("[стикер: кот]", "хахаха"), ("пойду спать", None), ("купила хлеб", "а какой")])
    await feedback.feedback_sync(c)
    body = (tmp_path / "persona" / "примеры.md").read_text()
    assert "## зашло\n- ну ок / а ты чё делаешь\n" in body and body.count("ну ок") == 1
    assert "## не так\n- goddess is a heavy contract" in body
    assert "стикер" not in body and "спать" not in body and "хлеб" not in body
    eng.db.set(f"lang:{OWNER}", "ru")
    n = feedback.liked(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "привет")]), "")
    assert "ну ок / а ты чё делаешь" in n and "goddess" not in n
    await feedback.feedback_sync(c)
    assert (tmp_path / "persona" / "примеры.md").read_text() == body


async def test_reply_rating_waits_for_window_and_counts_reaction(tmp_path):
    """Окно ответа ещё открыто — не оцениваем; его смеющаяся реакция на её сообщение — смех; 👎 больше ничего не значит."""
    eng, ch = make(tmp_path, extra=LEARN)
    from core.chat import feedback
    c = octx(eng)
    await feedback.feedback_sync(c)
    _feedback_chat(eng, [("и чё смотри", None)], age=60)
    eng.status("his_reaction", OWNER, msg=100, emoji="😂")
    await feedback.feedback_sync(c)
    assert not (tmp_path / "persona" / "примеры.md").exists()
    eng.db.conn.execute("UPDATE messages SET ts=ts-7200")
    await feedback.feedback_sync(c)
    body = (tmp_path / "persona" / "примеры.md").read_text()
    assert "## зашло\n- и чё смотри" in body
    eng.db.add_message(OWNER, "in", "м", tg_id=301, ts=time.time() - 7000, sender_id=OWNER)
    eng.db.add_message(OWNER, "out", "а вот и нет", tg_id=302, ts=time.time() - 6900)
    eng.status("his_reaction", OWNER, msg=302, emoji="👎")
    await feedback.feedback_sync(c)
    assert "а вот и нет" not in (tmp_path / "persona" / "примеры.md").read_text()


async def test_same_photo_not_twice_in_one_turn(tmp_path):
    """Два media_send за один ход — второе то же фото не уходит."""
    eng, ch = make(tmp_path, extra=OPEN)
    from core.chat import gallery
    f = tmp_path / "p.jpg"
    f.write_bytes(b"x")
    eng.db.set("gallery", {"items": [{"id": "p", "kind": "me", "file": str(f), "ext": ".jpg", "description": "я на барабанах"}]})
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "покажись")])
    c.report["t0"] = time.time()
    assert "goes out right after" in await gallery.media_send(c, kind="me")
    assert "NOT sent a second time" in await gallery.media_send(c, kind="me")
    assert len(c.report["after_text"]) == 1


async def test_flip_note_on_dirty_joke(tmp_path):
    """Собеседник пошлит в личке → пометка с манерой персоны (реакции.md) и образцами из «## переворот»; не для гостей, не для младше 18, без раздела — нет."""
    eng, ch = make(tmp_path, extra={"persona": {"age": 20}})
    from core.chat import flirt
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "я о другом молочке")])
    assert flirt.flip(c, "") is None                       # нет раздела — нет пометки
    (tmp_path / "persona" / "примеры.md").write_text("## переворот\n- давай распиши подробнее я жду\n- скажи это голосовым\n")
    eng.db.set(f"lang:{OWNER}", "ru")
    n = flirt.flip(c, "")
    assert "dirty joke" in n and "распиши подробнее" in n and "Переверни" not in n    # манера — персоны, не движка
    (tmp_path / "persona" / "реакции.md").write_text("## пошлит / двусмысленность\nне смущаюсь — смущаю его\n")
    assert "не смущаюсь — смущаю его" in flirt.flip(c, "")
    assert flirt.flip(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "как дела")]), "") is None
    assert flirt.flip(Ctx(eng, GUEST, "guest", None, [msg(GUEST, "я о другом молочке")]), "") is None
    kid, _ = make(tmp_path / "k", extra={"persona": {"age": 16}})
    (tmp_path / "k" / "persona" / "примеры.md").write_text("## переворот\n- давай распиши\n")
    assert flirt.flip(Ctx(kid, OWNER, "owner", OWNER, [msg(OWNER, "я о другом молочке")]), "") is None


async def test_reach_out_not_to_herself_and_in_their_language(tmp_path):
    """Себе не пишет (старые сообщения персоны в группе записаны как входящие); новому человеку — на языке собеседника из группы."""
    from types import SimpleNamespace
    eng, ch = make(tmp_path, extra={"persona": {"language": "en"}})
    from core.life import reach_out
    ch.me = SimpleNamespace(id=777)
    for i in range(6):
        eng.db.add_message(GROUP, "in", f"я тут пишу по-русски сообщение номер {i}", sender_id=777)
        eng.db.add_message(GROUP, "in", f"всем привет как вы там сегодня живёте {i}", sender_id=300)
    people = reach_out.from_groups(octx(eng))
    assert 777 not in people and 300 in people
    reach_out._their_lang(octx(eng), 300)
    assert eng.db.get("lang:300") == "ru"


async def test_initiative_and_jealousy_by_stage(tmp_path, monkeypatch):
    """Стадия ≥ 2: иногда персона начинает флирт; кто-то из style.jealousOf — ревность по стадии; стадия 1 и младше 18 — нет."""
    import random as _r
    eng, ch = make(tmp_path, extra={"persona": {"age": 20}, "style": {"jealousOf": ["одногруппниц"]}})
    from core.chat import flirt
    from core.life import state as S_state
    monkeypatch.setattr(S_state, "stage", lambda ctx: 2)
    monkeypatch.setattr(_r, "random", lambda: 0.01)
    plain = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "чиню сервер весь день")])
    note = flirt.initiative(plain, "")
    assert note and any(x in note for x in ("сама", "скучала", "первой", "дразн", "missed", "tease")) and "If it fits" in note
    eng.db.set("flirt:open", {})
    j = flirt.initiative(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "с одногруппницей кофе пил")]), "")
    assert "jealous" in j and "relationship stage — 2" in j.lower() and "😒" not in j   # манеры из кода нет
    (tmp_path / "persona" / "реакции.md").write_text("## упомянул другую девушку\nревную по стадии, с точками\n")
    monkeypatch.setattr(S_state, "stage", lambda ctx: 3)
    assert "ревную по стадии, с точками" in flirt.initiative(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "с одногруппницей кофе пил")]), "")
    monkeypatch.setattr(S_state, "stage", lambda ctx: 1)
    assert flirt.initiative(plain, "") is None
    assert flirt.initiative(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "с одногруппницей кофе пил")]), "") is None
    kid, _ = make(tmp_path / "k", extra={"persona": {"age": 16}, "style": {"jealousOf": ["одногруппниц"]}})
    monkeypatch.setattr(S_state, "stage", lambda ctx: 3)
    assert flirt.initiative(Ctx(kid, OWNER, "owner", OWNER, [msg(OWNER, "с одногруппницей кофе пил")]), "") is None


async def test_brain_saved_to_db_without_bot(tmp_path, monkeypatch):
    """«Мозг» пишется в базу (события brain) и без токена бота; мысли — целиком, не обрезанные под Telegram."""
    from core.debug import thoughts
    pytest.importorskip("tools.brain", reason="owner's tool, not in the public tree")
    from tools import brain
    monkeypatch.delenv("THOUGHTS_BOT_TOKEN", raising=False)
    long = "думаю " * 400
    eng, ch = make(tmp_path, [ChatResult("ага", [], "x:y", reasoning=long)])
    await eng.reply([msg(OWNER, "привет")])
    cards = [json.loads(e["data"]) for e in eng.db.events("brain", limit=10)]
    assert cards and cards[0]["chat"] == OWNER and long.strip() in cards[0]["text"]
    eng.db.conn.commit()
    got = brain.rows(str(eng.db.path), 5, OWNER, "думаю", 1)
    assert len(got) == 1
    eng.cfg.data.setdefault("debug", {})["thoughtsDb"] = False
    n = len(eng.db.events("brain", limit=100))
    thoughts.post(octx(eng), "x")
    assert len(eng.db.events("brain", limit=100)) == n


async def test_initiative_is_offer_and_waits_for_moment(tmp_path, monkeypatch):
    """Флирт первой — разрешение «если ложится», висит ещё пару ходов; «скучала» — только после паузы."""
    import random as _r
    import time as _t
    eng, ch = make(tmp_path, extra={"persona": {"age": 20}})
    from core.chat import flirt
    from core.life import state as S_state
    monkeypatch.setattr(S_state, "stage", lambda ctx: 3)
    eng.db.add_message(OWNER, "out", "пунцовый значит покраснел", tg_id=1)        # живая переписка — минуту назад
    m = msg(OWNER, "первый раз такое слышу", mid=2)
    eng.db.add_message(OWNER, "in", m.text, tg_id=2, sender_id=OWNER)
    c = Ctx(eng, OWNER, "owner", OWNER, [m])
    assert not flirt.paused(c)
    seen = set()
    monkeypatch.setattr(_r, "random", lambda: 0.01)
    for _ in range(30):
        eng.db.set("flirt:open", {})
        seen.add(flirt.initiative(c, ""))
    assert not any("скучала" in n for n in seen)                                  # посреди разговора — не «скучала»
    monkeypatch.setattr(_r, "random", lambda: 0.99)                               # кубик больше не выпадает…
    eng.db.set("flirt:open", {"text": "можешь подразнить", "turns": 2})
    assert "подразнить" in flirt.initiative(c, "") and "подразнить" in flirt.initiative(c, "")
    assert flirt.initiative(c, "") is None                                         # …разрешение висело 2 хода
    old = msg(OWNER, "привет", mid=3)
    old.ts = _t.time() + 3 * 3600                                                 # после паузы 3 ч — можно «скучала»
    assert flirt.paused(Ctx(eng, OWNER, "owner", OWNER, [old]))


async def test_grudge_waits_he_answers_dm_too(tmp_path, monkeypatch):
    """После сна собеседник пишет сразу в группу и персоне: пока идёт «сборка» упрёка — пришло и в личку, упрёка нет."""
    eng, ch = make(tmp_path, [ChatResult("по теме", [], "x:y")], extra=OPEN)
    from core.life import grudge
    now = time.time()
    eng.db.add_message(OWNER, "out", "живой вообще?", ts=now - 2 * 3600)
    monkeypatch.setattr("random.random", lambda: 0.0)

    async def he_writes_dm(sec):
        eng.db.add_message(OWNER, "in", "доброе утро", ts=time.time())
    monkeypatch.setattr(grudge.asyncio, "sleep", he_writes_dm)
    m = msg(GROUP, "да", sender=OWNER, mid=60)
    eng.db.add_message(GROUP, "in", m.text, tg_id=60, sender_id=OWNER)
    c = Ctx(eng, GROUP, "trusted", OWNER, [m])
    await grudge.grudge_in_group(c, [m])
    assert not c.report.get("grudge") and not c.report.get("group_direct")


async def test_snitch_waits_if_her_last_is_unanswered(tmp_path):
    eng, ch = make(tmp_path, extra=OPEN)
    from core.people import guests
    said = []

    async def st(chat_id, prompt, role="chat", label=""):
        said.append(prompt)
        return ["ок"]
    eng.service_turn = st
    eng.db.add_message(GUEST, "in", "смотри мем", sender_id=GUEST)
    eng.db.add_message(OWNER, "out", "живой вообще?")                      # владельцу ещё без ответа
    eng.db.set("snitch:due", {str(GUEST): 0})
    await guests.snitch(octx(eng))
    assert said == []                                                         # второе подряд без ответа не шлёт


def test_she_remembers_what_she_asked(tmp_path):
    """Свой вопрос и ответ на него помнит часами — не переспрашивает «друзья ещё у тебя?» каждые пять минут."""
    from core.chat import notes
    eng, ch = make(tmp_path)
    db = eng.db
    db.add_message(OWNER, "in", "ко мне друзья пришли")
    db.add_message(OWNER, "out", "они долго у тебя ещё?")
    db.add_message(OWNER, "in", "ну пока сидим")
    for i in range(10):
        db.add_message(OWNER, "out", f"болтаю о другом {i}")
    db.add_message(OWNER, "out", "как кот")
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "а ты чем занята")])
    out = notes.asked_before(c, "") or ""
    assert "«они долго у тебя ещё?» → they: «ну пока сидим»" in out and "Do not ask again" in out
    assert "болтаю о другом" not in out.split("You already asked")[1].split("]")[0]
    c.service = True                                                 # и когда подхватывает тишину
    assert "Do not ask again" in (notes.asked_before(c, "") or "")


def test_meme_talk_not_flirt_words():
    """«Какая ты картинка без футболки» — не разговор про мем; «скину ржачную картинку», «видела мем» — да."""
    from core.chat.memes import MEME_TALK
    for t in ("Я пока посмотрю какая ты картинка без футболки", "скину фотку вечером", "кину тебя в чс",
              "картинка маслом"):
        assert not MEME_TALK.search(t), t
    for t in ("видела сегодня ржачный мем про кота", "скину тебе ржачную картинку", "в канале такое было", "мемас"):
        assert MEME_TALK.search(t), t


def test_scene_keeps_flirt_on(tmp_path, monkeypatch):
    """Ролевая без «флиртовых» слов («я без футболки, жду команды») — всё ещё флирт: фото можно, кубика нет."""
    from core.chat import flirt, gallery
    eng, ch = make(tmp_path)
    monkeypatch.setattr("core.life.state.stage", lambda ctx: 3)
    calm = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "как дела на работе")])
    assert not gallery.hot(calm) and flirt.his_flirt(calm) is None
    eng.db.add_message(OWNER, "out", "ладно первое сними футболку")
    eng.db.add_message(OWNER, "out", "пока я не разрешу")
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "Я без футболки, ничего трогать не буду только если скомандуешь")])
    assert gallery.flirting(c) and flirt.his_flirt(c) == "scene"
    assert flirt.initiative(c, "") is None                         # кубик «флирт первой» не нужен — уже флирт


def test_mood_can_rise_after_daily_limit(tmp_path):
    """Испортилось с утра дважды (лимит сдвигов) — помириться вечером всё равно можно; ещё хуже — нельзя."""
    from core.life import mood as M
    from core.life import state as S
    eng, ch = make(tmp_path)
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    old = time.time() - 2 * 3600
    eng.db.set("proactive", {"mood": "так себе", "angry": True, "why": "игнор", "day": S.day(S.his_tz(c)),
                             "shifts": [old - 3600, old]})
    assert not M.shift(c, "тихий день", "ещё хуже")
    assert M.shift(c, "обычный", "помирились, растаяла")
    st = M.current(c)
    assert st["mood"] == "обычный" and not st["angry"]


def test_scene_detail_only_owner_stage3(tmp_path, monkeypatch):
    """Подробная сцена — только с владельцем в личке, со стадии 3 и когда сцена уже идёт; ниже стадии — намёками."""
    from core.chat import flirt
    eng, ch = make(tmp_path)
    eng.db.add_message(OWNER, "out", "ладно первое сними футболку")
    eng.db.add_message(OWNER, "out", "пока я не разрешу")
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "Я без футболки, жду команды")])
    monkeypatch.setattr("core.life.state.stage", lambda ctx: 3)
    monkeypatch.setattr("app.plugins.plugin_cfg", lambda ctx, n: {"sceneDetailFromStage": 3})
    assert flirt.detail_ok(c) and "detailed and explicit" in flirt.scene_note(c, "")
    assert "without euphemisms" in flirt.scene_note(c, "") and "no empty promises" in flirt.scene_note(c, "")   # прямо и двигает сцену
    monkeypatch.setattr("core.life.state.stage", lambda ctx: 2)
    assert not flirt.detail_ok(c) and "no explicit descriptions" in flirt.scene_note(c, "")
    monkeypatch.setattr("core.life.state.stage", lambda ctx: 3)
    monkeypatch.setattr("app.plugins.plugin_cfg", lambda ctx, n: {"sceneDetailFromStage": 0})
    assert not flirt.detail_ok(c)                                   # выключено
    monkeypatch.setattr("app.plugins.plugin_cfg", lambda ctx, n: {"sceneDetailFromStage": 3})
    g = Ctx(eng, GROUP, "owner", OWNER, [msg(GROUP, "Я без футболки", sender=OWNER)])
    assert not flirt.detail_ok(g)                                   # в группе — никогда


def test_scene_tease_pic_and_rp_lines(tmp_path, monkeypatch):
    """В сцене иногда дразнит фото первой (не чаще раза в 12 мин); реплики «ролевая» — только в сцене."""
    from core.chat import flirt, replicas
    eng, ch = make(tmp_path)
    (tmp_path / "persona" / "реплики.md").write_text(
        "## ролевая\n- он: целую в шею → она: ммм ниже\n## день\n- он: как дела → она: норм\n")
    (tmp_path / "persona" / "scenarios.md").write_text("## ролевая\n! tags: scene, private\nсцена\n## день\nдень\n")
    monkeypatch.setattr("core.life.state.stage", lambda ctx: 3)
    monkeypatch.setattr("app.plugins.plugin_cfg", lambda ctx, n: {"sceneDetailFromStage": 3})
    calm = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "как дела")])
    assert all(i["topic"] != "ролевая" for i in replicas.pick(calm, "как дела"))
    eng.db.add_message(OWNER, "out", "ладно первое сними футболку")
    eng.db.add_message(OWNER, "out", "пока я не разрешу")
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "Я без футболки, жду команды")])
    assert replicas.pick(c, "без футболки")[0]["topic"] == "ролевая"
    pic = tmp_path / "p.jpg"
    pic.write_bytes(b"x")
    monkeypatch.setattr("core.chat.gallery.gal", lambda ctx: {"items": [
        {"id": "7", "kind": "me", "flirt": True, "private": True, "file": str(pic), "description": "en / в зеркале спиной"}]})
    monkeypatch.setattr("random.random", lambda: 0.0)
    out = flirt.scene_note(c, "")
    assert "warm them up yourself" in out and "id 7: в зеркале спиной" in out
    assert "подогрей" not in flirt.scene_note(c, "")                     # только что кидалось — не подряд


def test_scene_not_from_making_a_video_and_ends_when_talk_moves_on(tmp_path, monkeypatch):
    """«снять видео для проекта» — не раздеться; карточка сцены «нет» (разговор ушёл в дела) гасит сцену, пока не будет
    нового горячего; «связать руки» и прочие желания персоны — только в настоящей сцене, не в лёгком флирте."""
    from core.chat import gallery, scene
    eng, ch = make(tmp_path)
    rx = eng.persona.words("scene")                        # шаблон плагина «Отношения»
    assert not rx.search("У меня же в планах снять видео типо") and not rx.search("сняла квартиру")
    assert not rx.search("будешь ими командовать, всеми") and not rx.search("скомандуй агентам")   # дела — не сцена
    assert rx.search("сними футболку") and rx.search("можешь снять свитер")
    monkeypatch.setattr("core.life.state.stage", lambda ctx: 3)
    eng.db.add_message(OWNER, "out", "ты пошляк", ts=time.time() - 300)
    eng.db.add_message(OWNER, "in", "прижму тебя к стене", ts=time.time() - 240)
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "кстати про проект")])
    assert gallery.hot(c)
    eng.db.set("scene:card", {"mode": "нет", "ts": time.time() - 60})
    assert not gallery.hot(c)
    c2 = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "иди сюда, сними футболку")])
    assert gallery.hot(c2)                                                            # снова о теме — снова сцена
    (tmp_path / "persona" / "memory").mkdir(parents=True, exist_ok=True)
    (tmp_path / "persona" / "memory" / "близость.md").write_text("## хочу попробовать\n- связать ему руки\n", encoding="utf-8")
    assert scene.wants(c, {"mode": "флирт"}) == "" and "связать" in scene.wants(c, {"mode": "ролевая"})


def test_scene_not_from_cat_and_missing(tmp_path, monkeypatch):
    """«Скучаешь?» и «кот на коленях» — не сцена; сцена — действия/тело, и собеседник в ней участвует."""
    from core.chat import gallery
    eng, ch = make(tmp_path)
    monkeypatch.setattr("core.life.state.stage", lambda ctx: 3)
    eng.db.add_message(OWNER, "out", "кот дрыхнет на коленях я теперь пленница")
    eng.db.add_message(OWNER, "out", "а ты скучаешь или так просто")
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "Значит ты занята сейчас?")])
    assert not gallery.hot(c)
    c2 = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "Можешь снять свитер для меня?")])
    eng.db.add_message(OWNER, "in", "скучаю очень")
    assert gallery.hot(c2)


def test_webp_becomes_jpg(tmp_path, monkeypatch):
    """.webp в папке галереи → .jpg (Telegram шлёт webp стикером); заметка переезжает на новое имя."""
    from core.chat import gallery_inbox as gi
    src = tmp_path / "тсс.webp"
    src.write_bytes(b"w")
    (tmp_path / "тсс.md").write_text("![[тсс.webp]]\n\nописание\n")

    def fake_run(cmd, **k):
        __import__("pathlib").Path(cmd[-1]).write_bytes(b"j")
        return type("R", (), {"returncode": 0})()
    monkeypatch.setattr(gi.subprocess, "run", fake_run)
    out = gi.to_jpg(src)
    assert out.name == "тсс.jpg" and not src.exists() and "![[тсс.jpg]]" in (tmp_path / "тсс.md").read_text()


def test_reply_written_as_words_becomes_reply():
    """«в ответ на 20799» отдельной строкой — не уходит текстом, а становится ответом-цитатой на следующую."""
    from app.text import split_bubbles
    b = split_bubbles("в ответ на 20799\nни капли\nворовать приятнее")
    assert [x.text for x in b] == ["ни капли", "воровать приятнее"] and b[0].reply_to == 20799
    assert split_bubbles("в ответ на твоё сообщение скажу")[0].text == "в ответ на твоё сообщение скажу"


async def test_left_mid_scene_calls_once_then_hurt(tmp_path, monkeypatch):
    """Пропал посреди горячей сцены: через 4 мин — один зов (без NO_REPLY-выхода); молчит 40 мин — обида."""
    from core.life import nudge
    eng, ch = make(tmp_path)
    monkeypatch.setattr("core.life.state.stage", lambda ctx: 3)
    monkeypatch.setattr("core.life.state.quiet_now", lambda ctx: False)
    t = time.time()
    eng.db.add_message(OWNER, "in", "я без футболки, жду команды", ts=t - 600)
    eng.db.add_message(OWNER, "out", "сними футболку", ts=t - 590)
    eng.db.add_message(OWNER, "out", "руки за голову", ts=t - 300)
    said, shifts = [], []
    async def say(chat_id, prompt, role="chat", label=""):
        said.append(prompt)
        return ["эй"]
    eng.service_turn = say
    monkeypatch.setattr("core.life.mood.shift", lambda ctx, m, why, angry=False: shifts.append(why) or True)
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    rows = __import__("core.life.state", fromlist=["x"]).owner_view(c, 12)
    last, his = rows[-1], [r for r in rows if r["direction"] == "in"][-1]
    assert await nudge.left_mid_scene(c, last, his) and "vanished halfway" in said[0]
    assert await nudge.left_mid_scene(c, last, his) and len(said) == 1          # зовёт один раз
    L = eng.db.get("scene:left")
    L["called"] = t - 41 * 60
    eng.db.set("scene:left", L)
    assert not await nudge.left_mid_scene(c, last, his) and shifts             # обида


def test_back_later_reads_his_promise():
    from core.life.back_later import minutes
    assert minutes("Я работаю еще 30 мин") == 30 and minutes("давай через 30\nМин") == 30
    assert minutes("Ну и трогай еще мин 30") == 30 and minutes("через полчаса") == 30 and minutes("через час") == 60
    assert minutes("Скоро напишу пошлячка") == 20 and minutes("напишу позже") == 30 and minutes("brb") == 10
    assert minutes("Но может позже если ты хочешь") is None and minutes("ты где") is None


async def test_back_later_waits_then_reminds_once(tmp_path, monkeypatch):
    """«Напишу через 30 мин»: до срока — никаких пинков и «бросил»; срок + 10 мин — одно напоминание; снова пишет — всё."""
    from core.life import back_later, nudge
    eng, ch = make(tmp_path)
    monkeypatch.setattr("core.life.state.quiet_now", lambda ctx: False)
    monkeypatch.setattr("core.life.state.asleep", lambda db: False)
    t = time.time()
    eng.db.add_message(OWNER, "in", "Я работаю еще 30 мин", ts=t - 20 * 60)
    eng.db.add_message(OWNER, "out", "ладно работай", ts=t - 19 * 60)
    eng.db.add_message(OWNER, "in", "Еще занят", ts=t - 15 * 60)
    said = []
    async def say(chat_id, prompt, role="chat", label=""):
        said.append(prompt)
        return ["эй"]
    eng.service_turn = say
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    assert await back_later.check(c) and not said                              # «ещё занят» — то же ожидание
    eng.db.conn.execute("UPDATE messages SET ts=ts-30*60")
    assert await back_later.check(c) and len(said) == 1 and "promised to be back" in said[0]
    assert await back_later.check(c) and len(said) == 1                       # один раз, обиды «бросил» пока нет
    eng.db.add_message(OWNER, "in", "всё я тут")
    assert not await back_later.check(c)                                      # снова пишет
    eng.cfg.set("behavior.backLater", False)
    assert not await back_later.check(c)
    assert nudge                                                               # пинки зовут проверку первой


def test_flood_skips_her_reply_batch(tmp_path):
    """Длинный ответ персоны на сообщение — не «без ответа»: после него ещё можно позвать; лимит — для дописок."""
    from core.chat import flood
    eng, ch = make(tmp_path)
    t = time.time() - 600
    eng.db.add_message(OWNER, "in", "сука снова за своё", ts=t)
    for k in range(7):
        eng.db.add_message(OWNER, "out", f"ответ {k}", ts=t + 5 + k * 5)
    c = Ctx(eng, OWNER, "owner", OWNER, [], service="позови его")
    assert flood.unanswered(c) == 0 and flood.cap_unanswered(c, "эй / ты куда") == "эй / ты куда"
    for k in range(4):
        eng.db.add_message(OWNER, "out", f"дописка {k}", ts=t + 400 + k * 300)
    assert flood.unanswered(c) == 4 and flood.cap_unanswered(c, "эй") is None


def test_relationship_scoring_is_strict():
    """Ночной подсчёт: только триггеры; проект/фото — настройка; флирт и ролевая — не признание."""
    from pathlib import Path
    from core.life import nightly
    tpl = Path("plugins/relationship/persona/memory/relationship.md").read_text()
    assert "Своих поводов не придумывай" in tpl and "не признание" in tpl and "это настройка" in tpl
    assert "do not invent your own" in nightly.REL and "not a confession" in nightly.REL


async def test_random_photo_skips_avatars_and_promise_opens_flirt(tmp_path, monkeypatch):
    """Наугад (без query) — не аватарка; срок обещанного фото открывает «флирт» на время."""
    from core.chat import gallery
    eng, ch = make(tmp_path)
    monkeypatch.setattr("core.life.state.stage", lambda ctx: 3)
    a, b = tmp_path / "a.jpg", tmp_path / "b.jpg"
    a.write_bytes(b"x")
    b.write_bytes(b"x")
    eng.db.set("gallery", {"items": [
        {"id": "1", "kind": "me", "file": str(a), "description": "my Mii avatar, cartoon me", "lastSent": None},
        {"id": "2", "kind": "me", "file": str(b), "description": "голая в зеркале", "flirt": True, "private": True,
         "lastSent": None}]})
    c = octx(eng)
    assert "Mii" not in await gallery.media_send(c, kind="me")                   # аватарку наугад не шлёт
    eng.db.set("flirt:allow", {"until": time.time() + 600})
    assert gallery.flirting(c)


async def test_scene_card_wants_and_manner_from_persona(tmp_path, monkeypatch):
    """Сцена: факты (режим, где вы, фаза) — от движка; желания и манера персоны — из её файлов, не из кода."""
    from core.chat import flirt, scene
    eng, ch = make(tmp_path)
    monkeypatch.setattr("core.life.state.stage", lambda ctx: 3)
    monkeypatch.setattr("app.plugins.plugin_cfg", lambda ctx, n: {"sceneDetailFromStage": 3})
    per = tmp_path / "persona"
    (per / "реакции.md").write_text("## сцена\nведу и дразню\n\n## пик\nКАПС и дааа\n")
    (per / "memory" / "близость.md").write_text("## нравится\n- кусать за шею\n\n## не люблю\n- грубо без игры\n")
    eng.db.add_message(OWNER, "out", "сними футболку")
    eng.db.add_message(OWNER, "out", "пока я не разрешу")
    eng.db.set("scene:card", {"mode": "ролевая", "where": "кровать", "pose": "она сверху", "lead": "она",
                              "happened": "сняла с него футболку", "phase": "пик", "ts": time.time()})
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "я без футболки, жду команды")])
    out = flirt.scene_note(c, "")
    assert "this is role-play" in out.lower() and "она сверху" in out and "кусать за шею" in out and "грубо без игры" in out
    assert "веду и дразню" in out and "КАПС и дааа" in out and "detailed and explicit" in out
    assert "командуй" not in out and "дерзость" not in out               # характер не из кода

    async def fake_ask(ctx, system, user, **k):
        return '{"mode": "секстинг", "where": "", "pose": "", "lead": "он", "happened": "фото", "phase": "разгон"}'
    monkeypatch.setattr("app.sdk.ask", fake_ask)
    await scene._update(c, {})
    assert scene.card(c)["mode"] == "секстинг" and eng.db.get("scene:log")[-1]["happened"] == "фото"
    eng.db.set("scene:log", [{"ts": time.time(), "mode": "ролевая", "happened": "она вела, потом сдалась", "phase": "после"}])

    async def liked(ctx, system, user, **k):
        return '{"liked": [{"text": "вести и в конце сдаться", "evidence": "said"}], "try": []}'
    monkeypatch.setattr("app.sdk.ask", liked)
    monkeypatch.setattr("core.chat.scene.persona_file", lambda ctx, rel: per / rel)
    await scene.closeness_nightly(c)
    assert "вести и в конце сдаться" in (per / "memory" / "близость.md").read_text()


async def test_scene_ends_on_goodbye_or_tired(tmp_path, monkeypatch):
    """«Не начинай, выдохся», «я спатки» после горячего — сцены больше нет (и «бросил посреди сцены» не зовёт)."""
    from core.chat import gallery
    eng, ch = make(tmp_path)
    monkeypatch.setattr("core.life.state.stage", lambda ctx: 3)
    eng.db.add_message(OWNER, "in", "сними футболку")
    eng.db.add_message(OWNER, "out", "целую в шею и держу твои запястья")
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "ммм а дальше")])
    assert gallery.hot(c)
    c2 = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "не начинай, я выдохся")])
    assert not gallery.hot(c2)
    eng.db.add_message(OWNER, "out", "всё я спатки. не пропадай")
    assert not gallery.hot(Ctx(eng, OWNER, "owner", OWNER, []))


def test_engine_prompts_have_no_built_in_character(tmp_path):
    """Код не знает характера: в текстах движка нет «Мей», «дерзкая», подколов и эмодзи-манеры конкретной персоны."""
    import pathlib
    import re as _re
    bad = _re.compile(r"Мей|ехидная, дерзкая|ей 20|девушка 20 лет|наглее, чем он ждёт|«это кто ещё такая 😒»|я плачу 😭|"
                      r"это пиздец смешно|«ну такое», «ахахах»|😭 / 🤣 / 🗿 / 💀")
    root = pathlib.Path(__file__).resolve().parent.parent
    hits = [f"{p.relative_to(root)}:{i}" for d in ("core", "app", "plugins") for p in (root / d).rglob("*.py")
            for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if bad.search(line)]
    assert hits == []


def test_one_word_goodbye_only_as_whole_message(tmp_path):
    """Прощание «ночи» — только целым сообщением: «нычка на такие ночи» не укладывает спать."""
    import re as _re
    from core.life.sleep import goodbye_rx
    eng, ch = make(tmp_path)
    (tmp_path / "persona" / "примеры.md").write_text("## прощание\n- ночи\n- всё я спать\n")
    c = octx(eng)
    rx = goodbye_rx(c)
    assert not _re.search(rx, "у меня там нычка на такие ночи", _re.I | _re.M)
    assert _re.search(rx, "ладно\nночи", _re.I | _re.M) and _re.search(rx, "ну всё я спать", _re.I | _re.M)


def test_jealousy_words_come_from_the_persona(tmp_path):
    """Ревность по словам — только из style.jealousOf персоны (части слов подходят); нет списка — нет ревности: код не
    знает, кто персоне соперник, и рода персоны не видит."""
    from core.chat import flirt
    eng, _ = make(tmp_path, extra={"style": {"jealousOf": ["одногруппни", "Петя"]}})
    assert flirt.jealous_of(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "кофе с одногруппницей пил")]))
    assert flirt.jealous_of(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "петя звал гулять")]))
    assert not flirt.jealous_of(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "кофе пил один")]))
    eng2, _ = make(tmp_path / "2")
    assert not flirt.jealous_of(Ctx(eng2, OWNER, "owner", OWNER, [msg(OWNER, "кофе с подругой пил")]))


def test_replicas_eval_picks_pairs_with_history_and_hides_them(tmp_path):
    """Прогон по репликам: пары по темам с историей той же темы; проверяемые пары вычеркнуты из копии папки персоны."""
    pytest.importorskip("tools.builder.replicas", reason="owner's tool, not in the public tree")
    from tools.builder import replicas as R
    txt = ("## утро\n- он: привет / как ты → она: ммм / сплю\n- он: вставай → она: не хочу\n"
           "## флирт\n- он: скучал → она: ага конечно\n- (первая) она: эй\n- он: правда → она: докажи\n")
    ps = R.pairs(txt)
    assert [p["topic"] for p in ps] == ["утро", "утро", "флирт", "флирт"] and ps[0]["his"] == ["привет", "как ты"]
    pick = R.choose(ps, 2, seed=3)
    assert len(pick) == 2 and {p["topic"] for p in pick} == {"утро", "флирт"}
    last = R.choose(ps, 4)[-1]
    assert [h["his"] for h in last["history"]] == [["скучал"]]               # история — только своей темы
    m = R._rows(last, 1000.0)
    assert [r["direction"] for r in m["before"]] == ["in", "out"] and m["his"][0]["text"] == "правда"
    src = tmp_path / "p"
    src.mkdir()
    (src / "реплики.md").write_text(txt)
    (src / "a.jpg").write_bytes(b"x")
    R._persona_copy(src, tmp_path / "copy", [last])
    left = (tmp_path / "copy" / "реплики.md").read_text()
    assert "докажи" not in left and "ага конечно" in left and not (tmp_path / "copy" / "a.jpg").exists()


async def test_reactions_not_on_every_message(tmp_path):
    """Реакция — не чаще раза в 10 мин, одна и та же — не подряд; иначе инструмент реакцию не ставит."""
    from core.core import react
    eng, ch = make(tmp_path)
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "ахах", mid=5)])
    assert "Reaction set" in await react.react_message(c, "🔥", 5)
    assert "NOT set" in await react.react_message(c, "😏", 5)          # только что поставлено
    log = eng.db.get(f"react:{OWNER}")
    log[-1][0] -= 15 * 60
    eng.db.set(f"react:{OWNER}", log)
    assert "used 🔥 recently" in await react.react_message(c, "🔥", 5)    # та же подряд
    assert "Reaction set" in await react.react_message(c, "😏", 5)


def test_replica_norms_and_question_habit(tmp_path):
    """Длина и «вопрос в конце» — по репликам персоны: заканчивает вопросом чаще своей нормы — вопрос срезается."""
    from core.chat import replicas
    eng, ch = make(tmp_path)
    lines = "\n".join(f"- он: привет {i} → она: ну / да" for i in range(9)) + "\n- он: как ты → она: норм / а ты?\n"
    (tmp_path / "persona" / "реплики.md").write_text("## день\n" + lines)
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "привет 3")])
    nm = replicas.norms(c)
    assert nm["med"] == 2 and round(nm["q"], 1) == 0.1
    assert "usually answer with 2 messages" in replicas.real_lines(c, "")
    c.report["v2"] = True                                      # ход v2: фразы длины нет, полная — в think_notes
    assert "usually answer with" not in replicas.real_lines(c, "")
    assert "usually answer with 2 messages" in c.report["think_notes"]["real_lines"]
    del c.report["v2"]
    eng.db.set(f"qhabit:{OWNER}", [1, 1, 1, 1, 1])
    assert replicas.question_habit(c, "ну да\n\nа ты что делаешь?") == "ну да"
    assert replicas.question_habit(c, "что делаешь?") == "что делаешь?"      # единственное — не трогаем


def test_trainer_prefers_thin_topics():
    """Тренажёр чаще даёт темы, где реплик мало."""
    import random as _r
    from plugins.learning.trainer import pick_seed
    pool = [("ролевая", f"r{i}") for i in range(20)] + [("ему плохо", "h1"), ("ему плохо", "h2")]
    rnd = _r.Random(1)
    got = [pick_seed(pool, {"ролевая": 42, "ему плохо": 7}, rnd)[0] for _ in range(400)]
    assert got.count("ему плохо") > 250


def test_trainer_topic_header_has_hint():
    """В начале темы — что играем и как: подсказка из «> …» scenarios.md; сама строка подсказки — не завязка."""
    from plugins.learning.trainer import header, scenarios
    h = header(None, "собеседнику плохо", "плохой день, всё бесит")
    assert h.startswith("🎬 Тема: собеседнику плохо — плохой день, всё бесит") and "Как играть: " in h and "сначала его" in h
    assert not any(x.startswith(">") for ss in scenarios().values() for x in ss)


def test_replicas_manner_numbers():
    """Цифры манеры: одинаковые ответы — 100%; разная длина и вопросы — меньше."""
    pytest.importorskip("tools.builder.replicas", reason="owner's tool, not in the public tree")
    from tools.builder import replicas as R
    real = [["ну да", "щас"], ["[стикер ☺️]"], ["ахах ну ты"]]
    same = R.manner_match(R.manner(real), R.manner(real))
    assert all(abs(v - 1) < 1e-9 for v in same.values())
    bot = [["Ну да.", "Что делаешь?"], ["Я тут.", "А ты?", "Как дела?"], ["Понятно."]]
    m = R.manner_match(R.manner(real), R.manner(bot))
    assert m["вопрос в конце ответа"] < 0.5 and m["стикер / гифка"] < 0.5 and m["с маленькой буквы"] < 0.5
    mine, share = R.words_used(["пупс ахах щас", "пупс щас"], [["пупс"]], top=3)
    assert "пупс" in mine and 0 < share < 1


def test_persona_export_drops_memory_and_names(tmp_path):
    """Выгрузка персоны: память, галерея и файлы про владельца не уходят; имена из scrub — убраны."""
    pytest.importorskip("tools.builder.export", reason="owner's tool, not in the public tree")
    from tools.builder.export import export
    src, out = tmp_path / "live", tmp_path / "repo"
    for rel, t in {"SOUL.md": "Ты Мей. Иногда «Позор Петя», Петю зовёшь редко", "persona.json": '{"id": "x"}',
                   "реплики.md": "- он: я с Петей был → она: С Петей значит", "USER.md": "Петя, учится там-то",
                   "MEMORY.md": "секрет", "memory/день.md": "дневник", "галерея/a.md": "фото",
                   "факты/люди.md": "подруга Аня"}.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text(t, encoding="utf-8")
    out.mkdir()
    (out / "USER.md").write_text("<owner's name>", encoding="utf-8")
    r = export(src, out, {"Петя": "он"}, patch={"id": "x-ru"})
    assert json.loads((out / "persona.json").read_text(encoding="utf-8"))["id"] == "x-ru"
    assert r["scrubbed"] == {"Петя": 4}
    assert "Пет" not in (out / "SOUL.md").read_text(encoding="utf-8") + (out / "реплики.md").read_text(encoding="utf-8")
    assert (out / "USER.md").read_text(encoding="utf-8") == "<owner's name>"
    assert "секрет" not in (out / "MEMORY.md").read_text(encoding="utf-8")
    assert not (out / "memory").exists() and not (out / "галерея").exists() and (out / "факты/люди.md").is_file()


def test_editor_keeps_answers_to_his_question_and_wake_note_no_blame(monkeypatch):
    """Собеседник смеётся и спрашивает — ответ не режется как «рофл»; утренняя пометка не даёт упрекнуть собеседника в молчании."""
    from types import SimpleNamespace
    from core.core.editor import his_joke
    from core.life import sleep
    assert his_joke(SimpleNamespace(text="Ахахаха", service=False))
    assert not his_joke(SimpleNamespace(text="Ахахаха\nЧасто у тебя такие ночи я вижу?", service=False))
    class DB(dict):
        def get(self, k, d=None):
            return dict.get(self, k, d)
    ctx = SimpleNamespace(db=DB({"sleep:woke:1": 1000.0}), chat_id=1, is_foreign_chat=False, cfg=SimpleNamespace(get=lambda k, d=None: d))
    monkeypatch.setattr(sleep.S, "her_tz", lambda c: "UTC")
    n = sleep.woke_note(ctx, "")
    assert "not them being silent" in n and "Answer what they asked" in n


def test_ideas_notices_talk_about_making_her_photos():
    """Собеседник спрашивает об отношении персоны к генерации фото персоны / можно ли дальше — повод сказать своё и записать."""
    from plugins.ideas.ideas import ABOUT_HER
    for t in ["что ты думаешь о том что я генерирую твои приватные фотки",
              "Как ты относишься к тому что я твои фотки делаю?",
              "И можно ли мне дальше их генерить или ты запрещаешь?",
              "Какого рода хочешь иметь возможность фотки генерить?"]:
        assert ABOUT_HER.search(t), t
    assert not ABOUT_HER.search("пойду поем, потом напишу")


async def test_group_rules_always_on_and_burst_keeps_her_quiet(tmp_path):
    """В группе правила с when: group идут в каждый ход; много сказано за 5 мин и не вопрос персоне — молчит."""
    from app.persona import Persona
    from core.people.guests import burst, group_flag
    p = tmp_path / "p"
    (p / "правила").mkdir(parents=True)
    (p / "SOUL.md").write_text("x", encoding="utf-8")
    (p / "правила" / "группа.md").write_text("---\nwhen: group, keys\nkeys: [групп]\n---\nв группе ты гость", encoding="utf-8")
    per = Persona(p)
    assert per.situational("привет всем", {"group"}) == ["в группе ты гость"]
    assert per.situational("напиши в группу", set()) == ["в группе ты гость"]
    assert per.situational("привет", set()) == []
    eng, _ = make(tmp_path)
    ctx = Ctx(eng, GROUP, "guest", GUEST, [msg(GROUP, "Петя", sender=GUEST)])
    assert group_flag(ctx) == {"group"}
    now = time.time()
    for i in range(4):
        eng.db.add_message(GROUP, "out", f"пузырь {i}", tg_id=40 + i, ts=now - 250 + i)   # один ответ из 4 пузырей
    assert not burst(ctx, ctx.batch)
    for i in range(3):
        eng.db.add_message(GROUP, "out", f"подкол {i}", tg_id=50 + i, ts=now - 180 + i * 50)
    assert burst(ctx, ctx.batch)                                                         # 4 ответа за 5 минут
    assert not burst(ctx, [msg(GROUP, "а ты что думаешь?", sender=GUEST)])            # вопрос — ответит


def test_journal_says_who_wrote_to_whom():
    """Дневник: в каждой строке — кто кому писал («я написала ей первой» / «она написала мне»), без безличного «Написала X»:
    иначе персона потом путает, кто начал (в ответе — будто написал другой ИИ, хотя разговор начат персоной)."""
    from core.life.journal import PROMPT
    assert "say who did it" in PROMPT and "without a subject" in PROMPT and "Who started" in PROMPT


def test_scene_words_and_no_short_dice_in_scene(tmp_path, monkeypatch):
    """«ляг и не спорь», «я дрочил», «какие дальше указания» — это сцена; в ней кубики «коротко» и «1–3 слова» не
    кидаются: иначе персона отвечает «умница» и замолкает, вместо того чтобы вести."""
    from core.chat import notes
    from core.chat.gallery import hot
    eng, ch = make(tmp_path)
    monkeypatch.setattr("core.life.state.stage", lambda ctx: 3)
    eng.cfg.data.setdefault("behavior", {})["voice"] = {"tinyReply": 0.3}
    eng.db.add_message(OWNER, "in", "Я дрочил уже 5 мин")
    eng.db.add_message(OWNER, "out", "ляг и не спорь")
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "Продолжай")])
    assert hot(c)
    monkeypatch.setattr("random.random", lambda: 0.01)
    out = notes.dice(c, "") or ""
    assert "коротким сообщением" not in out and "1–3 слова" not in out
    assert any("идёт сцена" in d for d in c.report["dice"])


async def test_sent_or_missing_photo_offers_unsent_ones(tmp_path):
    """Собеседник просит фото, а под слова персоны ничего нет или это уже отправлено — персоне говорят, какие ещё сегодня не уходили (по id),
    а не «выкрутись»: иначе персона отказывает при живой галерее."""
    eng, ch = make(tmp_path, extra=OPEN)
    from core.chat.gallery import media_send
    for n in ("b", "s"):
        (tmp_path / f"{n}.jpg").write_bytes(b"x")
    eng.db.set("gallery", {"items": [{"id": n, "kind": "me", "file": str(tmp_path / f"{n}.jpg"), "ext": ".jpg",
                                      "description": d} for n, d in (("b", "я читаю на кровати"),
                                                                     ("s", "селфи у зеркала в чёрном топе"))]})
    c = octx(eng)
    assert "Sent" in await media_send(c, kind="me", query="кровать")
    again = await media_send(c, kind="me", query="кровать")
    assert "already sent" in again and "id s" in again and "id b" not in again
    none = await media_send(c, kind="me", query="на пляже в купальнике")
    assert "No fitting" in none and "id s" in none


async def test_scene_photo_ask_lists_unsent_and_repeats_named(tmp_path, monkeypatch):
    """Посреди сцены «кидай фото голое» — сразу список неотправленных фото по id (а не «телефон упал»);
    и формулы, которые уже повторяются в сцене, — названы, чтобы не повторялись."""
    from core.chat import flirt, scene
    eng, ch = make(tmp_path, extra=OPEN)
    monkeypatch.setattr("core.life.state.stage", lambda ctx: 3)
    monkeypatch.setattr("core.chat.gallery.flirting", lambda ctx: True)
    (tmp_path / "n.jpg").write_bytes(b"x")
    eng.db.set("gallery", {"items": [{"id": "n", "kind": "me", "file": str(tmp_path / "n.jpg"), "ext": ".jpg",
                                      "flirt": True, "description": "лежу голая на кровати ночью"}]})
    for t in ("не смей останавливаться тимур", "и не смей останавливаться", "ляг и не спорь"):
        eng.db.add_message(OWNER, "out", t)
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "Кидай фото голое свое")])
    monkeypatch.setitem(eng.reg.tools, "photo_take", object())                   # снимать заново можно — новое
    fresh = flirt.ask_pic(c)
    assert "photo_take" in fresh and "only if it is really the same" in fresh and "id n" in fresh
    monkeypatch.delitem(eng.reg.tools, "photo_take")                               # плагина нет — из галереи
    assert "id n" in flirt.ask_pic(c) and "not a move in the game" in flirt.ask_pic(c) and "photo_take" not in flirt.ask_pic(c)
    assert "«не смей останавливаться»" in scene.repeats(c)
    c2 = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "глубже")])
    assert flirt.ask_pic(c2) == ""


def test_just_fell_asleep_still_answers_goodnight(tmp_path):
    import time
    from core.life import sleep
    eng, ch = make(tmp_path)
    eng.db.set("sleep", {"asleep": True, "since": time.time() - 60, "wakeAt": time.time() + 8 * 3600})
    eng.db.add_message(OWNER, "out", "я спать")
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "Спокойной ночи солнышко")])
    assert sleep.sleep_gate(c, c.batch) is None and "falling asleep" in sleep.sleep_note(c, "")
    eng.db.set("sleep", {"asleep": True, "since": time.time() - 3600, "wakeAt": time.time() + 8 * 3600})
    assert sleep.sleep_gate(c, c.batch) is not None


def test_editor_spots_stage_directions_in_brackets():
    from core.core.editor import ACTION
    for t in ("(прикусывает губу)", "ок\n(тихо вздыхает и убирает телефон)\nну", "(пауза)", "(шёпотом)", "*лежу тихонько*"):
        assert ACTION.search(t), t
    for t in ("(шучу)", "(ну почти)", "ну да (я знала)", "(не дай бог)"):
        assert not ACTION.search(t), t


async def test_manner_comes_from_persona_not_code(tmp_path, monkeypatch):
    """Пинок, рассказ о других чатах и редактор: манера — из реакции.md / примеры.md; без них в подсказке нет чужих фраз."""
    from core.core import editor
    from core.life import nudge
    from core.people import guests
    eng, _ = make(tmp_path)
    monkeypatch.setattr("core.life.state.quiet_now", lambda ctx: False)
    eng.db.add_message(OWNER, "in", "привет", ts=time.time() - 400)
    eng.db.add_message(OWNER, "out", "ты где был?", ts=time.time() - 300)
    said = []
    async def say(chat_id, prompt, role="chat", label=""):
        said.append(prompt)
        return ["эй"]
    eng.service_turn = say
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    await nudge.nudge(c)
    assert said and "«ну?»" not in said[0] and "алё" not in said[0]               # без раздела персоны — без чужих слов
    assert guests._how(c) == ""
    assert "Примеры:" not in editor.PROMPT.format(joke="", actions="", imagery=editor._eg("", " Примеры: {};"))
    (tmp_path / "persona" / "реакции.md").write_text("## не отвечает на мой вопрос\nпинаю капсом\n\n"
                                                     "## рассказываю ему про других\nябедничаю\n")
    eng.db.set("nudge", {})
    eng.db.delete("initiate:log")                                        # общая пауза между инициативами — не предмет этого теста
    said.clear()
    await nudge.nudge(c)
    assert "пинаю капсом" in said[0] and guests._how(c).startswith("ябедничаю")


async def test_situation_flags_follow_what_he_does(tmp_path):
    """Флаги ситуации: язык чата, что делает собеседник (флирт, грусть, просит фото), сцена и фаза сцены — для правил по ситуации."""
    from core.core.signals import situation_flags
    eng, _ = make(tmp_path)
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "мне так плохо, скучаю, малыш")])
    f = situation_flags(c)
    assert {"sad", "flirt", "lang_ru"} <= f and "scene" not in f
    eng.db.set("scene:card", {"ts": time.time(), "mode": "ролевая", "phase": "пик"})
    assert {"scene", "scene_rp", "scene_peak"} <= situation_flags(c)
    g = Ctx(eng, GROUP, "group", OWNER, [msg(GROUP, "привет", sender=OWNER)])
    assert "scene" not in situation_flags(g)
    eng.cfg.data.setdefault("persona", {})["language"] = "en"                  # язык по умолчанию — английский,
    assert "lang_ru" in situation_flags(Ctx(eng, 777, "owner", OWNER, [msg(777, "привет, как день")]))   # а собеседник пишет по-русски


async def test_tools_on_demand_hidden_until_topic(tmp_path):
    """llm.toolsOnDemand: файловые инструменты не в каждом ходе — только когда о них речь или они уже в ходу."""
    eng, _ = make(tmp_path, extra={"llm": {"toolsOnDemand": {"заметк|файл": ["file_*"]}}})
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "привет, как ты")])
    names = {t["name"] for t in eng._tools(c)}
    assert "file_read" not in names and "react_message" in names
    c2 = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "глянь мои заметки")])
    assert "file_read" in {t["name"] for t in eng._tools(c2)}
    eng.db.append_history(OWNER, [{"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "file_read"}}]}])
    assert "file_read" in {t["name"] for t in eng._tools(c)}                 # уже звучал — дело идёт, не прятать
    c.report["turn_notes"] = "[На работе — file_read.]"                    # пометка хода называет инструмент — виден
    assert "file_read" in {t["name"] for t in eng._tools(c)}
    c3 = Ctx(eng, 555, "owner", OWNER, [msg(555, "привет")])
    c3.report["turn_notes"] = "[твой файл о себе, заметки]"                   # слова темы в пометках — не повод
    assert "file_read" not in {t["name"] for t in eng._tools(c3)}
    plain, _ = make(tmp_path / "p")
    assert "file_read" in {t["name"] for t in plain._tools(Ctx(plain, OWNER, "owner", OWNER, [msg(OWNER, "привет")]))}


async def test_nightly_memory_budget_moves_old_to_archive(tmp_path):
    """memory.budget: MEMORY.md ужимается до лимита, убранное — в факты/из-памяти.md (keys: auto) и всплывает по теме."""
    import json as J
    from core.life import nightly as N
    state = tmp_path / "state"
    old = "- 2026-11-02: ходили на концерт, он потерял куртку\n" * 60
    eng, ch = make(tmp_path, [ChatResult(J.dumps({"memory": "# Память\n" + "- главное про него\n" * 15, "archive": old,
                                                  "summary": "- день прошёл"}), [], "x:y")],
                   extra={"paths": {"state": str(state)}, "memory": {"budget": 4000}})
    state.mkdir()
    (state / "MEMORY.md").write_text("# Память\n" + old, encoding="utf-8")
    eng.db.add_message(OWNER, "in", "привет", ts=time.time() - 3600)
    await N.nightly_memory(octx(eng))
    assert "LIMIT: MEMORY.md — at most 4000" in eng.llm.reqs[0].system
    assert "главное про него" in (state / "MEMORY.md").read_text() and "концерт" not in (state / "MEMORY.md").read_text()
    arch = (state / "факты" / "из-памяти.md").read_text()
    assert arch.startswith("---\nkeys: auto") and "концерт" in arch
    assert "концерт" in eng.persona.lore("помнишь тот концерт?") and not eng.persona.lore("как погода")


async def test_short_first_message_sets_chat_language(tmp_path):
    """Англоязычная по умолчанию персона, новый чат, собеседник пишет «ага» — чат русский (а не язык персоны и не тишина
    из-за двух фильтров); дальше короткое «ok» язык уже не переключает."""
    eng, ch = make(tmp_path, [ChatResult("ну и?", [], "x:y")] * 2, extra={"persona": {"language": "en"}})
    await eng.reply([msg(OWNER, "ага", mid=1)])
    assert "Reply ONLY in Russian" in eng.llm.reqs[-1].messages[-1]["content"] and ch.sent
    await eng.reply([msg(OWNER, "ok", mid=2)])
    assert "Reply ONLY in Russian" in eng.llm.reqs[-1].messages[-1]["content"]


async def test_gallery_refused_description_is_asked_plainly(tmp_path):
    """Описание в образе отказали — тот же кадр ещё раз нейтрально, как опись; отказ дважды — подсказка из имени."""
    from core.chat import gallery_inbox as G
    eng, ch = make(tmp_path)
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    src = tmp_path / "IMG_1.jpg"
    src.write_bytes(b"\xff\xd8\xff\xe0" + b"0" * 64)
    answers, systems = ["I cannot fulfill this request.", "lying nude on my bed, warm light / голая на кровати"], []

    async def chat(req, role="chat", **kw):
        systems.append(req.system)
        return type("R", (), {"text": answers.pop(0)})()
    eng.llm.chat = chat
    assert await G._describe(c, src) == "lying nude on my bed, warm light / голая на кровати"
    assert systems[1] == G.PLAIN and len(systems) == 2
    answers[:] = ["I'm sorry, I can't help.", "I cannot describe this."]
    assert await G._describe(c, src) == "my photo"



def test_fresh_scene_card_keeps_scene_on_without_hot_words(tmp_path, monkeypatch):
    """Идёт ролевая по карточке — сцена не выключается от «ладно, только тихо» или игрового «не сейчас»;
    «иду спать» — выключает, и это помнится: «напишешь после душа» без горячих слов сцену не возвращает, новое
    горячее от собеседника — возвращает."""
    import time as _t
    from core.chat.gallery import hot
    from core.life import state as S_state
    monkeypatch.setattr(S_state, "stage", lambda ctx: 3)
    eng, ch = make(tmp_path, [])
    eng.db.add_message(OWNER, "in", "не сейчас")
    eng.db.set("scene:card", {"mode": "ролевая", "ts": _t.time()})
    assert hot(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "ладно только тихо")]))
    assert not hot(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "всё, я спать")]))
    assert not hot(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "стоп")]))          # стоп-слова нет — «стоп» всерьёз
    eng.db.set("scene:end", 0)
    eng.cfg.data.setdefault("behavior", {})["scene"] = {"stopWord": "красный"}
    assert hot(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "стоп, не надо")]))     # есть своё — «стоп» в игре
    assert not hot(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "красный")]))
    eng.cfg.data["behavior"]["scene"] = {}
    eng.db.set("scene:end", 0)                                                        # конец всерьёз — помнится:
    assert not hot(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "всё хватит с меня, я устал")]))
    assert not hot(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "напишешь после душа")]))   # карточка свежая, но собеседник устал
    assert not hot(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "рано ещё")]))
    assert hot(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "*сажусь на тебя сверху*")]))    # начато снова — идёт
    assert hot(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "ладно только тихо")]))
    eng.db.set("scene:card", {"mode": "ролевая", "ts": _t.time() - 3600})
    assert not hot(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "ладно только тихо")]))



async def test_card_is_built_when_a_plan_started_without_hot_words(tmp_path, monkeypatch):
    """Сработал план — карточку сцены строим и без «горячих» слов (иначе круг: сцена по карточке, карточка по сцене)."""
    import time as _t
    from core.chat import scene
    from app.llm.base import ChatResult
    import json as _j
    eng, ch = make(tmp_path, [ChatResult(_j.dumps({"mode": "ролевая", "where": "под его столом"}), [], "x:y")])
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "сижу на конференции, молчу")])
    eng.db.add_message(OWNER, "out", "залезаю под стол")
    await scene.keep_card(c, {"sent": ["залезаю под стол"]})
    await asyncio.sleep(0.05)
    assert not eng.db.get("scene:card")                                     # ни сцены, ни плана — не строим
    eng.db.set("plans:fired", {"под столом на созвоне": _t.time()})
    await scene.keep_card(c, {"sent": ["залезаю под стол"]})
    await asyncio.sleep(0.05)
    assert eng.db.get("scene:card")["mode"] == "ролевая"



def test_no_own_photo_dice_in_roleplay(tmp_path, monkeypatch):
    """В ролевой своё фото — только по просьбе собеседника: кубик «подогреть фото» не бросаем, в подсказке — так и сказано."""
    import time as _t
    from core.chat import flirt
    from core.life import state as S_state
    monkeypatch.setattr(S_state, "stage", lambda ctx: 3)
    eng, ch = make(tmp_path, [])
    called = []
    monkeypatch.setattr(flirt, "tease_pic", lambda ctx: called.append(1) or " ПОДОГРЕЙ")
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "ммм")])
    eng.db.set("scene:card", {"mode": "ролевая", "ts": _t.time()})
    note = flirt.scene_note(c, "") or ""
    assert "only if they ask" in note and "warm them up" not in note and not called
    eng.db.set("scene:card", {"mode": "секстинг", "ts": _t.time()})
    assert "ПОДОГРЕЙ" in (flirt.scene_note(c, "") or "")



def test_photo_server_waits_out_vram_shortage(monkeypatch):
    """Фотосервер: нехватку видеопамяти (на карте чужая задача) пережидает и повторяет; другие ошибки — сразу."""
    import importlib
    import importlib.util
    import sys
    import types
    if importlib.util.find_spec("tools.photo_server") is None:
        pytest.skip("owner's tool, not in the public tree")
    fake = types.ModuleType("torch")
    fake.cuda = types.SimpleNamespace(empty_cache=lambda: None)
    pil = types.ModuleType("PIL")
    pil.Image = types.SimpleNamespace(Image=object)
    for name, mod in (("torch", fake), ("numpy", types.ModuleType("numpy")), ("PIL", pil)):
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.delitem(sys.modules, "tools.photo_server", raising=False)
    ps = importlib.import_module("tools.photo_server")
    calls, slept = [], []
    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("CUDA out of memory. Tried to allocate 5.55 GiB")
        return "img"
    assert ps.retry_oom(flaky, tries=4, wait=7, sleep=slept.append) == "img" and slept == [7, 7]
    with pytest.raises(ValueError):
        ps.retry_oom(lambda: (_ for _ in ()).throw(ValueError("bad prompt")), sleep=slept.append)
    with pytest.raises(RuntimeError):
        ps.retry_oom(lambda: (_ for _ in ()).throw(RuntimeError("out of memory")), tries=2, wait=0, sleep=slept.append)


async def test_model_thinking_never_reaches_him(tmp_path):
    """Модель вывалила рассуждения в ответ (сандбокс 2026-12-18) — целиком не уходит, движок переспрашивает раз."""
    from core.core.filters import no_thinking
    eng, ch = make(tmp_path)
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "ммм")])
    leak = ("ложись\n\nПодходящие короткие: «вот так», «тут я», «ближе» — вопрос нельзя (не заканчивать вопросом).\n\n"
            "Возьму «вот так».\n\nФинальный ответ: «вот так»\n\nActually let me reconsider — «я тут» тоже тепло.\n\n"
            "Отвечаю.вот так")
    assert no_thinking(c, leak) is None and "reasoning" in c.report["redo"]
    weak = "Хм, но надо проверить\n\nВозьму «ближе»\n\nкоротко, 1–3 слова, без вопроса"
    assert no_thinking(Ctx(eng, OWNER, "owner", OWNER, []), weak) is None
    for ok in ("а ты без вопроса не можешь что ли", "вот так / ближе иди", "хм / ну ладно", "ответ — нет",
               "это финал сезона вообще то", "actually i'm fine"):
        assert no_thinking(Ctx(eng, OWNER, "owner", OWNER, []), ok) == ok
    eng2, ch2 = make(tmp_path / "b", [ChatResult(leak, [], "x:y"), ChatResult("вот так", [], "x:y")])
    eng2.db.add_message(OWNER, "in", "ммм")
    await eng2.reply([msg(OWNER, "ммм")])
    assert ch2.sent[-1][1] == "вот так" and len(eng2.llm.reqs) == 2
    assert "reasoning" in eng2.llm.reqs[1].messages[-1]["content"]


async def test_reasoning_about_message_count_never_reaches_him(tmp_path):
    """Сандбокс 2026-12-20 (р3, v1): после реплик ушло рассуждение «это 4-е сообщение, предел три, объединю». Целиком не
    уходит; живые фразы с одним из признаков — уходят."""
    from core.core.filters import no_thinking
    eng, ch = make(tmp_path)
    leak = ("И вопрос про сборы: может он знает что за пятница/суббота.\nСтоит спросить - \"а вы вообще куда собираетесь?\". "
            "Это 4-е сообщение. Нормально в пределах трёх? Предел три. Ладно три сообщения в последнем объединю. Может:")
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "ну")])
    assert no_thinking(c, leak) is None and "reasoning" in c.report["redo"]
    en = "That's the 4th message. Within three, so I'll merge the last two. Maybe:"
    assert no_thinking(Ctx(eng, OWNER, "owner", OWNER, []), en) is None
    for ok in ("объединим наши планы, ок?", "стоит спросить у него", "может: ты и прав", "в пределах разумного, да",
               "предел моего терпения", "ладно, объединю два дела в один день", "i'll merge these two tomorrow",
               "maybe: but not today", "это уже 4-е сообщение подряд от тебя, ты чего"):
        assert no_thinking(Ctx(eng, OWNER, "owner", OWNER, []), ok) == ok


async def test_length_finish_reason_writes_truncated_event(tmp_path):
    """Обрыв по лимиту токенов (finish_reason="length") виден в базе: роль и модель; ответ при этом не меняется."""
    from types import SimpleNamespace as NS

    from app.llm.base import ChatRequest
    from app.llm.openai_compat import OpenAICompatProvider
    from app.llm.router import LLM

    def resp(finish):
        return NS(choices=[NS(message=NS(content="обрыв", tool_calls=None), finish_reason=finish)], usage=None)

    class Completions:
        def __init__(self):
            self.items = [resp("length"), resp("stop")]

        async def create(self, **kw):
            return self.items.pop(0)

    prov = OpenAICompatProvider("a", {"api_key": "k", "base_url": "http://x"})
    prov.client = NS(chat=NS(completions=Completions()))
    eng, _ = make(tmp_path)
    llm = LLM({}, {"chat": "a:m1"})
    llm._providers["a"] = prov
    llm.on_event = eng.db.event
    req = ChatRequest(system="s", messages=[{"role": "user", "content": "x"}])
    res = await llm.chat(req, role="service")
    assert res.text == "обрыв" and res.finish == "length"
    ev = [json.loads(r["data"]) for r in eng.db.events("truncated")]
    assert ev == [{"role": "service", "model": "a:m1"}]
    await llm.chat(req)       # "stop" — события нет
    assert len(eng.db.events("truncated")) == 1


async def test_instruction_garbage_never_reaches_him(tmp_path):
    """Вместо ответа — список указаний самой себе (сандбокс 2026-12-19, «флирт с фото»): целиком не уходит, движок
    переспрашивает раз. Живые сообщения с парой просьб и «поставь точку» в смысле «хватит» — уходят."""
    from core.core.filters import no_thinking
    eng, ch = make(tmp_path)
    junk = ("на\n\n\n\nПрочитай свое сообщение с пометками, отправь еще пару, если нужно, но не надо сильно смешить. "
            "И не пиши ничего лишнего. И не говори, что я уже что-то отправил. И помни, что у меня нет рук. И еще ты "
            "должен написать мне 3 сообщения, но не больше. И не забудь про кота. И не пиши про кота. И в конце поставь "
            "точку. И не ставь точку.")
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "а что-нибудь погорячее?")])
    assert no_thinking(c, junk) is None and c.report["redo"]
    chain = "И не пиши. И не говори. И помни. И не забудь"                     # без меток, одна цепочка указаний
    assert no_thinking(Ctx(eng, OWNER, "owner", OWNER, []), chain) is None
    for ok in ("главное не пиши \"желаю счастья здоровья успехов\" / пиши как вы реально общаетесь / и не текст а "
               "голосовое ему скинь", "и не забудь поесть. и напиши как доедешь", "давай поставим точку в этом споре",
               "ты должен написать мне когда доедешь", "And don't forget the charger. And text me"):
        assert no_thinking(Ctx(eng, OWNER, "owner", OWNER, []), ok) == ok


async def test_tool_markup_never_reaches_him(tmp_path):
    """Модель написала вызов инструмента текстом (замер юмора 2026-12-20, DSML): целиком — не уходит и просит повтор;
    живой текст рядом уходит без разметки; «<3», «<b>» и код в ``` не трогаются."""
    from core.core.filters import no_tool_markup
    eng, ch = make(tmp_path)
    dsml = ('<｜DSML｜ calls>\n<｜DSML｜ invoke name="reply_to"/>\n<｜DSML｜ parameter name="id">5</｜DSML｜ parameter>')
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    assert no_tool_markup(c, dsml) is None and "tool call" in c.report["redo"]
    assert eng.db.events("suppressed")
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    assert no_tool_markup(c, 'ну привет\n<｜DSML｜ invoke name="x">') == "ну привет" and "redo" not in c.report
    assert no_tool_markup(c, 'ну привет\n\n<invoke name="x">\n\nкак дела') == "ну привет\n\nкак дела"
    for bad in ('<invoke name="reply_to">', "<function_calls>", "</tool_use>", "<|tool_call_begin|>", "[TOOL_CALLS] x",
                '{"name": "reply_to", "arguments": {"id": 5}}'):
        assert no_tool_markup(Ctx(eng, OWNER, "owner", OWNER, []), bad) is None
    for ok in ("люблю тебя <3", "это <b>важно</b>", "a < b и b > c", "```\n<invoke name=\"x\">\n```"):
        assert no_tool_markup(Ctx(eng, OWNER, "owner", OWNER, []), ok) == ok


async def test_voice_only_in_his_language(tmp_path):
    """Собеседник пишет по-английски — голосовое по-русски не уходит (сандбокс 2026-12-18, «РП по-английски»)."""
    from core.chat.voice import script, voice_send
    assert script("come here mmm") == "lat" and script("иди сюда") == "cyr" and script("ммм") is None
    eng, ch = make(tmp_path, extra={"voice": {"ttsUrl": "http://tts.invalid/tts"}})
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    eng.db.add_message(OWNER, "in", "moan for me")
    out = await voice_send(c, "ммм… вот так? ну скажи хоть что-нибудь")
    assert "not in the language" in out


async def test_group_burst_still_hears_talk_about_her(tmp_path, monkeypatch):
    """Много сказано за 5 мин — «Лиза: она молчит, значит бот» всё равно идёт модели (это про персону, сандбокс
    2026-12-18); вклиниться при этом нельзя. Просто болтовня — молчит без модели."""
    from core.people import guests
    eng, _ = make(tmp_path)
    now = time.time()
    for i in range(4):
        eng.db.add_message(GROUP, "out", f"подкол {i}", tg_id=50 + i, ts=now - 200 + i * 50)
    asked = []

    async def decide(ctx, allow):
        asked.append(allow)
        return "me"
    monkeypatch.setattr(guests, "decide", decide)
    about = Ctx(eng, GROUP, "guest", GUEST, [msg(GROUP, "она молчит, значит бот", sender=GUEST)])
    assert await guests.group_gate(about, about.batch) is None and asked == [False]
    chat = Ctx(eng, GROUP, "guest", GUEST, [msg(GROUP, "мясо беру я", sender=GUEST)])
    assert await guests.group_gate(chat, chat.batch) is not None and len(asked) == 1


def test_group_lang_ignores_her_name_and_reads_the_chat(tmp_path):
    """Английская по умолчанию персона в русской группе (сандбокс 2026-12-18): на первые реплики молчание, язык не
    смотрели; «mAI, рассуди нас» — латинское имя персоны не в счёт, а язык — по тому, что писали в чате."""
    from core.chat.lang import chat_lang, observe
    eng, ch = make(tmp_path, extra={"persona": {"name": "mAI", "language": "en"}})
    for t in ("айфон лучше андроида, тут без вариантов", "ну и переплачивай дальше", "зато работает"):
        eng.db.add_message(GROUP, "in", t, sender_id=GUEST)
    c = Ctx(eng, GROUP, "guest", GUEST, [msg(GROUP, "mAI ok?", sender=GUEST)])
    assert observe(c) == "ru" and chat_lang(c) == "ru"                           # по одному сообщению не понять — по чату
    d = Ctx(eng, GROUP + 1, "guest", GUEST, [msg(GROUP + 1, "mAI, рассуди нас", sender=GUEST)])
    assert observe(d) == "ru"                                                    # имя латиницей — не язык


async def test_first_short_russian_message_is_not_silenced(tmp_path):
    """Английская по умолчанию персона, первое сообщение «ок» (сандбокс 2026-12-19): чат остаётся английским, но
    русский ответ не режется как «не тот язык», пока собеседник пишет по-русски — иначе английский режет фильтр
    латиницы, русский — фильтр языка, и уходит тишина."""
    from core.chat.lang import chat_lang, observe, wrong_lang
    eng, ch = make(tmp_path, extra={"persona": {"language": "en"}})
    eng.db.add_message(OWNER, "in", "ок")
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "ок")])
    assert observe(c) is None and chat_lang(c) == "en"
    assert wrong_lang(c, "ну ок") == "ну ок"
    eng.db.add_message(OWNER, "in", "what are you doing")
    assert wrong_lang(c, "сижу рисую") == ""                           # собеседник по-английски — русский абзац вон


async def test_uncapped_service_turn_passes_the_unanswered_limit(tmp_path):
    """ctx.say(uncapped=True) — обещанное сообщение (будильник: «проспал») не режет лимит «без ответа»;
    обычный служебный ход тот же лимит молча режет."""
    eng, ch = make(tmp_path, [ChatResult("ну ты и спишь", [], "x:y")] * 2, extra={"behavior": {"maxUnanswered": 2}})
    eng.db.add_message(OWNER, "in", "спокойной ночи", ts=time.time() - 9 * 3600)
    for i in range(4):
        eng.db.add_message(OWNER, "out", f"эй {i}", ts=time.time() - 3600 + i * 600)
    c = octx(eng)
    assert await c.say("напиши ему") == []
    assert await c.say("напиши ему", uncapped=True) == ["ну ты и спишь"]


def test_replicas_of_ordinary_file_never_go_to_guests(tmp_path):
    """Обычный реплики.md — только владельцу; остальным образцы берутся из guest/реплики.md."""
    from core.chat import replicas
    eng, ch = make(tmp_path)
    (tmp_path / "persona" / "реплики.md").write_text(
        "- он: эй → она: без темы\n## день\n- он: как дела → она: норм\n## наше\n- он: помнишь → она: ещё бы\n")
    (tmp_path / "persona" / "scenarios.md").write_text("## день\nдень\n")
    (tmp_path / "persona" / "guest").mkdir()
    (tmp_path / "persona" / "guest" / "реплики.md").write_text("## гостям\n- он: как дела → она: сойдёт\n")
    guest = Ctx(eng, GROUP, "guest", 555, [msg(GROUP, "как дела", sender=555)])
    assert {i["topic"] for i in replicas.pick(guest, "как дела")} == {"гостям"}
    owner = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "как дела")])
    assert {i["topic"] for i in replicas.pick(owner, "как дела")} == {"", "день", "наше"}


def test_their_style_signal(tmp_path):
    """Как он пишет — факт для «подумать»: мало сообщений — ничего; коротко, строчными, без точек, со скобками."""
    eng, ch = make(tmp_path)
    from core.core import signals
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "ну чё")])
    assert signals.their_style(c) is None
    for t in ["привет))", "ну чё там", "го гулять)))", "да не знаю", "ща буду"]:
        eng.db.add_message(OWNER, "in", t, sender_id=OWNER)
    st = signals.their_style(c)
    assert "short" in st and "lowercase" in st and "no punctuation" in st and "brackets" in st and "no emoji" in st


def test_auto_sleep_not_from_scene_actions(tmp_path, monkeypatch):
    """Ночью «ложусь» в ремарке сцены не укладывает спать: голое «ложусь» — не прощание, а в сцене прощания не ищем;
    «всё, ложусь спать» вне сцены — укладывает."""
    eng, ch = make(tmp_path)
    from core.life import sleep
    from core.life import state as S
    monkeypatch.setattr(S, "night_now", lambda ctx: True)
    c = octx(eng)
    sleep.sleep_outgoing(c, "*ложусь затылком тебе на плечо*")
    assert not S.asleep(eng.db)
    eng.db.set("scene:card", {"ts": time.time(), "mode": "ролевая"})
    sleep.sleep_outgoing(c, "ну всё до завтра")
    assert not S.asleep(eng.db)
    eng.db.set("scene:card", {})
    sleep.sleep_outgoing(c, "всё ложусь спать")
    assert S.asleep(eng.db)


async def test_journal_says_who_started_from_the_db(tmp_path):
    """Дневник: кто начал разговор — фактом из базы. Кусок — продолжение разговора → «started: earlier», модель не
    гадает «кто первым»; разговор после тишины → первым написал тот, чьё первое сообщение. Род — как в её репликах."""
    import time as _t
    eng, ch = make(tmp_path, [ChatResult('{"entries": []}', [], "x:y"), ChatResult('{"entries": []}', [], "x:y")], extra=OPEN)
    now = _t.time()
    eng.db.add_message(OWNER, "out", "ты где")
    eng.db.conn.execute("UPDATE messages SET ts=?", (now - 600,))
    from core.life import journal
    await journal.journal_tick(octx(eng))
    first = eng.llm.reqs[0].messages[0]["content"]
    assert "started: here — the first message is by you" in first
    assert "same grammatical form as your own lines" in eng.llm.reqs[0].system
    eng.db.add_message(OWNER, "in", "тут")
    eng.db.conn.execute("UPDATE messages SET ts=? WHERE text='тут'", (now - 300,))
    await journal.journal_tick(octx(eng))
    assert "started: earlier" in eng.llm.reqs[1].messages[0]["content"]


def _say_out(eng, texts):
    for i, t in enumerate(texts):
        eng.db.add_message(OWNER, "out", t, tg_id=1000 + i)


async def test_journal_request_has_own_lines_from_same_chat_only(tmp_path):
    """Образцы формы — её строки из ТОГО ЖЕ чата раньше куска (≤ 3, > 25 знаков, без медиа, ≤ 160 знаков); строка из
    другого чата (личка владельца) в блок не попадает; ранних строк нет — строки образцов нет."""
    from core.life import journal
    eng, ch = make(tmp_path, [ChatResult('{"entries": []}', [], "x:y"), ChatResult('{"entries": []}', [], "x:y")], extra=OPEN)
    eng.db.add_message(OWNER, "in", "тут", sender_id=OWNER)
    eng.db.conn.execute("UPDATE messages SET ts=?", (time.time() - 600,))
    await journal.journal_tick(octx(eng))
    first = eng.llm.reqs[0]
    assert "your earlier lines here" not in first.messages[0]["content"]
    assert "your earlier lines here" in first.system and "gender" not in first.system.lower()
    eng.db.add_message(555, "out", "секрет из другой лички, длинная строка", tg_id=9)
    for i, t in enumerate(["я ответила ей что-то длинное и понятное", "коротко", "x" * 300,
                           "подпись к картинке, достаточно длинная"]):
        eng.db.add_message(OWNER, "out", t, tg_id=i + 1, media={"kind": "photo"} if i == 3 else None)
    eng.db.conn.execute("UPDATE messages SET ts=ts-25000 WHERE direction='out'")
    eng.db.add_message(OWNER, "in", "ещё", sender_id=OWNER)
    eng.db.conn.execute("UPDATE messages SET ts=? WHERE text='ещё'", (time.time() - 300,))
    await journal.journal_tick(octx(eng))
    body = eng.llm.reqs[1].messages[0]["content"]
    line = next(ln for ln in body.splitlines() if "your earlier lines here" in ln)
    assert "я ответила ей что-то длинное и понятное" in line and "x" * 160 in line and "x" * 161 not in line
    assert "секрет из другой лички" not in body and "коротко" not in line and "подпись к картинке" not in line


def test_journal_own_lines_same_chat_before_chunk_max3(tmp_path):
    from core.life import journal
    eng, ch = make(tmp_path, extra=OPEN)
    for i in range(5):
        eng.db.add_message(OWNER, "out", f"строка номер {i}, достаточно длинная", ts=100 + i)
    eng.db.add_message(555, "out", "чужой чат, достаточно длинная строка", ts=101)
    eng.db.add_message(OWNER, "out", "после куска, достаточно длинная строка", ts=300)
    got = journal.own_lines(octx(eng), OWNER, 200)
    assert got == [f"строка номер {i}, достаточно длинная" for i in (2, 3, 4)]
    assert journal.own_lines(octx(eng), 777, 200) == []


async def _journal_mine(tmp_path, mine, she_wrote):
    from core.life import journal
    reply = '{"entries": [{"chat": %d, "text": "Я ответил Бобу", "private": false, "mine": %s}]}' % (OWNER, mine)
    eng, ch = make(tmp_path, [ChatResult(reply, [], "x:y")], extra=OPEN)
    eng.db.add_message(OWNER, "in", "привет", sender_id=OWNER)
    if she_wrote:
        eng.db.add_message(OWNER, "out", "ответила")
    eng.db.conn.execute("UPDATE messages SET ts=?", (time.time() - 600,))
    await journal.journal_tick(octx(eng))
    return eng, [e["text"] for e in journal.entries(octx(eng))]


async def test_journal_mine_true_without_her_lines_is_dropped(tmp_path):
    eng, got = await _journal_mine(tmp_path, "true", False)
    assert got == []
    ev = eng.db.conn.execute("SELECT data FROM events WHERE kind='suppressed'").fetchall()
    assert any("journal_self" in r["data"] for r in ev)
    assert "Only lines marked \"you\" are yours" in eng.llm.reqs[0].system


async def test_journal_mine_false_is_kept(tmp_path):
    assert (await _journal_mine(tmp_path, "false", False))[1] == ["Я ответил Бобу"]


async def test_journal_mine_true_with_her_line_is_kept(tmp_path):
    assert (await _journal_mine(tmp_path, "true", True))[1] == ["Я ответил Бобу"]


async def test_journal_keeps_entries_with_mid_sentence_i_when_she_wrote_nothing(tmp_path):
    from core.life import journal
    t = "Пэт спросила, где я был; Боб заметил, что я долго молчал"
    eng, ch = make(tmp_path, [ChatResult('{"entries": [{"chat": %d, "text": "%s", "private": false}]}' % (OWNER, t), [], "x:y")], extra=OPEN)
    eng.db.add_message(OWNER, "in", "привет", sender_id=OWNER)
    eng.db.conn.execute("UPDATE messages SET ts=?", (time.time() - 600,))
    await journal.journal_tick(octx(eng))
    assert [e["text"] for e in journal.entries(octx(eng))] == [t]


async def test_gallery_list_hides_flirt_and_is_short(tmp_path, monkeypatch):
    import core.chat.gallery as G
    eng, ch = make(tmp_path, extra=OPEN)
    f = tmp_path / "a.jpg"
    f.write_bytes(b"x")
    items = [{"id": "f1", "kind": "me", "file": str(f), "ext": ".jpg", "description": "секретный флирт", "flirt": True},
             {"id": "p1", "kind": "me", "file": str(f), "ext": ".jpg", "description": "обычное"},
             {"id": "gone", "kind": "me", "file": str(tmp_path / "нет.jpg"), "ext": ".jpg", "description": "файл потерян"}]
    eng.db.set("gallery", {"items": items})
    c = octx(eng)
    monkeypatch.setattr(G, "flirt_open", lambda ctx: False)
    out = await G.media_send(c, list=True)
    assert "p1" in out and "f1" not in out and "gone" not in out
    monkeypatch.setattr(G, "flirt_open", lambda ctx: True)
    assert "f1" in await G.media_send(c, list=True)


async def test_gallery_list_capped_and_descriptions_cut(tmp_path):
    import core.chat.gallery as G
    eng, ch = make(tmp_path, extra=OPEN)
    f = tmp_path / "a.jpg"
    f.write_bytes(b"x")
    eng.db.set("gallery", {"items": [{"id": f"i{n}", "kind": "me", "file": str(f), "ext": ".jpg", "description": "д" * 300}
                                     for n in range(40)]})
    lines = (await G.media_send(octx(eng), list=True)).splitlines()
    assert len(lines) == 16 and lines[-1].startswith("…and 25 more")
    assert lines[0].startswith("i25 ") and lines[14].startswith("i39 ")
    assert all(len(ln) < 120 for ln in lines[:15]) and lines[0].endswith("…")


def test_history_cuts_long_tool_replies():
    """Длинный ответ инструмента в истории — только начало; JSON остаётся валидным; пары вызов-ответ целы."""
    import json
    from app.engine import _as_sent
    text = "слово " * 900                                           # 5400 знаков
    as_json = json.dumps({"items": ["x" * 50] * 100})              # так кладёт router не-строку
    added = [{"role": "assistant", "content": "", "tool_calls": [{"id": "a"}, {"id": "b"}, {"id": "c"}, {"id": "d"}]},
             {"role": "tool", "tool_call_id": "a", "content": text},
             {"role": "tool", "tool_call_id": "b", "content": as_json},
             {"role": "tool", "tool_call_id": "c", "content": "коротко"},
             {"role": "tool", "tool_call_id": "d", "content": [{"type": "image_url"}]},
             {"role": "assistant", "content": "ок"}]
    out = _as_sent(added, ["ок"], 1500)
    a, b, c, d = out[1:5]
    assert a["content"].startswith("слово слово") and len(a["content"].split("\n[")[0]) <= 1500
    head, marker = a["content"].split("\n[… cut: ")
    assert head.endswith("слово") and marker == f"{len(text) - len(head)} more chars; call the tool again if you need it]"
    j = json.loads(b["content"])
    assert j["cut"] is True and j["chars"] == len(as_json) and as_json.startswith(j["preview"]) and len(j["preview"]) == 1420
    assert c["content"] == "коротко" and d["content"] == [{"type": "image_url"}] and out[-1] == added[-1]
    assert [m.get("tool_call_id") for m in out] == [m.get("tool_call_id") for m in added]
    assert _as_sent(added, ["ок"], 0) == _as_sent(added, ["ок"])   # 0 — как раньше
    assert _as_sent(added, ["ок"])[1]["content"] == text


async def test_hot_follows_scene_field_of_thought(tmp_path, monkeypatch):
    """Р2: поле scene из «мысли» главнее слов и карточки; нет поля — как раньше (по словам)."""
    from core.chat import gallery
    eng, ch = make(tmp_path)
    monkeypatch.setattr("core.life.state.stage", lambda ctx: 3)
    eng.db.add_message(OWNER, "in", "сними футболку")
    eng.db.add_message(OWNER, "out", "целую в шею и держу твои запястья")
    eng.db.set("scene:card", {"mode": "ролевая", "ts": time.time()})

    def ctx(text, scene="missing"):
        c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, text)])
        if scene != "missing":
            c.report["scene"] = scene
        return c
    assert gallery.hot(ctx("ммм а дальше"))                       # без поля — как раньше
    assert gallery.hot(ctx("ммм а дальше", None))                 # None — поля нет
    assert not gallery.hot(ctx("ммм а дальше", "нет"))            # горячие слова и свежая карточка, но «мысль» говорит «нет»
    assert not gallery.hot(ctx("ммм а дальше", "флирт"))
    assert gallery.hot(ctx("как дела с проектом", "сцена"))       # бытовые слова, но «мысль» видит сцену


async def test_hot_without_field_uses_last_thought_decision(tmp_path, monkeypatch):
    """Б4: хода без поля «мысли» решает её последнее свежее решение (scene:last), а не горячие слова."""
    from core.chat import gallery
    eng, ch = make(tmp_path)
    monkeypatch.setattr("core.life.state.stage", lambda ctx: 3)
    eng.db.add_message(OWNER, "in", "сними футболку")
    eng.db.add_message(OWNER, "out", "целую в шею и держу твои запястья")

    def ctx(text, scene="missing"):
        c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, text)])
        if scene != "missing":
            c.report["scene"] = scene
        return c
    assert gallery.hot(ctx("ммм а дальше", "сцена"))
    last = eng.db.get("scene:last")
    assert last["v"] == "сцена" and time.time() - last["ts"] < 5
    assert gallery.hot(ctx("как дела с проектом"))                         # без поля, свежее «сцена» — True
    assert not gallery.hot(ctx("я устал, скинь фото себя"))                # стоп в пачке при свежем «сцена»
    eng.db.set("scene:end", 0)
    eng.db.set("scene:last", {"v": "сцена", "ts": time.time() - gallery.HOT_MIN * 60 - 5})
    assert gallery.hot(ctx("ммм а дальше"))                                # не свежее — старое правило по словам
    assert not gallery.hot(ctx("ммм а дальше", "нет"))                     # решение «нет»
    assert not gallery.hot(ctx("ммм а дальше"))                            # слова горячие, но решает мысль, не слова


async def test_hot_scene_field_is_stronger_than_card_but_not_than_stop(tmp_path, monkeypatch):
    """Р2 (после ревизий): поле главнее карточки; карточка следует за полем; стоп владельца главнее поля; группа/чужой — False."""
    from core.chat import gallery
    eng, ch = make(tmp_path)
    monkeypatch.setattr("core.life.state.stage", lambda ctx: 3)

    def ctx(text, scene, chat=OWNER, who="owner"):
        c = Ctx(eng, chat, who, OWNER if chat == OWNER else None, [msg(chat, text)])
        c.report["scene"] = scene
        return c
    eng.db.set("scene:card", {"mode": "секстинг", "phase": "разгон", "ts": time.time()})
    assert not gallery.hot(ctx("что делаешь", "нет"))
    card = eng.db.get("scene:card")
    assert card["mode"] == "нет" and card["phase"] == "разгон" and time.time() - card["ts"] < 5   # карточка последовала за полем
    assert gallery.hot(ctx("ну?", "сцена"))                                                      # карточка «нет» не мешает полю
    eng.db.set("scene:card", {"mode": "ролевая", "ts": time.time()})
    assert not gallery.hot(ctx("ну?", "флирт")) and eng.db.get("scene:card")["mode"] == "нет"
    # стоп владельца главнее поля, и конец записан
    eng.db.set("scene:end", 0)
    assert not gallery.hot(ctx("я устал", "сцена"))
    assert float(eng.db.get("scene:end")) > 0
    # стоп рядом с горячим (сработала бы ветка поля) — всё равно False, конец не сброшен
    eng.db.set("scene:end", 0)
    assert gallery.hot(ctx("скинь фото себя", "сцена"))                     # горячее без стопа — поле решает
    assert not gallery.hot(ctx("спать пора, скинь фото себя на ночь", "сцена"))
    assert float(eng.db.get("scene:end")) > 0
    # группа и чужой чат — всегда False
    assert not gallery.hot(ctx("ммм", "сцена", chat=GROUP, who="group"))
    assert not gallery.hot(ctx("ммм", "сцена", chat=GUEST, who="guest"))


async def test_scene_note_when_field_is_scene_despite_card_no(tmp_path, monkeypatch):
    from core.chat import flirt
    eng, ch = make(tmp_path)
    monkeypatch.setattr("core.life.state.stage", lambda ctx: 3)
    monkeypatch.setattr("core.chat.flirt.hot", lambda ctx: ctx.report.get("scene") == "сцена")
    eng.db.set("scene:card", {"mode": "нет", "ts": time.time()})
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "ну?")])
    c.report["scene"] = "сцена"
    assert "intimate scene" in (flirt.scene_note(c, "") or "")


async def test_quote_myself_does_not_send_text_itself(tmp_path):
    from core.chat.gallery import quote_myself
    eng, ch = make(tmp_path)
    eng.db.add_message(OWNER, "out", "я писала про ключи от дачи", tg_id=777)
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "ну?", mid=5)])
    r = await quote_myself(c, "ключи дачи")
    assert ch.sent == [] and "[[reply_to:777]]" in r and "quoted" not in c.report      # текст пойдёт обычным ответом хода
    from app.text import split_bubbles
    [b] = split_bubbles("[[reply_to:777]] Ключи у меня")
    assert b.reply_to == 777 and b.text == "Ключи у меня"                              # метка с id её сообщения — как с его id
    r = await quote_myself(c, "ключи дачи", mode="forward")
    assert ch.forwards and ch.sent == [] and "Forwarded" in r
    assert "No such message" in await quote_myself(c, "совсем другое")


def test_parrot_with_reply_tag_and_short_echo(tmp_path):
    from core.core.filters import no_parrot
    eng, _ch = make(tmp_path)
    c = lambda t: Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, t)])
    cc = c("Так тебя тогда ещё не было")
    assert no_parrot(cc, "[[reply_to:5]] Так тебя тогда еще не было") is None and "repeats" in cc.report["redo"]   # метка не выключает
    cc = c("Или зассала?")
    assert no_parrot(cc, "Зассала?") is None and "repeats" in cc.report["redo"]          # короткий повтор-вопрос подряд
    assert no_parrot(c("Или зассала?"), "[[reply_to:5]] Зассала?") is None
    assert no_parrot(c("завтра утром или вечером?"), "Завтра утром?") is None
    for his, mine in [("я тоже тебя люблю", "Я тоже"), ("люблю тебя", "Люблю тебя"), ("кофе будешь", "Кофе"),
                      ("завтра утром или вечером", "Завтра утром"), ("привет", "прив"),
                      ("мне неприятно, понимаешь", "понимаю"), ("ты придёшь?", "да"), ("сегодня?", "сегодня"),
                      ("как дела", "Как?"), ("когда приедешь", "Когда?"),
                      ("я серьёзно", "Серьёзно?"), ("это правда", "Правда?"), ("приходи вечером", "Вечером?")]:
        assert no_parrot(c(his), mine) == mine
    keep = "[[reply_to:5]] бедный\n\nиди ляг"
    assert no_parrot(c("я устал"), keep) == keep                                         # метка цитаты у прошедшего сохраняется
    assert no_parrot(c("я устал"), "[[reply_to:5]] устал значит\n\nиди ляг") == "[[reply_to:5]] иди ляг"
    assert no_parrot(c("я устал"), "[[reply_to:5]] [фото] устал") == "[[reply_to:5]] [фото] устал"


def _fixed_now(monkeypatch, *mods):
    """23.12.2026 10:00 в Варшаве (поясе владельца в тесте); модули читают время через свой `time`."""
    import datetime as dt
    import types
    from zoneinfo import ZoneInfo
    now = dt.datetime(2026, 12, 23, 10, 0, tzinfo=ZoneInfo("Europe/Warsaw")).timestamp()
    for m in mods:
        monkeypatch.setattr(m, "time", types.SimpleNamespace(time=lambda: now))
        if hasattr(m, "clock"):                                  # `from app.timeutil import clock` — the module's own name
            monkeypatch.setattr(m, "clock", lambda: now)
    monkeypatch.setattr("app.timeutil.clock", lambda: now)     # day_label reads clock() (948f944), not the module's time
    return now


def test_journal_note_has_a_day_on_every_line(tmp_path, monkeypatch):
    """Запись 23:50 вчера и 23:50 сегодня во входе различаются: у строки день, и у «Already here» тоже."""
    import datetime as dt
    from zoneinfo import ZoneInfo
    from core.life import journal
    now = _fixed_now(monkeypatch, journal)

    def at(d, h, m):
        return dt.datetime(2026, 12, d, h, m, tzinfo=ZoneInfo("Europe/Warsaw")).timestamp()
    eng, ch = make(tmp_path, [], extra=OPEN)
    eng.db.set("journal", [
        {"ts": at(22, 23, 50), "chat": GUEST, "label": "личка: Ваня", "text": "вчерашнее про лодку", "private": False},
        {"ts": at(23, 8, 10), "chat": GUEST, "label": "личка: Ваня", "text": "сегодняшнее про зонт", "private": False},
        {"ts": at(22, 23, 55), "chat": OWNER, "label": "личка: он", "text": "рассказала про лодку", "private": True},
        {"ts": at(23, 8, 20), "chat": OWNER, "label": "личка: он", "text": "рассказала про зонт", "private": True},
    ])
    assert now - at(22, 23, 50) < 24 * 3600
    n = journal.journal_note(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "чё как")]), "")
    assert "  yesterday (22 Dec) 23:50 личка: Ваня: вчерашнее про лодку" in n
    assert "  today 08:10 личка: Ваня: сегодняшнее про зонт" in n
    assert "  yesterday (22 Dec) 23:55 рассказала про лодку" in n.split("Already here")[1]
    assert "  today 08:20 рассказала про зонт" in n.split("Already here")[1]


async def test_promises_signal_has_a_day(tmp_path, monkeypatch):
    """Обещание вчера — «yesterday (22 Dec)», сегодня — «today»; без «12-22»."""
    import datetime as dt
    from zoneinfo import ZoneInfo
    from core.chat import facts
    _fixed_now(monkeypatch, facts)

    def at(d, h, m):
        return dt.datetime(2026, 12, d, h, m, tzinfo=ZoneInfo("Europe/Warsaw")).timestamp()
    eng, ch = make(tmp_path, extra={})
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "привет")])
    eng.db.add_message(OWNER, "out", "как доеду, скину фотку")
    eng.db.add_message(OWNER, "in", "а завтра скинешь ещё?")
    rows = eng.db.conn.execute("SELECT id FROM messages ORDER BY id").fetchall()
    eng.db.conn.execute("UPDATE messages SET ts=? WHERE id=?", (at(22, 18, 54), rows[0]["id"]))
    eng.db.conn.execute("UPDATE messages SET ts=? WHERE id=?", (at(23, 9, 30), rows[1]["id"]))
    out = facts.promises(c)
    assert any(l.startswith("yesterday (22 Dec) 18:54 you: «как доеду") for l in out), out
    assert any(l.startswith("today 09:30 them:") for l in out), out
    assert not any("12-22" in l for l in out)
