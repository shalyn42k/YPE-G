"""Нет обрубков во входе модели и в посте «мозга»: мем и описание фото — целиком до защитного предела
`chat.v2.noteItemChars`; в посте не режется ни одна строка. Тексты выдуманные."""
import time

import pytest
from types import SimpleNamespace

from app.engine import Ctx
from app.llm.base import ChatResult
from core.debug import thoughts
from tests.test_skills import OPEN, OWNER, GROUP, GUEST, make, msg, octx
from tests.test_thoughts_post import SAY, make_ctx, run


def _seed(eng, tmp_path, desc, joke=""):
    f = tmp_path / "m.jpg"
    f.write_bytes(b"x")
    eng.db.set("gallery", {"items": [{"id": "a", "kind": "me", "file": str(f), "description": desc}]})
    eng.db.conn.execute("INSERT INTO pics(file, ext, size, kind, status, is_meme, nsfw, description, text, joke, tags, caption, added) "
                        "VALUES (?, '.jpg', 1, 'photo', 'ok', 1, 0, ?, '', ?, '', '', 0)", (str(f), "кот " + desc, joke))
    return Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "x")])


def test_meme_and_photo_description_reach_the_input_whole(tmp_path):
    from core.chat.notes import on_topic_me, on_topic_meme
    eng, _ = make(tmp_path)
    c = _seed(eng, tmp_path, "кухня " + "очень длинное описание " * 12, joke="шутка " * 30)   # > 160 / > 80 / > 60
    me = on_topic_me(c, "ты на кухне?")
    meme = on_topic_meme(c, "у меня кот опять")
    assert len(me) > 80 and me.startswith("кухня") and not me.endswith("…")
    assert len(meme) > 160 and "очень длинное описание" in meme and ("шутка " * 30).strip() in meme and "…" not in meme


def test_signal_can_does_not_cut_the_meme(tmp_path):
    from core.chat import notes
    eng, _ = make(tmp_path)
    c = _seed(eng, tmp_path, "кухня " + "слово " * 80)
    meme = notes.on_topic_meme(c, "у меня кот опять")
    assert len(meme) > 400 and "слово " * 79 in meme


def test_beyond_the_guard_limit_is_cut_with_an_ellipsis(tmp_path):
    from core.chat.notes import on_topic_me, on_topic_meme
    eng, _ = make(tmp_path, extra={"chat": {"v2": {"noteItemChars": 100}}})
    c = _seed(eng, tmp_path, "кухня " + "я" * 500)
    me = on_topic_me(c, "ты на кухне?")
    assert len(me) == 101 and me.endswith("…")
    assert "…" in on_topic_meme(c, "у меня кот опять")
    eng2, _ = make(tmp_path / "d")
    assert eng2.cfg.get("chat.v2.noteItemChars", 2000) == 2000


async def test_journal_line_of_300_is_whole_in_the_post(tmp_path, monkeypatch):
    text = " ".join(f"слово{i}" for i in range(60))[:300]
    assert len(text) == 300
    js = '{"entries": [{"chat": %d, "text": "%s", "private": false}]}' % (GROUP, text)
    eng, _ = make(tmp_path, [ChatResult(js, [], "x:y")], extra=OPEN)
    eng.db.add_message(GROUP, "in", "го на шашлыки в субботу", sender_id=GUEST)
    eng.db.conn.execute("UPDATE messages SET ts=?", (time.time() - 300,))
    got = []
    monkeypatch.setattr(thoughts, "post", lambda ctx, t, *a, **k: got.append(t))
    from core.life import journal
    await journal.journal_tick(octx(eng))
    (line,) = [t for t in got if t.startswith("📓")]
    assert text in line and "…" not in line


@pytest.fixture
def sent(monkeypatch):
    got: list[tuple[str, str | None]] = []
    monkeypatch.setattr(thoughts, "post", lambda ctx, text, full=None, db=True, part="": got.append((text, full)))
    monkeypatch.setattr(thoughts, "_enabled", lambda ctx: True)
    monkeypatch.setattr(thoughts, "hm", lambda tz, ts=None: "12:00")
    return got


def _post(sent, report):
    run(report)
    return "\n".join(t for t, _ in sent)


def test_incoming_of_1000_is_whole_in_the_post_v1(sent):
    inc = ("ввод " * 250).strip()[:1000]
    out = _post(sent, {"incoming": inc, "sent": ["ok"], "usage": dict(SAY)})
    assert inc in out
    assert "📊" in out and out.startswith("━━")                       # the rest of the v1 post is as before


def test_other_post_lines_are_whole(sent):
    err, res = "ош " * 200, "рез " * 100
    rep = {"incoming": "hi", "sent": ["ok"], "usage": dict(SAY), "error": err.strip(),
           "steps": [{"kind": "tool", "name": "voice_send", "args": {"text": "г " * 100}, "result": res},
                     {"kind": "tool", "name": "web_x", "args": {"q": "ы" * 300}, "result": ""}]}
    out = _post(sent, rep)
    assert err.strip() in out and res.strip() in out and "г " * 99 in out and "ы" * 300 in out
    assert "…" not in out


def test_vision_line_and_reason_are_whole(sent):
    md = SimpleNamespace(kind="photo", meta={"description": "описание " * 60})
    assert thoughts.seen_lines([SimpleNamespace(media=[md])], make_ctx()) == ["👁 photo: " + "описание " * 60]
    ctx = make_ctx()
    ctx.service = "повод " * 150
    ctx.report = {"incoming": "x", "sent": ["ok"], "usage": dict(SAY)}
    thoughts.turn_report(ctx, ctx.report)
    assert ("повод " * 150).strip() in "\n".join(t for t, _ in sent)


import math

from core.chat.notes import item_chars


@pytest.mark.parametrize("v,want", [(0, 2000), (-5, 2000), ("abc", 2000), (True, 2000), (float("inf"), 2000),
                                    (float("-inf"), 2000), (math.nan, 2000), (None, 2000), (500, 500), (7.0, 7)])
def test_item_chars_bad_values_give_the_default(v, want):
    assert item_chars(SimpleNamespace(cfg=SimpleNamespace(get=lambda k, d=None: v))) == want


@pytest.mark.parametrize("raw,secret", [
    ("key sk-" + "or-v1-abcdef0123456789", "abcdef0123456789"),
    ("key sk-" + "ant-api03-ZZZZ1111yyyy", "ZZZZ1111yyyy"),
    ("sk-" + "proj1234567890abc", "proj1234567890abc"),
    ("t ghp_" + "a1B2" * 6, "a1B2a1B2"),
    ("t github_pat_" + "Ab9_" * 8, "Ab9_Ab9_"),
    ("Authorization: Bearer " + "eyJhbGciOi" + ".payload-1.sig_2", "eyJhbGciOi"),
    ("hook xox" + "b-1234567890-abcdefgh", "1234567890"),
    ("GET /x?token=Zq81hh2k&a=1", "Zq81hh2k"),
    ("api_key=Zq81hh2k", "Zq81hh2k"),
    ("password: hunter22", "hunter22"),
    ("secret=Zq81hh2k;", "Zq81hh2k"),
    ('{"token": "Zq81 hh2k"}', "Zq81"),
    ("{'api_key':'Zq81hh2k'}", "Zq81hh2k"),
    ("postgres://admin:" + "s3cr3t@db:5432/x", "s3cr3t"),
])
def test_secrets_are_masked(raw, secret):
    out = thoughts.mask(raw)
    assert secret not in out and "***" in out


def test_secret_in_post_is_masked_in_parts_and_in_the_event(sent):
    out = _post(sent, {"incoming": "hi", "sent": ["ok"], "usage": dict(SAY),
                       "steps": [{"kind": "tool", "name": "web", "args": {"url": "https://u:" + "pw@h/x"}, "result": "token=Zq81hh2k"}]})
    assert "Zq81hh2k" not in out and "pw@" not in out and "token=***" in out
    assert all("Zq81hh2k" not in (f or "") for _, f in sent)


@pytest.mark.parametrize("text", ["привет, как дела? ключ от квартиры у меня", "см. https://example.com/a/b?x=1#y",
                                  "the token was refreshed, a key part of the plan", "monkey: banana, sky-high hopes",
                                  "task sk-1 is done"])
def test_plain_text_is_not_masked(text):
    assert thoughts.mask(text) == text


def test_tool_result_of_30000_goes_in_five_parts_with_a_note(sent):
    run({"incoming": "hi", "sent": ["ok"], "usage": dict(SAY),
         "steps": [{"kind": "tool", "name": "web", "args": {}, "result": "слово " * 5000}]})
    assert len(sent) == 5 and "… ещё " in sent[-1][0] and " знаков" in sent[-1][0]
