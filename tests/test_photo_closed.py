"""The persona's photos go only to the owner's private chat; memes still go everywhere. All people are invented."""
import asyncio
import inspect
import json
import logging

import pytest

from app.channels.base import Channel
from app.channels.bot import BotChannel
from app.channels.console import ConsoleChannel
from app.channels.telegram import TelethonChannel
from app.config import Config
from app.engine import Ctx
from app.llm.base import ChatResult, ToolCall
from core.chat import forward, gallery, memes
from core.people import closeness
from tests.test_photogen import JPG, _pg
from tests.test_skills import GROUP, GUEST, OWNER, make, msg
from tests.test_turn2 import V2, thought

TRUSTED = 300
FOREIGN = [GUEST, GROUP]
CLOSED = "your own photos are not sent to this person"


# --- the lock in the channel --------------------------------------------------------------------------------------
class Sink:
    """Stands in for the Telethon client and the Bot API: records that something left."""

    def __init__(self):
        self.out = []

    async def send_file(self, chat_id, path, **kw):
        self.out.append(chat_id)
        return type("M", (), {"id": 1})()

    async def forward_messages(self, chat_id, msg_id, from_chat):
        self.out.append(chat_id)
        return type("M", (), {"id": 1})()

    async def upload(self, method, field, path, **kw):
        self.out.append(kw["chat_id"])
        return {"message_id": 1}

    async def __call__(self, method, **kw):
        self.out.append(kw["chat_id"])
        return {"ok": True, "result": {"message_id": 1}}


def channel(name):
    cfg = Config({"owner": {"id": OWNER}, "persona": {"name": "Аня"},
                  "people": {"guests": {str(GUEST): {}}, "groups": {str(GROUP): {}}}})
    sink = Sink()
    if name == "telegram":
        ch = TelethonChannel(cfg)
        ch.client = sink

        async def online():
            pass
        ch._online = online
    elif name == "bot":
        ch = BotChannel(cfg, api=sink)
    else:
        ch = ConsoleChannel(OWNER, out=open("/dev/null", "w"))
    sent = lambda: (sink.out if name != "console"
                    else [f[0] for f in ch.files] + [f[0] for f in getattr(ch, "forwards", [])])
    return ch, sent


CHANNELS = ["telegram", "bot", "console"]


@pytest.mark.parametrize("name", CHANNELS)
@pytest.mark.parametrize("chat", FOREIGN)
async def test_channel_refuses_photo_video_and_forward_to_foreign_chat(tmp_path, name, chat):
    ch, sent = channel(name)
    f = tmp_path / "p.jpg"
    f.write_bytes(JPG)
    for send in (lambda: ch.send_file(chat, str(f)), lambda: ch.send_file(chat, str(f), kind="video"),
                 lambda: ch.send_file(chat, str(f), what="pic"), lambda: ch.forward(chat, 5, -888),
                 lambda: ch.forward(chat, 5, -888, what="")):
        with pytest.raises(PermissionError):
            await send()
    assert sent() == []


@pytest.mark.parametrize("name", CHANNELS)
async def test_channel_lets_owner_and_memes_through(tmp_path, name):
    ch, sent = channel(name)
    f = tmp_path / "p.jpg"
    f.write_bytes(JPG)
    await ch.send_file(OWNER, str(f))
    await ch.send_file(OWNER, str(f), kind="video")
    await ch.forward(OWNER, 5, -888)
    for chat in FOREIGN:
        await ch.send_file(chat, str(f), what="meme")
        await ch.forward(chat, 5, -888, what="meme")
    assert sorted(sent()) == sorted([OWNER] * 3 + [GUEST, GUEST, GROUP, GROUP])


CHECKED = {"send_file", "forward"}                       # refuse a foreign chat unless what="meme" (tested above)
# may go anywhere or send nothing into a chat: text, statuses, stickers, gifs, voice, reads, account actions
ALLOWED = {"start", "stop", "send_text", "typing", "react", "mark_read", "is_typing", "send_sticker", "sticker_set",
           "sticker_image", "fetch_media", "join", "contacts", "block", "gif_search", "gif_send", "sticker_search",
           "send_voice", "recording", "action", "set_avatar", "warm_user", "online", "control", "dispatch",
           "to_incoming", "catch_up"}


@pytest.mark.parametrize("cls", [Channel, TelethonChannel, BotChannel, ConsoleChannel])
def test_every_async_channel_method_is_listed(cls):
    got = {n for n, f in inspect.getmembers(cls, inspect.iscoroutinefunction) if not n.startswith("_")}
    assert got - CHECKED - ALLOWED == set(), "a new channel method: check what= in it, or list it as allowed"
    assert CHECKED <= got
    for n in CHECKED:
        assert inspect.signature(getattr(cls, n)).parameters["what"].default == "photo"


# --- the tools ----------------------------------------------------------------------------------------------------
def shelf(tmp_path, eng):
    """A gallery of the persona (a photo, a flirt one, the owner's one) and a collection (a meme, a picture)."""
    d = tmp_path / "data" / "gallery"
    d.mkdir(parents=True, exist_ok=True)
    eng.cfg.data.setdefault("paths", {})["gallery"] = str(d)
    items = []
    for n, (gid, kind, extra) in enumerate((("g1", "me", {}), ("g2", "me", {"flirt": True}), ("g3", "other", {}))):
        f = d / f"{gid}.jpg"
        f.write_bytes(JPG + bytes(n))
        items.append({"id": gid, "file": str(f), "ext": ".jpg", "size": 1, "kind": kind,
                      "description": f"селфи {gid}", "lastSent": None, **extra})
    eng.db.set("gallery", {"items": items})
    return d


def pic(tmp_path, eng, pid, file=None, is_meme=1, source=-888, msg=None):    # from a group: a private one is not offered at all
    f = file or tmp_path / f"pic{pid}.jpg"
    if not file:
        f.write_bytes(JPG + bytes(pid))
    eng.db.conn.execute(
        "INSERT INTO pics(id, file, ext, size, kind, description, is_meme, nsfw, status, source_chat, source_msg, added, "
        "foreign_ok) VALUES (?,?,?,?,?,?,?,0,'ok',?,?,0,1)",
        (pid, str(f), ".jpg", 100 + pid, "photo", f"кот дедлайн {pid}", is_meme, source, msg))


def who(eng, chat, tier=None):
    sender = GUEST if chat < 0 else chat
    return Ctx(eng, chat, tier or eng.tier_of(chat), sender, [])


def out_of(ch):
    return ch.files, getattr(ch, "forwards", [])


@pytest.mark.parametrize("chat", FOREIGN)
@pytest.mark.parametrize("kw", [{"kind": "me"}, {"kind": "me", "id": "g1"}, {"kind": "me", "query": "селфи"},
                                {"kind": "other"}, {"kind": "pic"}, {"kind": "pic", "id": "2"}, {}, {"id": "g1"},
                                {"kind": "photo"}, {"list": True}, {"kind": "me", "list": True},
                                {"kind": "pic", "list": True}])
async def test_media_send_takes_only_memes_from_a_foreign_chat(tmp_path, chat, kw):
    eng, ch = make(tmp_path)
    shelf(tmp_path, eng)
    pic(tmp_path, eng, 2, is_meme=0)
    statuses = []

    async def act(chat_id, kind, seconds, stop=None):
        statuses.append(kind)
    eng.act = act
    ctx = who(eng, chat, "owner")                        # a background task: the owner's tier in another chat
    out = await gallery.media_send(ctx, **kw)
    assert "NOTHING was sent" in out and "селфи" not in out, out
    assert await gallery.send_media(ctx, fresh=True, **{k: v for k, v in kw.items()}) == out
    assert out_of(ch) == ([], []) and statuses == [] and not ctx.report.get("after_text")


@pytest.mark.parametrize("chat", [*FOREIGN, OWNER])
async def test_meme_is_forwarded_to_the_owner_only(tmp_path, chat):
    """A forward shows the group it came from and a person in it: a foreign chat gets the file and no name."""
    eng, ch = make(tmp_path, extra={"behavior": {"memes": {"forward": 1}}})
    shelf(tmp_path, eng)
    pic(tmp_path, eng, 1)
    pic(tmp_path, eng, 3, msg=42)
    assert (await gallery.media_send(who(eng, chat), kind="meme", id="1")).startswith("Sent (sent)")
    out = await gallery.media_send(who(eng, chat), kind="meme", id="3")
    if chat == OWNER:
        assert out.startswith("Sent (forwarded") and ch.forwards == [(chat, -888, 42)] and len(ch.files) == 1
    else:
        assert out.startswith("Sent (sent)") and out_of(ch)[1] == [] and [f[0] for f in ch.files] == [chat, chat]


@pytest.mark.parametrize("trick", ["picture", "in_gallery", "in_folders", "symlink", "listed_item"])
async def test_picture_and_gallery_file_do_not_pass_as_meme(tmp_path, trick):
    eng, ch = make(tmp_path, extra={"behavior": {"memes": {"forward": 1}}})
    d = shelf(tmp_path, eng)
    file, is_meme = None, 1
    if trick == "picture":
        is_meme = 0
    elif trick == "in_gallery":
        file = d / "g1.jpg"
    elif trick == "in_folders":                          # the folders of her photos, not indexed yet
        file = tmp_path / "data" / "галерея" / "всем" / "я.jpg"
        file.parent.mkdir(parents=True)
        file.write_bytes(JPG)
    elif trick == "symlink":
        file = d / "pics" / "link.jpg"
        file.parent.mkdir()
        file.symlink_to(d / "g1.jpg")
    else:                                                # an item of the gallery whose file lies elsewhere
        file = tmp_path / "outside.jpg"
        file.write_bytes(JPG)
        g = eng.db.get("gallery")
        g["items"].append({"id": "g9", "file": str(file), "ext": ".jpg", "size": 9, "kind": "me", "description": "я"})
        eng.db.set("gallery", g)
    pic(tmp_path, eng, 2, file=file, is_meme=is_meme, source=-888)
    for kw in ({"id": "2"}, {"query": "дедлайн"}):
        out = await gallery.media_send(who(eng, GUEST), kind="meme", **kw)
        assert "NOTHING was sent" in out, out
    await memes.send_pic(who(eng, GROUP), "", True, 2)   # the path of the follow-up by mention
    assert out_of(ch) == ([], [])


async def test_owner_still_gets_pictures_and_photos(tmp_path):
    eng, ch = make(tmp_path)
    shelf(tmp_path, eng)
    pic(tmp_path, eng, 2, is_meme=0)
    assert (await gallery.media_send(who(eng, OWNER), kind="pic", id="2")).startswith("Sent")
    assert (await gallery.media_send(who(eng, OWNER), kind="me", id="g1")).startswith("Sent")
    assert [f[0] for f in ch.files] == [OWNER, OWNER]


@pytest.mark.parametrize("chat", FOREIGN)
async def test_forwarding_tools_answer_honestly_in_a_foreign_chat(tmp_path, chat):
    eng, ch = make(tmp_path)
    eng.db.add_message(chat, "out", "старое сообщение про кота", tg_id=7)
    eng.db.add_message(TRUSTED, "in", "уснул в маршрутке", tg_id=77, sender_id=TRUSTED)
    ctx = who(eng, chat, "owner")
    assert "NOT forwarded" in await gallery.quote_myself(ctx, "старое сообщение", mode="forward")
    assert "NOT forwarded" in await forward.forward_from(ctx, "", "уснул в маршрутке", "смотри")
    assert out_of(ch) == ([], []) and ch.sent == []


async def test_sticker_gif_voice_are_not_touched(tmp_path):
    ch, _ = channel("console")
    for chat in FOREIGN:
        assert await ch.send_sticker(chat, "cats", 0) and await ch.gif_send(chat, "кот", 0)
        assert await ch.send_voice(chat, b"ogg")


@pytest.mark.parametrize("chat", FOREIGN)
async def test_photo_take_is_hidden_and_refused_before_the_generator(tmp_path, chat):
    eng, P, calls, sent = _pg(tmp_path, who=["owner", "guest", "group", "trusted"], background=True)
    for tier in (eng.tier_of(chat), "owner"):
        ctx = who(eng, chat, tier)
        out = await P.photo_take(ctx, "селфи", "всем")
        assert "NOTHING was" in out and "media_send" not in out, out
        assert not ctx.report.get("photogen_pending")
    await asyncio.sleep(0)
    assert calls == [] and sent == [] and not P.JOBS and P._today(ctx)["n"] == 0
    assert "photo_take" not in {t["name"] for t in eng._tools(who(eng, chat))}
    assert "photo_take" in {t["name"] for t in eng._tools(who(eng, OWNER))}


# --- the turn -----------------------------------------------------------------------------------------------------
def v2(tmp_path, script):
    eng, P, calls, sent = _pg(tmp_path, who=["owner", "guest", "group"])
    eng.cfg.data["chat"]["turn"] = "v2"
    eng.llm.script = list(script)
    return eng, calls, sent


def text_of(req):
    return req.system + "\n" + json.dumps(req.messages, ensure_ascii=False)


@pytest.mark.parametrize("chat", FOREIGN)
async def test_guest_asks_for_a_photo(tmp_path, chat):
    calls_of = [ToolCall("a", "photo_take", {"scene": "селфи"}), ToolCall("b", "media_send", {"kind": "me"})]
    eng, calls, sent = v2(tmp_path, [thought(form="photo", use="я дома"), ChatResult("", calls_of, "x:y"),
                                     ChatResult("неа", [], "x:y")])
    shelf(tmp_path, eng)
    statuses = []

    async def act(chat_id, kind, seconds, stop=None):
        statuses.append(kind)
        return True
    eng.act = act
    await eng.reply([msg(chat, "аня, скинь фото себя", sender=GUEST, mid=5, mentioned=True)])
    think, say = eng.llm.reqs[0], eng.llm.reqs[1]
    assert calls == [] and sent == [] and eng.channel.files == [] and "upload_photo" not in statuses
    assert [t for _, t in eng.channel.sent] == ["неа"]
    assert not {"media_send", "photo_take"} & {t["name"] for t in say.tools}
    assert json.loads(eng.db.events("thought")[0]["data"])["form"] == "text"
    assert text_of(think).lower().count(CLOSED) == 1 and text_of(say).lower().count(CLOSED) == 1
    assert "| photo |" not in think.system and "reply: text" in text_of(say) and "photo of yourself" not in text_of(say)


@pytest.mark.parametrize("turn", [{}, V2])
async def test_owner_hears_nothing_about_closed_photos(tmp_path, turn):
    script = [thought(form="photo"), ChatResult("держи", [], "x:y")] if turn else [ChatResult("держи", [], "x:y")]
    eng, ch = make(tmp_path, script, extra={**turn, "plugins": {"enabled": ["gallery"]}})
    await eng.reply([msg(OWNER, "покажись")])
    assert all(CLOSED not in text_of(r).lower() for r in eng.llm.reqs)
    if turn:
        assert "| photo |" in eng.llm.reqs[0].system
        assert json.loads(eng.db.events("thought")[0]["data"])["form"] == "photo"


async def test_old_turn_tells_a_guest_once(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("неа", [], "x:y")], extra={"plugins": {"enabled": ["gallery"]}})
    await eng.reply([msg(GUEST, "скинь фото")])
    assert text_of(eng.llm.reqs[0]).lower().count(CLOSED) == 1


@pytest.mark.parametrize("chat", FOREIGN)
def test_dice_note_offers_no_photo_of_herself_to_others(tmp_path, chat, monkeypatch):
    from core.chat import notes
    eng, _ = make(tmp_path, extra={"behavior": {"share": {"photo": 1.0, "voice": 0.0, "meme": 0.0}}})
    shelf(tmp_path, eng)
    ctx = Ctx(eng, chat, "trusted", GUEST, [msg(chat, "что на тебе надето сегодня, расскажи", sender=GUEST)])
    for yand, roll in ((False, 0.5), (True, 0.3)):
        monkeypatch.setattr(notes.random, "random", lambda: roll)
        ctx.report["flags"] = ["yandere"] if yand else []
        said = notes.dice(ctx, "") or ""
        assert "PHOTO OF YOURSELF" not in said and 'media_send kind "me"' not in said


# --- closeness set by hand ----------------------------------------------------------------------------------------
def near(tmp_path, people):
    eng, _ = make(tmp_path, extra={"people": people})
    return eng


def note(eng, chat, tier):
    return closeness.closeness_note(Ctx(eng, chat, tier, GUEST if chat < 0 else chat, []), "")


@pytest.mark.parametrize("group, chat", [("guests", GUEST), ("trusted", TRUSTED)])
def test_closeness_by_hand(tmp_path, group, chat):
    tier = group[:-1] if group == "guests" else group
    for n, name in enumerate(("stranger", "acquaintance", "pal", "friend")):
        eng = near(tmp_path / name, {group: {str(chat): {"name": "Коля", "closeness": name}}})
        assert closeness.step(Ctx(eng, chat, tier, chat, []), chat) == n
        assert f"How close you are: {name}." in note(eng, chat, tier)


def test_closeness_without_the_field_is_counted(tmp_path):
    eng = near(tmp_path, {"guests": {str(GUEST): {"name": "Петя"}}})
    assert "How close you are: stranger." in note(eng, GUEST, "guest")


@pytest.mark.parametrize("bad", ["frend", 3, ["friend"]])
def test_closeness_typo_is_counted_and_warns_once(tmp_path, caplog, bad):
    closeness._warn_unknown.cache_clear()
    eng = near(tmp_path, {"guests": {str(GUEST): {"name": "Петя", "closeness": bad}}})
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            assert "How close you are: stranger." in note(eng, GUEST, "guest")
    assert len([r for r in caplog.records if "closeness" in r.getMessage()]) == 1


def test_closeness_by_hand_only_in_a_private_chat_of_others(tmp_path):
    entry = {"name": "Коля", "closeness": "friend"}
    eng = near(tmp_path, {"groups": {str(GROUP): entry}, "guests": {str(GROUP): entry, str(OWNER): entry}})
    for chat in (GROUP, OWNER):
        assert closeness.step(Ctx(eng, chat, "guest", chat, []), chat) == 0
        assert note(eng, chat, "guest" if chat < 0 else "owner") is None
