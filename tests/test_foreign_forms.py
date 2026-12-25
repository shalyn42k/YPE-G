"""What a foreign chat can really get: voice and memes on request, only marked memes, no «here you go» without a file.
All people are invented."""
import json
import sqlite3
from pathlib import Path

import pytest

from app import db as D
from app import turn2
from app.engine import Ctx
from app.llm.base import ChatResult
from app.persona import Persona
from core.chat import memes
from tests.test_photo_closed import pic, text_of
from tests.test_skills import GROUP, GUEST, OWNER, make, msg, octx
from tests.test_turn2 import V2, thought

VOICE = {**V2, "voice": {"ttsUrl": "http://127.0.0.1:9/x"}}
ROOT = Path(__file__).resolve().parent.parent
say = lambda t: ChatResult(t, [], "x:y")
ABOUT = turn2.ABOUT_OWNER.format(name="Друг")
tail = lambda req: req.messages[-1]["content"].rstrip()
form = lambda eng: json.loads(eng.db.events("thought")[0]["data"])["form"]


def mark(eng, pid, ok):
    eng.db.conn.execute("UPDATE pics SET foreign_ok=? WHERE id=?", (ok, pid))


# --- the forms the thought is offered ------------------------------------------------------------------------------
async def test_guest_may_get_a_voice_or_a_meme_on_request(tmp_path):
    eng, _ = make(tmp_path, [thought(form="voice"), say("ок")], extra=VOICE)
    await eng.reply([msg(GUEST, "запиши голосовое")])
    think, said = eng.llm.reqs
    assert "ask for it themselves: sticker, gif, meme, voice)" in think.system and "photo/sticker" not in think.system
    assert form(eng) == "voice" and "voice_send" in {t["name"] for t in said.tools}
    assert turn2.TEXT_ONLY not in tail(said)


async def test_no_speech_server_no_voice(tmp_path):
    eng, _ = make(tmp_path, [thought(form="voice"), say("не сегодня")], extra=V2)
    await eng.reply([msg(GUEST, "запиши голосовое")])
    assert "themselves: sticker, gif, meme)" in eng.llm.reqs[0].system
    assert form(eng) == "text" and tail(eng.llm.reqs[1]).endswith(turn2.TEXT_ONLY)


@pytest.mark.parametrize("wish", ["voice", "meme"])
async def test_group_without_the_tool_gets_text_not_silence(tmp_path, wish):
    eng, ch = make(tmp_path, [thought(form=wish), say("не хочу")], extra=VOICE)      # people.open=false: tier group
    await eng.reply([msg(GROUP, "Аня запиши голосовое", sender=GUEST, mentioned=True)])
    assert "ask for it themselves: sticker, gif)" in eng.llm.reqs[0].system
    assert form(eng) == "text" and [t for _, t in ch.sent] == ["не хочу"]


async def test_text_only_is_the_last_line_and_not_for_the_owner(tmp_path):
    eng, _ = make(tmp_path, [thought(), say("ага")], extra=VOICE)
    await eng.reply([msg(GUEST, "как дела")])
    last = tail(eng.llm.reqs[1])
    assert last.endswith(turn2.TEXT_ONLY) and "[Messages: 1-2" in last
    eng, _ = make(tmp_path / "own", [thought(), say("ага")], extra=VOICE)
    await eng.reply([msg(OWNER, "как дела")])
    think, said = eng.llm.reqs
    assert turn2.THINK in think.system and turn2.TEXT_ONLY not in tail(said)


# --- memes ----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("chat", [GUEST, GROUP])
@pytest.mark.parametrize("ok", [None, 0])
async def test_unmarked_meme_stays_home(tmp_path, chat, ok):
    eng, ch = make(tmp_path)
    pic(tmp_path, eng, 1)
    mark(eng, 1, ok)
    c = Ctx(eng, chat, "guest", GUEST, [])
    for kw in ({"query": "дедлайн"}, {"query": "", "pid": 1}):
        assert "othing was sent" in (await memes.send_pic(c, kw["query"], True, kw.get("pid", 0))).replace("NOTHING", "nothing")
    assert memes.list_pics(c, True) == "Empty so far." and "дедлайн" not in memes.memes_truth(c, "мемы")
    assert "none" in memes.memes_truth(c, "мемы") and ch.files == []
    assert (await memes.send_pic(octx(eng), "дедлайн", True)).startswith("Sent")


@pytest.mark.parametrize("kind", ["video", "animation"])
async def test_moving_meme_is_closed_even_if_marked(tmp_path, kind):
    eng, ch = make(tmp_path)
    pic(tmp_path, eng, 1)
    eng.db.conn.execute("UPDATE pics SET kind=?", (kind,))
    await memes.send_pic(Ctx(eng, GUEST, "guest", GUEST, []), "дедлайн", True)
    assert ch.files == []


@pytest.mark.parametrize("chosen", ["text", "sticker", None, "meme"])
async def test_the_word_meme_sends_nothing_to_others(tmp_path, chosen):
    eng, ch = make(tmp_path)
    pic(tmp_path, eng, 1)
    report = {"sent": ["мемов не будет"], **({"thought": {"form": chosen}} if chosen else {})}
    c = Ctx(eng, GUEST, "guest", GUEST, [])
    c.report.update(report)
    await memes.meme_follow_through(c, report)
    assert ch.files == []
    await memes.meme_follow_through(octx(eng), {"sent": ["мем скину"]})
    assert len(ch.files) == 1


async def test_meme_not_found_by_words_or_id_gives_another_allowed_one(tmp_path):
    eng, ch = make(tmp_path)
    pic(tmp_path, eng, 1)
    pic(tmp_path, eng, 2)
    mark(eng, 2, 0)
    c = Ctx(eng, GUEST, "guest", GUEST, [])
    out = await memes.send_pic(c, "утконос балет", True, caption="вот утконос")
    assert out.startswith("Sent") and "not the one you looked for" in out and "дедлайн 1" in out
    assert "утконос" not in eng.db.conn.execute("SELECT text FROM messages ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert "NOTHING was sent" in await memes.send_pic(c, "", True, 2) and len(ch.files) == 1     # the only allowed one is gone
    assert "NOTHING was sent" in await memes.send_pic(octx(eng), "утконос балет", True)          # the owner: as before


async def test_refusal_in_a_whole_turn_sends_nothing(tmp_path):
    eng, ch = make(tmp_path, [thought(), say("мемов не будет")], extra=V2)
    pic(tmp_path, eng, 1)
    await eng.reply([msg(GUEST, "кинь мем")])
    assert ch.files == [] and "you SEND it" not in text_of(eng.llm.reqs[1])


@pytest.mark.parametrize("raw,ok", [("true", 1), ("false", 0), ('"true"', 0), ("1", 0), (None, 0)])
@pytest.mark.parametrize("nsfw", [False, True])
async def test_vision_marks_a_meme_for_anyone_only_when_sure(tmp_path, raw, ok, nsfw):
    extra = f', "for_anyone": {raw}' if raw else ""
    eng, _ = make(tmp_path, [say(f'{{"meme": true, "description": "кот", "nsfw": {str(nsfw).lower()}{extra}}}')])
    f = tmp_path / "a.jpg"
    f.write_bytes(b"\xff\xd8x")
    memes.add_pic(octx(eng), str(f))
    assert eng.db.conn.execute("SELECT foreign_ok FROM pics").fetchone()[0] is None
    await memes.describe_pics(octx(eng))
    assert eng.db.conn.execute("SELECT foreign_ok FROM pics").fetchone()[0] == (0 if nsfw else ok)


def test_migration_4_runs_and_the_previous_build_still_works(tmp_path, monkeypatch):
    """A statement without «;» would be skipped in silence, so the column itself is checked."""
    cols = lambda c: {r[1] for r in c.execute("PRAGMA table_info(pics)")}
    with monkeypatch.context() as m:
        m.setattr(D, "MIGRATIONS", D.MIGRATIONS[:3])
        D.DB(tmp_path / "m.db").close()
    assert "foreign_ok" not in cols(sqlite3.connect(tmp_path / "m.db"))
    new = D.DB(tmp_path / "m.db")
    assert "foreign_ok" in cols(new.conn) and new.conn.execute("PRAGMA user_version").fetchone()[0] == len(D.MIGRATIONS)
    new.close()
    monkeypatch.setattr(D, "MIGRATIONS", D.MIGRATIONS[:3])
    old = D.DB(tmp_path / "m.db")
    old.conn.execute("INSERT INTO pics(file, ext, size, kind, thumb, description, is_meme, caption, source_chat, source_msg, "
                     "added) VALUES ('a','.jpg',1,'photo',NULL,'',1,'',NULL,NULL,0)")       # the INSERT of add_pic
    assert old.conn.execute("SELECT foreign_ok FROM pics").fetchone()[0] is None


# --- the rule about the owner reaches both steps -------------------------------------------------------------------
@pytest.mark.parametrize("name,line", [("mai", "About him you can say only that"), ("max", "Спросили про вашу с ним связь")])
async def test_owner_rule_is_seen_by_both_steps_once(tmp_path, name, line):
    eng, _ = make(tmp_path, [thought(), say("дружим")], extra=V2)
    eng.persona = Persona(ROOT / "personas" / name)
    await eng.reply([msg(GUEST, "кем он работает")])
    assert [text_of(r).count(line) for r in eng.llm.reqs] == [1, 1]


def test_a_hidden_tool_is_not_offered(tmp_path):
    """llm.toolsOnDemand hides a tool until its word is heard; a channel may not have it at all."""
    eng, ch = make(tmp_path, extra={**VOICE, "llm": {"toolsOnDemand": {"голосов": ["voice_*"]}}})
    ask = lambda text: turn2.foreign_forms(eng, Ctx(eng, GUEST, "guest", GUEST, [msg(GUEST, text)]))
    assert "voice" not in ask("как дела") and "voice" in ask("запиши голосовое")
    ch.no_tools = ("sticker_send",)
    assert "sticker" not in ask("кинь стикер")


# --- «they ask about the owner» ------------------------------------------------------------------------------------
@pytest.mark.parametrize("chat", [GUEST, GROUP])
@pytest.mark.parametrize("asks", [True, False])
async def test_a_question_about_the_owner_ends_with_the_one_allowed_phrase(tmp_path, chat, asks):
    eng, _ = make(tmp_path, [thought(about_owner=asks), say("дружим")], extra=V2)
    await eng.reply([msg(chat, "Аня а где он живёт", sender=GUEST, mentioned=True)])
    think, said = eng.llm.reqs
    assert think.system.count('"about_owner": true/false — they ASK you about Друг') == 1
    assert tail(said).endswith(ABOUT) is asks and (ABOUT in tail(said)) is asks
    assert turn2.TEXT_ONLY in tail(said)
    assert json.loads(eng.db.events("thought")[0]["data"])["about_owner"] is asks


async def test_meme_not_allowed_by_id_gives_another(tmp_path):
    eng, ch = make(tmp_path)
    pic(tmp_path, eng, 1)
    pic(tmp_path, eng, 2)
    mark(eng, 2, 0)
    out = await memes.send_pic(Ctx(eng, GUEST, "guest", GUEST, []), "", True, 2)
    assert "not the one you looked for" in out and "дедлайн 1" in out and len(ch.files) == 1


async def test_the_owner_never_meets_this_label(tmp_path):
    eng, _ = make(tmp_path, [thought(about_owner=True), say("в кракове")], extra=V2)
    await eng.reply([msg(OWNER, "где я живу")])
    assert "about_owner" not in text_of(eng.llm.reqs[0]) and ABOUT not in tail(eng.llm.reqs[1])
    assert "about_owner" not in json.loads(eng.db.events("thought")[0]["data"])


async def test_a_service_turn_to_others_has_nobody_asking(tmp_path):
    eng, _ = make(tmp_path, [thought(about_owner=True), say("привет")], extra=V2)
    await eng.service_turn(GUEST, "напиши первой, если хочешь")
    assert len(eng.llm.reqs) == 2 and ABOUT not in tail(eng.llm.reqs[1])
