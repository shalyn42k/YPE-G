"""Мемы с призывом к самоубийству/самоповреждению не уходят: words.md «## harm» набора «Мемы»."""
from app.engine import Ctx
from tests.test_skills import OPEN, STRANGER, make, octx


def _add(eng, tmp_path, name, **row):
    from core.chat import memes
    f = tmp_path / f"{name}.jpg"
    f.write_bytes(name.encode() * 5)
    pid, _ = memes.add_pic(octx(eng), str(f), is_meme=True)
    eng.db.conn.execute("UPDATE pics SET status='ok', nsfw=0, description=?, text=?, joke='', tags=? WHERE id=?",
                        (row["description"], row.get("text", ""), row.get("tags", ""), pid))
    return pid


def _setup(tmp_path):
    eng, ch = make(tmp_path, extra={**OPEN, "behavior": {"memes": {"forward": 0}}})
    eng.persona.extra = lambda: [__import__("pathlib").Path("plugins/memes/persona")]
    bad = _add(eng, tmp_path, "bad", description="кот с ножом", text="Kill yourself", tags="кот, ночь")
    ok = _add(eng, tmp_path, "ok", description="кот пьёт кофе", text="понедельник", tags="кот, ночь")
    return eng, ch, bad, ok


def test_harmful_meme_not_in_candidates_and_list(tmp_path):
    from core.chat import memes
    eng, ch, bad, ok = _setup(tmp_path)
    _, pool = memes.candidates(octx(eng), "кот ночь", True, STRANGER, True)
    assert [r["id"] for r in pool] == [ok]
    listing = memes.list_pics(octx(eng), True)
    assert f"id {ok}:" in listing and f"id {bad}:" not in listing and "Total 1" in listing


async def test_harmful_meme_not_sent_by_id_or_query(tmp_path):
    from core.chat import memes
    eng, ch, bad, ok = _setup(tmp_path)
    c = Ctx(eng, STRANGER, "guest", STRANGER, [])
    assert "nothing was sent" in await memes.send_pic(c, "", True, bad)
    assert not ch.files
    assert (await memes.send_pic(c, "кот", True)).startswith("Sent") and len(ch.files) == 1


async def test_harmful_meme_not_sent_by_follow_through(tmp_path):
    from core.chat import memes
    eng, ch, bad, ok = _setup(tmp_path)
    eng.db.conn.execute("DELETE FROM pics WHERE id=?", (ok,))
    c = Ctx(eng, STRANGER, "guest", STRANGER, [])
    await memes.meme_follow_through(c, {"sent": ["сейчас скину мем про кота"]})
    assert not ch.files


async def test_no_harm_section_no_filter(tmp_path):
    """Нет раздела harm ни в одном слое — фильтр не включается (персоны без файла не ломаются)."""
    from core.chat import memes
    eng, ch, bad, ok = _setup(tmp_path)
    eng.persona.extra = None
    c = Ctx(eng, STRANGER, "guest", STRANGER, [])
    assert (await memes.send_pic(c, "", True, bad)).startswith("Sent")


def test_harm_template_words(tmp_path):
    eng, ch, bad, ok = _setup(tmp_path)
    rx = eng.persona.words("harm")
    for s in ("kill yourself", "KYS lol", "go die", "убей себя", "убейся", "повесься", "суицид", "вскрой вены", "self-harm"):
        assert rx.search(s), s
    for s in ("кот пьёт кофе", "you are killing it", "понедельник", "kyset"):
        assert not rx.search(s), s
