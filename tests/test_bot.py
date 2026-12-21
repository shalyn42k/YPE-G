"""Режим чат-бота и пульт: поддельный сервер Bot API (aiohttp) + движок с фейковой моделью."""
import asyncio
import json
import time
import zipfile

import pytest
from aiohttp import web

from app.channels.bot import BotChannel
from app.channels.botapi import Api
from app.config import Config
from app.db import DB
from app.engine import Engine
from app.llm.base import ChatResult
from app.persona import Persona
from app.skills import discover
from tests.test_engine import ScriptLLM

OWNER, GUEST, BOT_ID = 100, 200, 999
TOKEN = "T0K"


class FakeTG:
    """Минимальный Bot API: пишет все вызовы, отдаёт файлы из self.files."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.files: dict[str, bytes] = {}
        self.mid = 1000
        self.sets = {"cats": {"name": "cats", "title": "Коты", "stickers": [
            {"file_id": "s0", "file_unique_id": "u0", "emoji": "😺"}, {"file_id": "s1", "file_unique_id": "u1", "emoji": "😿"}]}}

    def of(self, method):
        return [p for m, p in self.calls if m == method]

    async def method(self, req):
        name = req.match_info["m"]
        if req.content_type == "application/json":
            p = await req.json()
        else:
            p = {k: (v if isinstance(v, str) else "<file>") for k, v in (await req.post()).items()}
        self.calls.append((name, p))
        res: object = True
        if name == "getMe":
            res = {"id": BOT_ID, "is_bot": True, "username": "anya_bot", "first_name": "Аня"}
        elif name == "getWebhookInfo":
            res = {"url": ""}
        elif name == "getUpdates":
            await asyncio.sleep(0.05)
            off = p.get("offset") or 0
            res = [u for u in getattr(self, "queue", []) if u["update_id"] >= off]
        elif name == "getFile":
            res = {"file_id": p["file_id"], "file_path": f"f/{p['file_id']}", "file_size": len(self.files.get(p["file_id"], b""))}
        elif name == "getStickerSet":
            res = self.sets[p["name"]]
        elif name.startswith(("send", "forward")):
            self.mid += 1
            res = {"message_id": self.mid}
        return web.json_response({"ok": True, "result": res})

    async def file(self, req):
        return web.Response(body=self.files.get(req.match_info["p"].split("/")[-1], b""))


@pytest.fixture
async def tg():
    f = FakeTG()
    app = web.Application(client_max_size=50 * 1024 * 1024)
    app.router.add_post(f"/bot{TOKEN}/{{m}}", f.method)
    app.router.add_get(f"/file/bot{TOKEN}/{{p:.*}}", f.file)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    f.base = f"http://127.0.0.1:{port}"
    f.apis = []
    yield f
    for a in f.apis:
        await a.close()
    await runner.cleanup()


def make(tmp_path, tg, script=(), open_=False):
    persona = tmp_path / "persona"
    (persona / "memory").mkdir(parents=True)
    (persona / "SOUL.md").write_text("Ты Аня.")
    cfg = Config({"owner": {"id": OWNER, "name": "Друг"}, "persona": {"dir": str(persona), "name": "Аня"},
                  "people": {"guests": {str(GUEST): {"name": "Петя"}}, "open": open_},
                  "paths": {"data": str(tmp_path / "data")}, "telegram": {"mode": "bot"},
                  "chat": {"debounceSec": 0, "humanDelay": False}})
    db = DB(tmp_path / "e.db")
    ch = BotChannel(cfg, state=db, api=Api(TOKEN, tg.base))
    tg.apis.append(ch.api)
    reg = discover("core", [])
    from app.plugins import install
    install(cfg, reg)
    eng = Engine(cfg, db, ScriptLLM(list(script)), Persona(persona), reg, ch)
    return eng, ch


def upd(text="", sender=OWNER, chat=None, mid=1, **extra):
    chat = chat if chat is not None else sender
    m = {"message_id": mid, "date": int(time.time()) - 1, "text": text, "from": {"id": sender, "first_name": "Макс"},
         "chat": {"id": chat, "type": "private" if chat > 0 else "supergroup", "title": "чат"}, **extra}
    return {"update_id": mid, "message": m}


async def settle(eng, n=40):
    for _ in range(n):
        await asyncio.sleep(0.05)
        if not eng._pending and not any(not t.done() for t in eng._timers.values()):
            break
    await asyncio.sleep(0.05)


async def test_bot_text_turn(tmp_path, tg):
    eng, ch = make(tmp_path, tg, [ChatResult("привет\n\nну норм", [], "x:y")])
    ch.me = {"id": BOT_ID, "username": "anya_bot"}
    ch._on = eng.on_message
    await ch.dispatch(upd("хай"))
    await settle(eng)
    sent = [p["text"] for p in tg.of("sendMessage")]
    assert sent == ["привет", "ну норм"]
    await ch.typing(OWNER)
    assert tg.of("sendChatAction")[-1]["action"] == "typing"               # «печатает»
    tools = [t["name"] for t in eng.llm.reqs[0].tools]
    assert "gif_send" not in tools and "sticker_send" in tools             # чего у ботов нет — модели не показываем


async def test_bot_ignores_strangers_and_bots(tmp_path, tg):
    eng, ch = make(tmp_path, tg)
    ch._on = eng.on_message
    await ch.dispatch(upd("эй", sender=555))
    m = upd("я бот", sender=GUEST)
    m["message"]["from"]["is_bot"] = True
    await ch.dispatch(m)
    await settle(eng)
    assert eng.db.conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0


async def test_bot_logs_private_stranger_not_group(tmp_path, tg, caplog):
    eng, ch = make(tmp_path, tg)
    ch._on = eng.on_message
    with caplog.at_level("INFO", logger="channel"):
        await ch.dispatch(upd("эй", sender=555))
        await ch.dispatch(upd("эй ещё", sender=555, mid=2))
        await ch.dispatch(upd("в группе", sender=556, chat=-100, mid=3))
        await ch.dispatch(upd("свой", sender=GUEST, mid=4))
    await settle(eng)
    # every record: the message and the text of an exception, never the traceback lines ("line 556" is not an id)
    text = "\n".join(r.getMessage() + ("\n" + str(r.exc_info[1]) if r.exc_info and r.exc_info[1] else "") for r in caplog.records)
    assert text.count("555") == 1 and "556" not in text and str(GUEST) not in text
    assert "people" in text


async def test_bot_media_sticker_and_group_mention(tmp_path, tg):
    eng, ch = make(tmp_path, tg)
    ch.me = {"id": BOT_ID, "username": "anya_bot"}
    tg.files["s1"] = b"webp"
    tg.files["ph"] = b"jpg"
    inc = await ch.to_incoming(upd(sticker={"file_id": "s1", "file_unique_id": "u1", "emoji": "😿", "set_name": "cats"})["message"])
    assert inc.media[0].kind == "sticker" and inc.media[0].meta["pack"] == "cats" and inc.media[0].meta["index"] == 1
    assert open(inc.media[0].path, "rb").read() == b"webp"
    inc = await ch.to_incoming(upd(caption="глянь", photo=[{"file_id": "x"}, {"file_id": "ph"}], text=None)["message"])
    assert inc.text == "глянь" and inc.media[0].kind == "photo"
    assert await ch.fetch_media(OWNER, 1) != (None, None)                 # медиа видно — можно докачать
    g = await ch.to_incoming(upd("@anya_bot ты тут?", sender=GUEST, chat=-5)["message"])
    assert g.is_group and g.mentioned and g.text == "ты тут?"
    g = await ch.to_incoming(upd("ну", sender=GUEST, chat=-5, reply_to_message={"message_id": 3, "from": {"id": BOT_ID}})["message"])
    assert g.mentioned and g.reply_to == 3
    g = await ch.to_incoming(upd("просто так", sender=GUEST, chat=-5)["message"])
    assert not g.mentioned


async def test_bot_send_paths(tmp_path, tg):
    eng, ch = make(tmp_path, tg)
    assert await ch.send_text(OWNER, "x", reply_to=7)
    assert tg.of("sendMessage")[-1]["reply_parameters"]["message_id"] == 7
    assert await ch.send_sticker(OWNER, "cats", 0)
    assert tg.of("sendSticker")[-1]["sticker"] == "s0"
    f = tmp_path / "p.jpg"
    f.write_bytes(b"jpg")
    assert await ch.send_file(OWNER, str(f), "photo", caption="я")
    assert tg.of("sendPhoto")[-1]["caption"] == "я"
    assert await ch.send_voice(OWNER, b"ogg")
    with pytest.raises(PermissionError):
        await ch.send_text(777, "чужому нельзя")
    await ch.block(GUEST)
    ch._on = eng.on_message
    await ch.dispatch(upd("привет", sender=GUEST))
    await settle(eng)
    assert eng.db.conn.execute("SELECT COUNT(*) FROM messages WHERE chat_id=?", (GUEST,)).fetchone()[0] == 0


async def test_bot_owner_menu_in_chat(tmp_path, tg):
    eng, ch = make(tmp_path, tg)
    ch._on = eng.on_message
    await ch.dispatch(upd("/menu"))
    m = tg.of("sendMessage")[-1]
    assert "<pre>" in m["text"] and m["reply_markup"]["inline_keyboard"]
    assert tg.of("deleteMessage")
    await ch.dispatch({"update_id": 9, "callback_query": {"id": "q", "from": {"id": OWNER}, "data": "s:a:1",
                                                          "message": {"chat": {"id": OWNER}, "message_id": 5}}})
    assert eng.cfg.get("behavior.sleep.allowedHours") == [23, 5]
    assert tg.of("editMessageText") and tg.of("answerCallbackQuery")
    # чужой жмёт кнопки — ничего не меняется
    await ch.dispatch({"update_id": 10, "callback_query": {"id": "q2", "from": {"id": GUEST}, "data": "s:a:1",
                                                           "message": {"chat": {"id": GUEST}, "message_id": 6}}})
    assert eng.cfg.get("behavior.sleep.allowedHours") == [23, 5]
    assert eng.db.conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0   # меню не попало в разговор


async def test_bot_stranger_start_gets_hello(tmp_path, tg):
    eng, ch = make(tmp_path, tg, [ChatResult("о, привет. ты кто", [], "x:y")], open_=True)
    ch._on = eng.on_message
    await ch.dispatch(upd("/start", sender=4242))
    await settle(eng)
    await asyncio.sleep(0.2)
    assert [p["text"] for p in tg.of("sendMessage")] == ["о, привет. ты кто"]
    assert "for the first time" in eng.llm.reqs[0].messages[-1]["content"]


def export(n=900):
    msgs = []
    for i in range(n):
        who = "Аня" if i % 2 else "Макс"
        msgs.append({"id": i, "type": "message", "date_unixtime": str(1_700_000_000 + i * 30), "from": who,
                     "text": "блин ну да" if who == "Аня" else "ты где"})
    return json.dumps({"name": "Аня", "messages": msgs}).encode()


class FakeBuildLLM(ScriptLLM):
    def __init__(self):
        super().__init__([])

    async def chat(self, req, role="chat", prefer=None):
        s = req.system
        if s.startswith("Ниже кусок"):
            assert "about_owner" in s and "Макс" in s
            t = json.dumps({"facts": [{"topic": "еда", "text": "любит роллы", "quote": "роллы", "when": "2023-11"}],
                            "examples": [{"situation": "подкол", "context": "ты где", "reply": "в звёздах"}],
                            "about_owner": ["Макс — друг, вместе играют в майн"]})
        elif s.startswith("Ниже факты"):
            t = '{"keys": ["ролл", "еда"], "body": "- любит роллы"}'
        elif s.startswith("Ниже её"):
            t = '{"picked": [{"context": "ты где", "reply": "в звёздах"}]}'
        elif s.startswith("Напиши STYLE"):
            t = "# STYLE\n" + "\n".join(f"- пример {i}" for i in range(30)) + "\n" + "x" * 500
        elif s.startswith("Напиши USER"):
            t = "# Макс\n- друг, вместе играете в майн"
        else:
            t = "# SOUL\n" + "ты ехидная\n" * 40 + "===\nИмя: Аня\n===\nехидная"
        return ChatResult(t, [], "x:y")


async def test_panel_build_flow(tmp_path, tg):
    eng, ch = make(tmp_path, tg)
    eng.llm = FakeBuildLLM()
    (tmp_path / "persona" / "STYLE.md").write_text("старый стиль")
    ch._on = eng.on_message
    from core.debug import panel_build as PB

    def press(data, mid=50):
        return ch.dispatch({"update_id": 1, "callback_query": {"id": "q", "from": {"id": OWNER}, "data": data,
                                                               "message": {"chat": {"id": OWNER}, "message_id": mid}}})
    await press("build")
    assert PB.st(eng_ctx(eng))["step"] == "await_file"
    # архив с result.json (как пришлёт человек, у кого экспорт больше 20 МБ)
    z = tmp_path / "e.zip"
    with zipfile.ZipFile(z, "w") as zz:
        zz.writestr("ChatExport/result.json", export())
    tg.files["doc1"] = z.read_bytes()
    await ch.dispatch(upd(document={"file_id": "doc1", "file_name": "chat.zip", "file_size": len(tg.files["doc1"])}))
    s = PB.st(eng_ctx(eng))
    assert s["step"] == "who" and [n for n, _ in s["speakers"]] == ["Макс", "Аня"] or [n for n, _ in s["speakers"]] == ["Аня", "Макс"]
    who = [n for n, _ in s["speakers"]].index("Аня")
    await press(f"b:who:{who}")
    await press("b:g:f")
    await press(f"b:own:{1 - who}")
    s = PB.st(eng_ctx(eng))
    assert s["step"] == "ready" and s["owner"] == "Макс" and s["chunks"] >= 1
    await press("b:run")
    for _ in range(100):
        await asyncio.sleep(0.05)
        if PB.st(eng_ctx(eng))["step"] != "running":
            break
    s = PB.st(eng_ctx(eng))
    assert s["step"] == "done", s.get("error")
    assert "USER.md" in s["result"]["files"] and "факты/еда.md" in s["result"]["files"]
    await press("b:files")
    assert len(tg.of("sendDocument")) >= 5
    await press("b:apply")
    assert PB.st(eng_ctx(eng))["step"] == "apply?"
    await press("b:apply!")
    p = tmp_path / "persona"                    # paths.state не задан → рабочая папка = папка персоны → на месте
    assert "ехидная" in (p / "SOUL.md").read_text() and "майн" in (p / "USER.md").read_text()
    assert not (tmp_path / "data" / "personas").exists()
    baks = list((tmp_path / "data" / "backups").glob("persona-*/STYLE.md"))
    assert baks and baks[0].read_text() == "старый стиль"                   # старое — в бэкапе
    assert eng.cfg.get("builder.stats").endswith("stats.json")
    await press("b:drop")
    assert PB.st(eng_ctx(eng)) == {}


def eng_ctx(eng):
    from app.engine import Ctx
    return Ctx(eng, OWNER, "owner", OWNER, [])


async def test_panel_build_rejects_junk(tmp_path, tg):
    eng, ch = make(tmp_path, tg)
    ch._on = eng.on_message
    from core.debug import panel_build as PB
    await ch.dispatch({"update_id": 1, "callback_query": {"id": "q", "from": {"id": OWNER}, "data": "build",
                                                          "message": {"chat": {"id": OWNER}, "message_id": 1}}})
    tg.files["bad"] = b"not json"
    await ch.dispatch(upd(document={"file_id": "bad", "file_name": "result.json", "file_size": 8}))
    assert "Couldn't read" in tg.of("sendMessage")[-1]["text"]
    await ch.dispatch(upd(document={"file_id": "big", "file_name": "result.json", "file_size": 30 * 1024 * 1024}, mid=2))
    assert "20 MB" in tg.of("sendMessage")[-1]["text"]
    assert PB.st(eng_ctx(eng)).get("step") == "await_file"


def test_zip_slip_safe(tmp_path):
    from core.debug.panel_build import unpack
    z = tmp_path / "x.zip"
    with zipfile.ZipFile(z, "w") as zz:
        zz.writestr("../../evil/result.json", "{}")
    out = unpack(z, tmp_path / "d")
    assert out == tmp_path / "d" / "export" / "result.json" and not (tmp_path / "evil").exists()


async def test_bot_start_poll_and_offset(tmp_path, tg):
    eng, ch = make(tmp_path, tg, [ChatResult("ага", [], "x:y")])
    tg.queue = [upd("ку", mid=41)]
    await ch.start(eng.on_message)
    for _ in range(60):
        await asyncio.sleep(0.05)
        if tg.of("sendMessage"):
            break
    await ch.stop()
    assert [p["text"] for p in tg.of("sendMessage")] == ["ага"]
    assert eng.db.get("bot:offset") == 42                                   # после рестарта не перечитает
    assert any(c.get("scope", {}).get("chat_id") == OWNER for c in tg.of("setMyCommands"))   # владельцу — /menu


def _html(n: int) -> str:
    rows = "".join(
        f'<div class="message default clearfix" id="message{i}"><div class="body">'
        f'<div class="pull_right date details" title="01.12.2026 12:{i % 60:02d}:00 UTC+03:00">12:00</div>'
        f'<div class="from_name">{"Аня" if i % 2 else "Макс"}</div><div class="text">привет {i}</div></div></div>'
        for i in range(1, n + 1))
    return f"<html><body>{rows}</body></html>"


def test_html_export_accepted(tmp_path):
    """Telegram Desktop по умолчанию даёт HTML: один messages.html или .zip со всей папкой (с медиа)."""
    from core.debug.panel_build import load_export, unpack
    one = tmp_path / "messages.html"
    one.write_text(_html(60), encoding="utf-8")
    out = unpack(one, tmp_path / "a")
    msgs, sp = load_export(out)
    assert out == tmp_path / "a" / "export" and len(msgs) == 60 and {n for n, _ in sp} == {"Аня", "Макс"}
    z = tmp_path / "e.zip"
    with zipfile.ZipFile(z, "w") as zz:
        zz.writestr("ChatExport_2026-12-02/messages.html", _html(30))
        zz.writestr("ChatExport_2026-12-02/messages2.html", _html(30))
        zz.writestr("ChatExport_2026-12-02/photos/p.jpg", b"x")
    out = unpack(z, tmp_path / "b")
    assert sorted(p.name for p in out.iterdir()) == ["messages.html", "messages2.html"]
