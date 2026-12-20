"""Новое фото: сцена → промпт по фото.md персоны → генератор → галерея (папка = доступ) → отправка обычным путём."""
import json
from pathlib import Path
import re
import sys

from app.engine import Ctx
from tests.test_skills import GUEST, GROUP, OWNER, make, msg

JPG = b"\xff\xd8\xff\xe0" + b"0" * 64
PHOTO_MD = """# Фото
## стиль
A real amateur iPhone photo at night with the flash on.
## правила
- кадр, который она правда может снять сама
## образцы
<!-- комментарий -->
- только мне/ref.jpg
- нет такого.jpg
"""


def _pg(tmp_path, **over):
    over = {"background": False, "attempts": 1, "levels": ["plain", "sexy", "nude"], "afterChance": 0, "afterSec": 0,
            **over}
    eng, ch = make(tmp_path, extra={"plugins": {"enabled": ["photogen", "gallery"], "photogen": over}})
    (tmp_path / "persona" / "фото.md").write_text(PHOTO_MD)
    ref = tmp_path / "data" / "галерея" / "только мне" / "ref.jpg"
    ref.parent.mkdir(parents=True, exist_ok=True)
    ref.write_bytes(JPG)
    mod = sys.modules[next(m for m in sys.modules if m.endswith("photogen.photogen"))]
    calls, sent = [], []

    def gen(c, prompt, refs, image=None, chain=None):
        calls.append((prompt, [p.name for p in refs]) if image is None else ("edit", prompt, image, chain))
        return JPG, 0.08, "x-ai/test"
    mod.generate = gen
    mod.flirt_open = lambda ctx: over.get("_flirt", True)
    mod.alive = lambda b: True

    async def look(ctx, images, question, **kw):
        return '{"ok": true, "why": "fine"}'
    mod.look = look

    async def ask(ctx, system, user, **kw):
        calls.append(("ask", system, user))
        return json.dumps({"edit": "remove the hoodie, keep everything else", "prompt": "A real amateur iPhone photo at night with the flash on. Mirror selfie in her room, "
                                     "grey hoodie", "description": "mirror selfie in my room, grey hoodie / селфи в худи",
                           "name": "селфи в худи у зеркала"})
    mod.ask = ask

    async def send_file(chat_id, path, kind="photo", caption=None, **kw):
        sent.append((chat_id, path))
        return 1
    ch.send_file = send_file
    return eng, mod, calls, sent


async def test_owner_photo_goes_to_gallery_and_chat(tmp_path):
    eng, P, calls, sent = _pg(tmp_path)
    me = Ctx(eng, OWNER, "owner", OWNER, [])
    pings = []

    async def online():
        pings.append(1)
    eng.channel.online = online
    out = await P.photo_take(me, "селфи в зеркале в сером худи", "только мне")
    assert pings                                                                      # пока снимает фото — в сети
    assert "Sent" in out, out
    prompt, refs = calls[-1]
    assert prompt.startswith("A real amateur iPhone photo") and refs == ["ref.jpg"]       # образцы из фото.md, нет — пропущен
    system = next(c for c in calls if c[0] == "ask")[1]
    assert "кадр, который она правда может снять сама" in system and "комментарий" not in system
    assert "Asia/Karachi" in system                                                   # местное время персоны — для света
    f = tmp_path / "data" / "галерея" / "только мне" / "селфи в худи у зеркала.jpg"
    assert f.read_bytes() == JPG and "селфи в худи" in f.with_suffix(".md").read_text()
    item = next(i for i in eng.db.get("gallery")["items"] if i["file"].endswith("селфи в худи у зеркала.jpg"))
    assert item["private"] and not item["flirt"] and item["lastSent"]
    assert sent and sent[0][0] == OWNER
    assert P._today(me)["n"] == 1 and P._today(me)["cost"] == 0.08
    me.report.clear()                                   # следующий ответ
    await P.photo_take(me, "ещё раз то же", "только мне")
    assert (tmp_path / "data" / "галерея" / "только мне" / "селфи в худи у зеркала 2.jpg").exists()   # не перезаписано


async def test_who_can_and_folder_for_others(tmp_path):
    eng, P, calls, sent = _pg(tmp_path)
    guest = Ctx(eng, GUEST, "guest", GUEST, [])
    assert "cannot take" in await P.photo_take(guest, "селфи", "всем")                       # по умолчанию — только владелец
    assert not calls
    eng2, P2, calls2, sent2 = _pg(tmp_path / "b", who=["owner", "guest"])
    guest2 = Ctx(eng2, GUEST, "guest", GUEST, [])
    out = await P2.photo_take(guest2, "селфи в кафе", "флирт")                          # чужому — только «всем»
    assert "Sent" in out and (tmp_path / "b" / "data" / "галерея" / "всем" / "селфи в худи у зеркала.jpg").exists()
    group = Ctx(eng2, GROUP, "guest", GUEST, [])
    assert "cannot take" in await P2.photo_take(group, "селфи", "всем")                      # группы — только если "group"


async def test_refused_and_daily_cap(tmp_path):
    eng, P, calls, sent = _pg(tmp_path, maxPerDay=1)
    me = Ctx(eng, OWNER, "owner", OWNER, [])

    def refuse(c, prompt, refs, **kw):
        raise P.Refused("moderation")
    real, P.generate = P.generate, refuse
    out = await P.photo_take(me, "селфи", "флирт")
    assert "NOTHING was sent" in out and not sent and P._today(me)["n"] == 0
    P.generate = real
    await P.photo_take(me, "селфи", "всем")
    me.report.clear()
    assert "Enough photos" in await P.photo_take(me, "ещё", "всем")


def test_backends_fall_through(monkeypatch):
    from plugins.photogen import photogen as P

    def bad(b, prompt, ref):
        raise P.Refused("content-moderated")
    monkeypatch.setitem(P.BACKENDS, "openrouter", bad)
    monkeypatch.setitem(P.BACKENDS, "http", lambda b, prompt, ref: (JPG, 0.0))
    img, cost, model = P.generate({"backends": [{"type": "openrouter"}, {"type": "http", "url": "http://pc/gen"}]}, "p", [])
    assert img == JPG and model == "http://pc/gen"
    monkeypatch.setitem(P.BACKENDS, "http", bad)
    try:
        P.generate({"backends": [{"type": "openrouter"}, {"type": "http", "url": "u"}]}, "p", [])
        raise AssertionError
    except P.Refused as e:
        assert "openrouter" in str(e) and "http" in str(e)
    assert P.section(PHOTO_MD, "стиль").startswith("A real") and P.section(PHOTO_MD, "нет") == ""


def test_http_backend_skips_fast_when_server_is_down():
    import time
    from plugins.photogen import photogen as P
    t = time.time()
    try:
        P.http({"type": "http", "url": "http://127.0.0.1:9/gen"}, "p", [])
        raise AssertionError
    except P.Refused as e:
        assert "не отвечает" in str(e)
    assert time.time() - t < 5


async def test_explicit_is_two_steps_and_owner_flirt_only(tmp_path):
    edit = [{"type": "http", "url": "http://pc/gen"}]
    eng, P, calls, sent = _pg(tmp_path, explicit={"edit": edit}, who=["owner", "guest"])
    me = Ctx(eng, OWNER, "owner", OWNER, [])
    assert "NOTHING" in await P.photo_take(me, "в худи", "только мне", explicit=True)    # не «флирт» — нет
    guest = Ctx(eng, GUEST, "guest", GUEST, [])
    assert "NOTHING" in await P.photo_take(guest, "в худи", "флирт", explicit=True)      # чужому — никогда
    assert not calls
    await P.photo_take(me, "в худи на кровати", "флирт", explicit=True)
    system = next(c for c in calls if c[0] == "ask")[1]
    assert "DRESSED" in system and '"edit"' in system and "after the edit" in system
    assert calls[-2][0].startswith("A real amateur")                                  # шаг 1: одетая версия
    assert calls[-1] == ("edit", "remove the hoodie, keep everything else", JPG, edit)  # шаг 2: правка готового кадра
    assert (tmp_path / "data" / "галерея" / "флирт" / "селфи в худи у зеркала.jpg").exists()
    eng2, P2, calls2, _ = _pg(tmp_path / "b")                                          # не настроено — нет
    me2 = Ctx(eng2, OWNER, "owner", OWNER, [])
    assert "NOTHING" in await P2.photo_take(me2, "в худи", "флирт", explicit=True) and not calls2


async def test_explicit_from_her_own_gallery_photo(tmp_path):
    edit = [{"type": "http", "url": "http://pc/gen"}]
    eng, P, calls, sent = _pg(tmp_path, explicit={"edit": edit})
    me = Ctx(eng, OWNER, "owner", OWNER, [])
    from app.sdk import gallery_add
    gid = gallery_add(me, JPG + b"1", "флирт", "в худи", "in my hoodie / в худи")
    g = eng.db.get("gallery")
    g["items"].append({"id": "his", "file": str(tmp_path / "x.jpg"), "kind": "other", "description": "его"})
    eng.db.set("gallery", g)
    (tmp_path / "x.jpg").write_bytes(JPG)
    assert "NOTHING" in await P.photo_take(me, "раздеть", "флирт", explicit=True, base="his")   # фото владельца — никогда
    assert "NOTHING" in await P.photo_take(me, "раздеть", "флирт", base=gid)                  # без explicit — нет
    assert not [c for c in calls if c[0] != "ask"]
    await P.photo_take(me, "снять худи", "флирт", explicit=True, base=gid)
    assert calls[-1] == ("edit", "remove the hoodie, keep everything else", JPG + b"1", edit)   # сразу правка, без шага 1
    assert sum(1 for c in calls if c[0] != "ask") == 1
    assert "the shot already exists: in my hoodie" in next(c for c in calls if c[0] == "ask")[2]


async def test_flirt_photo_not_taken_when_not_flirting(tmp_path):
    eng, P, calls, sent = _pg(tmp_path, explicit={"edit": [{"type": "http", "url": "http://pc/gen"}]})
    P.flirt_open = lambda ctx: False                   # «флирт» сейчас не уйдёт — и не платить за кадр
    me = Ctx(eng, OWNER, "owner", OWNER, [])
    assert "NOTHING" in await P.photo_take(me, "в худи на кровати", "флирт", explicit=True)
    assert "NOTHING" in await P.photo_take(me, "в худи на кровати", "флирт")
    assert not calls and not sent
    assert "Sent" in await P.photo_take(me, "в худи на кровати", "только мне")


def test_no_paid_base_step_when_edit_server_is_down(tmp_path):
    eng, P, calls, sent = _pg(tmp_path)
    P.alive = lambda b: b.get("type") != "http"          # ноут спит, облако «живо»
    c = {"explicit": {"base": [{"type": "openrouter"}], "edit": [{"type": "http", "url": "http://pc/gen"}]}}
    try:
        P.base_step(c, "dressed", [])
        raise AssertionError
    except P.Refused as e:
        assert "правка" in str(e)
    assert not calls                                     # за одетую версию не заплатили


def test_refs_are_random_from_the_samples(tmp_path):
    eng, P, calls, sent = _pg(tmp_path)
    root = tmp_path / "data" / "галерея" / "только мне"
    for i in range(5):
        (root / f"r{i}.jpg").write_bytes(JPG)
    md = "## образцы\n" + "\n".join(f"- только мне/r{i}.jpg" for i in range(5))
    me = Ctx(eng, OWNER, "owner", OWNER, [])
    picks = {tuple(sorted(p.name for p in P.refs(me, md, 2))) for _ in range(40)}
    assert all(len(p) == 2 for p in picks) and len(picks) > 3       # не всегда первые два


async def test_one_new_photo_per_answer(tmp_path):
    eng, P, calls, sent = _pg(tmp_path)
    me = Ctx(eng, OWNER, "owner", OWNER, [])
    assert "Sent" in await P.photo_take(me, "селфи в худи", "только мне")
    n = len([c for c in calls if c[0] != "ask"])
    assert "NOT taken" in await P.photo_take(me, "ещё одно", "только мне")
    assert len([c for c in calls if c[0] != "ask"]) == n                    # второй раз генератор не звали
    assert "Sent" in await P.photo_take(Ctx(eng, OWNER, "owner", OWNER, []), "новый ответ", "только мне")



async def test_bad_frame_is_redone_free_and_never_sent_twice_bad(tmp_path):
    edit = [{"type": "http", "url": "http://pc/gen"}]
    eng, P, calls, sent = _pg(tmp_path, explicit={"edit": edit})
    verdicts = ['{"ok": false, "why": "extra arm"}', '{"ok": true}']

    async def look(ctx, images, question, **kw):
        if "must be nude" not in question:                                             # одетая версия до правки — персона
            return '{"ok": true}'
        assert len(images) == 2 and "reference" in question                            # кадр + образец персоны
        return verdicts.pop(0)
    P.look = look
    flirt = tmp_path / "data" / "галерея" / "флирт"
    await P.photo_take(Ctx(eng, OWNER, "owner", OWNER, []), "в худи", "флирт", explicit=True)
    assert any(p.suffix == ".jpg" for p in flirt.iterdir())                       # прошёл со второго раза — в галерее
    steps = [c for c in calls if c[0] != "ask"]
    assert len([x for x in steps if x[0] == "edit"]) == 2 and len(steps) == 3     # шаг 1 один раз, правка дважды
    why = [r[0] for r in eng.db.conn.execute("SELECT data FROM events WHERE kind='decision'")]
    assert any("extra arm" in w for w in why)

    calls.clear()
    verdicts[:] = ['{"ok": false, "why": "fused hands"}'] * 2
    before = set((tmp_path / "data" / "галерея" / "флирт").iterdir())
    out = await P.photo_take(Ctx(eng, OWNER, "owner", OWNER, []), "в худи", "флирт", explicit=True)
    assert "NOTHING" in out and set((tmp_path / "data" / "галерея" / "флирт").iterdir()) == before   # брак — не в галерею


async def test_check_silent_blocks_unless_allowed_and_off_lets_through(tmp_path):
    eng, P, calls, sent = _pg(tmp_path, fallback=False)

    async def look(ctx, images, question, **kw):
        return ""                                          # зрение не ответило — кадру не верим (третья рука, чужое лицо)
    P.look = look
    assert "NOTHING was sent" in await P.photo_take(Ctx(eng, OWNER, "owner", OWNER, []), "селфи", "только мне")
    eng3, P3, _, _ = _pg(tmp_path / "c", check={"passUnchecked": True})
    P3.look = look
    assert "Sent" in await P3.photo_take(Ctx(eng3, OWNER, "owner", OWNER, []), "селфи", "только мне")
    eng2, P2, calls2, _ = _pg(tmp_path / "b", check=False)
    seen = []

    async def look2(ctx, images, question, **kw):
        seen.append(1)
        return '{"ok": false}'
    P2.look = look2
    assert "Sent" in await P2.photo_take(Ctx(eng2, OWNER, "owner", OWNER, []), "селфи", "только мне")
    assert not seen                                        # check: false — без проверки


async def test_one_photo_of_her_per_answer_with_gallery(tmp_path):
    eng, P, calls, sent = _pg(tmp_path)
    me = Ctx(eng, OWNER, "owner", OWNER, [])
    me.report["after_text"] = ["уже уходит фото из галереи"]
    assert "NOT taken" in await P.photo_take(me, "селфи", "только мне") and not [c for c in calls if c[0] != "ask"]
    me2 = Ctx(eng, OWNER, "owner", OWNER, [])
    assert "Sent" in await P.photo_take(me2, "селфи", "только мне")
    from core.chat.gallery import media_send
    assert "NOT sent" in await media_send(me2, kind="me")                   # после нового — из галереи уже нет


async def test_cloud_refusal_retries_softer_before_local(tmp_path):
    cloud, local = {"type": "openrouter", "model": "x"}, {"type": "http", "url": "http://pc/gen"}
    eng, P, calls, sent = _pg(tmp_path, explicit={"base": [cloud, local], "edit": [local]})
    f = tmp_path / "persona" / "фото.md"
    f.write_text(f.read_text() + "\n## одетая версия\n- CLOTHES-FROM-FILE\n")
    tried = []

    def gen(c, prompt, refs, image=None, chain=None):
        tried.append((prompt, [b["type"] for b in chain or []], image is not None))
        if image is None and chain == [cloud] and "lace" in prompt:
            raise P.Refused("content-moderated")
        return JPG, 0.08, "x"
    P.generate = gen
    asks = []

    async def ask(ctx, system, user, **kw):
        asks.append(system)
        if "strict moderation" in system:
            assert "CLOTHES-FROM-FILE" in system                                     # одежда — из файла персонажа
            return "same pose, oversized t-shirt and shorts"
        return json.dumps({"prompt": "black lace bra pose", "edit": "remove", "description": "d", "name": "n"})
    P.ask = ask
    await P.photo_take(Ctx(eng, OWNER, "owner", OWNER, []), "в белье", "флирт", explicit=True)
    base = [t for t in tried if not t[2]]
    assert base[0][1] == ["openrouter"] and base[1] == ("same pose, oversized t-shirt and shorts", ["openrouter"], False)
    assert len(base) == 2                                                   # до своего (http) не дошло
    edits = [t[0] for t in tried if t[2]]
    assert edits and "remove every piece of clothing" in edits[0]          # раздеть то, что на мягком кадре


async def test_hair_is_picked_from_her_list(tmp_path):
    eng, P, calls, sent = _pg(tmp_path)
    f = tmp_path / "persona" / "фото.md"
    f.write_text(f.read_text() + "\n## причёски\n- HAIR-ONE\n")
    seen = []

    async def ask(ctx, system, user, **kw):
        seen.append(system)
        return json.dumps({"prompt": "p", "description": "d", "name": "n"})
    P.ask = ask
    await P.compose(Ctx(eng, OWNER, "owner", OWNER, []), "селфи", f.read_text())
    assert "HAIR-ONE" in seen[0]


def test_plugin_code_knows_no_clothes_or_gender():
    src = (Path(__file__).parent.parent / "plugins" / "photogen" / "photogen.py").read_text().lower()
    for w in ("bra\\b", "lingerie", "panties", "hoodie", "худи", "футболк", "girl", "woman", "девушк"):
        assert not re.search(rf"\b{w}", src), w                                       # это — в фото.md персонажа


async def test_failed_frame_falls_back_to_a_gallery_photo(tmp_path):
    edit = [{"type": "http", "url": "http://pc/gen"}]
    eng, P, calls, sent = _pg(tmp_path, explicit={"edit": edit})

    async def look(ctx, images, question, **kw):
        return '{"ok": false, "why": "fused hands"}'
    P.look = look
    asked = []

    async def like(ctx, query, caption=""):
        asked.append(query)
        return "Sent: голая в худи"
    P.gallery_send_like = like
    out = await P.photo_take(Ctx(eng, OWNER, "owner", OWNER, []), "в худи", "флирт", explicit=True)
    assert asked == ["в худи"] and "sent instead" in out and "Sent" in out   # «держи» персоны — уже правда



async def test_retakes_until_good_and_caps_the_cost(tmp_path):
    eng, P, calls, sent = _pg(tmp_path, attempts=3)
    verdicts = ['{"ok": false, "why": "a"}'] * 2 + ['{"ok": true}']

    async def look(ctx, images, question, **kw):
        return verdicts.pop(0)
    P.look = look
    out = await P.photo_take(Ctx(eng, OWNER, "owner", OWNER, []), "селфи", "только мне")
    assert "Sent" in out and len([c for c in calls if c[0] == "ask"]) == 2   # 2-я попытка — новая версия кадра

    eng2, P, calls, sent = _pg(tmp_path / "b", attempts=5, maxCost=0.2)

    async def bad(ctx, images, question, **kw):
        return '{"ok": false, "why": "b"}'
    P.look = bad
    await P.photo_take(Ctx(eng2, OWNER, "owner", OWNER, []), "селфи", "только мне")
    assert len([c for c in calls if c[0] != "ask"]) == 4 and not sent              # 2 попытки по $0.16 — потолок $0.2


async def test_background_answers_at_once_and_sends_after(tmp_path):
    import asyncio
    eng, P, calls, sent = _pg(tmp_path, background=True)
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    out = await P.photo_take(c, "селфи", "только мне")
    assert "Do NOT say you already sent it" in out and not sent
    again = await P.photo_take(Ctx(eng, OWNER, "owner", OWNER, []), "ещё", "только мне")
    assert "still being taken" in again                                           # второй не начат, пока идёт первый
    await asyncio.gather(*list(P.JOBS))
    assert len(sent) == 1 and not eng.db.get("photogen:pending:%d" % OWNER)


async def test_explicit_edit_gets_her_body_and_gallery_says_what_came_out(tmp_path):
    edit = [{"type": "http", "url": "http://pc/gen"}]
    eng, P, calls, sent = _pg(tmp_path, explicit={"edit": edit})
    f = tmp_path / "persona" / "фото.md"
    f.write_text(f.read_text() + "\n## тело\nBODY-WORDS\n")

    async def look(ctx, images, question, **kw):
        return '{"ok": true, "what": "I am lying naked on my side"}'
    P.look = look
    await P.photo_take(Ctx(eng, OWNER, "owner", OWNER, []), "в худи", "флирт", explicit=True)
    assert any(c[0] == "edit" and "BODY-WORDS" in c[1] for c in calls)
    notes = [p.read_text() for p in (tmp_path / "data" / "галерея" / "флирт").glob("*.md")]
    assert any("lying naked on my side" in n for n in notes)


async def test_long_shot_she_stalls_and_knows_it_is_coming(tmp_path):
    import asyncio
    eng, P, calls, sent = _pg(tmp_path, background=True, fillers=[0.05])
    said = []

    async def say(chat_id, prompt, role="chat", label=""):
        said.append(prompt)
        return ["щас, свет ужасный"]
    eng.service_turn = say
    real = P.generate

    def slow(*a, **k):
        import time as _t
        _t.sleep(0.3)
        return real(*a, **k)
    P.generate = slow
    eng.db.add_message(OWNER, "out", "ща", ts=__import__("time").time() - 100)
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    await P.photo_take(c, "селфи", "только мне")
    assert "still being taken" in P.pending_note(c, "")
    await asyncio.gather(*list(P.JOBS))
    assert said and "has NOT been sent" in said[0] and "you are the one delaying" in said[0] and len(sent) == 1 and P.pending_note(c, "") is None


async def test_cloud_frames_go_to_brain_and_failure_is_told(tmp_path):
    import asyncio
    eng, P, calls, sent = _pg(tmp_path, background=True, toBrain=True, fillers=[])
    pics, said = [], []
    P.thoughts.photo = lambda ctx, data, caption="": pics.append(caption)

    async def say(chat_id, prompt, role="chat", label=""):
        said.append(prompt)
        return ["блин не вышло"]
    eng.service_turn = say

    async def bad(ctx, images, question, **kw):
        return '{"ok": false, "why": "x"}'
    P.look = bad

    async def nothing(ctx, query, caption=""):
        return "Ничего подходящего — ничего не отправлено"
    P.gallery_send_like = nothing
    await P.photo_take(Ctx(eng, OWNER, "owner", OWNER, []), "селфи", "только мне")
    await asyncio.gather(*list(P.JOBS))
    assert pics and all("x-ai/test" in p for p in pics)                       # кадры Grok — в «мозг»
    assert said and "did not work out" in said[-1] and not sent


async def test_half_undressed_frame_goes_if_nothing_better(tmp_path):
    edit = [{"type": "http", "url": "http://pc/gen"}]
    eng, P, calls, sent = _pg(tmp_path, explicit={"edit": edit})
    eng.cfg.set("behavior.flirtPhotosAnytime", True)

    async def look(ctx, images, question, **kw):
        return '{"ok": false, "why": "denim shorts are still worn", "what": "sitting in shorts"}'
    P.look = look
    out = await P.photo_take(Ctx(eng, OWNER, "owner", OWNER, []), "сижу", "флирт", explicit=True)
    assert "Sent" in out and "sitting in shorts" in out
    eng2, P, calls, sent = _pg(tmp_path / "b", explicit={"edit": edit})

    async def arms(ctx, images, question, **kw):
        return '{"ok": false, "why": "extra arms and still wearing a top"}'
    P.look = arms
    assert "Sent" not in await P.photo_take(Ctx(eng2, OWNER, "owner", OWNER, []), "сижу", "флирт", explicit=True)


async def test_explicit_can_be_in_sexy_clothes_not_nude(tmp_path):
    edit = [{"type": "http", "url": "http://pc/gen"}]
    eng, P, calls, sent = _pg(tmp_path, explicit={"edit": edit})
    f = tmp_path / "persona" / "фото.md"
    f.write_text(f.read_text() + "\n## секси одежда\n- OUTFIT-LIST\n")
    qs = []

    async def look(ctx, images, question, **kw):
        qs.append(question)
        return '{"ok": true, "what": "in fishnets"}'
    P.look = look
    await P.photo_take(Ctx(eng, OWNER, "owner", OWNER, []), "на кровати", "флирт", explicit=True,
                       wear="чёрные чулки в сетку и кружевной лиф")
    sysp = [c[1] for c in calls if c[0] == "ask"][0]
    assert "NOT without clothes" in sysp and "чулки в сетку" in sysp and "OUTFIT-LIST" in sysp
    assert "must be nude" not in qs[-1] and "чулки в сетку" in qs[-1]
    assert "kind of clothing" in qs[-1] and "pulled up" in qs[-1]                 # как надето — не брак


async def test_hot_photo_is_in_her_outfit_unless_he_asks_nude(tmp_path):
    """«Погорячее» — в вещи из «секси одежда» персоны; «разденься» — без одежды. Нет списка — как раньше."""
    edit = [{"type": "http", "url": "http://pc/gen"}]
    eng, P, calls, sent = _pg(tmp_path, explicit={"edit": edit})
    eng.cfg.set("behavior.flirtPhotosAnytime", True)
    f = tmp_path / "persona" / "фото.md"
    f.write_text(f.read_text() + "\n## секси одежда\nтекст\n- OUTFIT-ONE\n")
    qs = []

    async def look(ctx, images, question, **kw):
        qs.append(question)
        return '{"ok": true, "what": "x"}'
    P.look = look
    me = Ctx(eng, OWNER, "owner", OWNER, [])
    eng.db.add_message(OWNER, "in", "а что-нибудь погорячее?")
    await P.photo_take(me, "на кровати", "флирт", explicit=True)
    assert "must be nude" not in qs[-1]                           # одетый кадр — обычный путь, наряд идёт в сюжет кадра
    assert "OUTFIT-ONE" in [c for c in calls if c[0] == "ask"][-1][2]
    eng.db.add_message(OWNER, "in", "разденься для меня")
    await P.photo_take(Ctx(eng, OWNER, "owner", OWNER, []), "на кровати", "флирт", explicit=True)
    assert "must be nude" in qs[-1]


async def test_wrong_person_base_is_not_undressed(tmp_path):
    """Одетая версия — не персона (другие волосы): правку не делаем, снимаем заново; сходство в проверке — цвет и стрижка."""
    edit = [{"type": "http", "url": "http://pc/gen"}]
    eng, P, calls, sent = _pg(tmp_path, explicit={"edit": edit}, attempts=2)
    eng.cfg.set("behavior.flirtPhotosAnytime", True)
    seen = []

    async def look(ctx, images, question, **kw):
        seen.append(question)
        if len(seen) == 1:
            return '{"ok": false, "why": "not the same person: dark hair"}'
        return '{"ok": true, "what": "x"}'
    P.look = look
    out = await P.photo_take(Ctx(eng, OWNER, "owner", OWNER, []), "на кровати", "флирт", explicit=True)
    edits = [c for c in calls if c[0] == "edit"]
    assert "Sent" in out and len(edits) == 1                       # первую одетую версию не раздевали
    assert "haircut" in seen[0] and "must be nude" not in seen[0]         # одетую — только на «персона ли и без брака»
    assert "looks" in P.SAFE


async def test_shot_kind_is_picked_from_her_list(tmp_path):
    """«## кадры» фото.md персоны — каждый новый кадр берёт один тип (многострочный пункт — целиком); правка готового — без."""
    eng, P, calls, sent = _pg(tmp_path)
    f = tmp_path / "persona" / "фото.md"
    f.write_text(f.read_text() + "\n## кадры\nкомментарий\n- KIND-A first line\n  KIND-A second line\n")
    await P.photo_take(Ctx(eng, OWNER, "owner", OWNER, []), "лежу", "только мне")
    sysp = next(c for c in calls if c[0] == "ask")[1]
    assert "KIND-A first line KIND-A second line" in sysp and "комментарий" not in sysp
    assert P.items("## кадры\n- a\n* b\n", "кадры") == ["a", "b"]
    f.write_text(f.read_text() + "\n## кадры флирт\n- KIND-HOT\n")
    calls.clear()
    await P.compose(Ctx(eng, OWNER, "owner", OWNER, []), "лежу", f.read_text(), folder="флирт")
    assert "KIND-HOT" in next(c for c in calls if c[0] == "ask")[1]                # у папки свой список
    calls.clear()
    await P.compose(Ctx(eng, OWNER, "owner", OWNER, []), "лежу", f.read_text())
    assert "KIND-A" in next(c for c in calls if c[0] == "ask")[1]                  # «всем» — общий, не флирт
    calls.clear()
    await P.compose(Ctx(eng, OWNER, "owner", OWNER, []), "кадр уже есть", f.read_text(), fresh=False)
    assert "KIND-A" not in next(c for c in calls if c[0] == "ask")[1]


async def test_plain_photo_cloud_refused_goes_softer_then_local(tmp_path):
    """Обычное фото: облако отказало — тот же кадр мягче снова в облако, и только потом свой генератор (с пометкой)."""
    eng, P, calls, sent = _pg(tmp_path, backends=[{"type": "openrouter", "model": "cloud"},
                                                  {"type": "http", "url": "http://local"}])
    seen = []

    def gen(c, prompt, refs, image=None, chain=None):
        seen.append([b.get("type") for b in chain or []])
        if chain and chain[0].get("type") == "openrouter":
            raise P.Refused("moderation")
        return JPG, 0.0, "local"
    P.generate = gen
    out = await P.photo_take(Ctx(eng, OWNER, "owner", OWNER, []), "селфи", "только мне")
    assert "Sent" in out and seen == [["openrouter"], ["openrouter"], ["http"]]
    dec = [r[0] for r in eng.db.conn.execute("SELECT data FROM events WHERE kind='decision'")]
    assert any("облако не сняло" in d for d in dec)



async def test_level_off_sends_the_closest_and_her_own_words(tmp_path):
    """Уровень выключен: новое не снимается и не платится — сразу самое близкое из галереи, а как обыграть — раздел
    «фото нельзя»; голое нельзя, а в одежде можно — снимается что-то из списка персоны."""
    edit = [{"type": "http", "url": "http://pc/gen"}]
    eng, P, calls, sent = _pg(tmp_path, explicit={"edit": edit}, levels=["plain", "sexy"], nudeOnlyWhenAsked=False)
    (tmp_path / "persona" / "реакции.md").write_text("# Реакции\n## фото нельзя\nкидаю что есть и дразню словами\n")
    got = []

    async def like(ctx, query, caption=""):
        got.append(query)
        return "Sent: селфи в худи"
    P.gallery_send_like = like
    me = Ctx(eng, OWNER, "owner", OWNER, [])
    out = await P.photo_take(me, "на кровати", "флирт", explicit=True)
    assert "NOTHING was taken" in out and "the closest" in out and "кидаю что есть" in out and "asterisks" in out
    assert got == ["на кровати"] and not calls                                  # не снимали и не платили
    (tmp_path / "persona" / "фото.md").write_text(PHOTO_MD + "## секси одежда\n- сетчатые колготки\n")
    me.report.clear()
    out = await P.photo_take(me, "на кровати", "флирт", explicit=True)
    assert "НИЧЕГО не снято" not in out and calls[-1][0] == "edit"              # голое нельзя → в одежде из списка персоны
    assert P.levels_status(me) == ("📸 photos", "normal, sexy")


async def test_levels_default_plain_and_acts_needs_its_generator(tmp_path):
    eng, P, calls, sent = _pg(tmp_path, levels=None)
    del P.cfg(Ctx(eng, OWNER, "owner", OWNER, []))["levels"]                     # нет ключа — только обычное
    me = Ctx(eng, OWNER, "owner", OWNER, [])
    assert "NOTHING was taken" in await P.photo_take(me, "в кровати", "флирт") and not calls
    assert "Sent" in await P.photo_take(me, "в кровати", "только мне")
    assert P.level_off({"levels": ["acts"]}, "acts") == "нет генератора (acts)"
    assert P.level_off({"levels": ["plain"]}, "nude").startswith("выключен")
    eng2, P2, _, _ = _pg(tmp_path / "b", levels=["plain", "acts"])
    assert P2.levels_status(Ctx(eng2, OWNER, "owner", OWNER, [])) == ("📸 photos", "normal · can't take: explicit (no generator)")


async def test_after_the_photo_she_says_something_unless_he_already_did(tmp_path):
    import asyncio
    eng, P, calls, sent = _pg(tmp_path, background=True, fillers=[], afterChance=1)
    said = []

    async def say(chat_id, prompt, role="chat", label=""):
        said.append(prompt)
        return ["ну как"]
    eng.service_turn = say
    await P.photo_take(Ctx(eng, OWNER, "owner", OWNER, []), "селфи", "только мне")
    await asyncio.gather(*list(P.JOBS))
    assert len(sent) == 1 and said and "they already have it" in said[0] and "селфи в худи" in said[0]
    said.clear()
    real = P.gallery_send

    async def he_writes(ctx, gid, caption=""):
        out = await real(ctx, gid, caption)
        eng.db.add_message(OWNER, "in", "ого")                                    # ответил, как только фото пришло
        return out
    P.gallery_send = he_writes
    await P.photo_take(Ctx(eng, OWNER, "owner", OWNER, []), "ещё селфи", "только мне")
    await asyncio.gather(*list(P.JOBS))
    assert len(sent) == 2 and not said                                         # владелец уже ответил — персона молчит



async def test_daily_cap_is_logged_as_a_decision(tmp_path, monkeypatch):
    eng, P, calls, sent = _pg(tmp_path, maxPerDay=1)
    seen = []
    monkeypatch.setattr(P.thoughts, "decision", lambda ctx, s, o, r: seen.append((s, o, r)))
    me = Ctx(eng, OWNER, "owner", OWNER, [])
    assert "Sent" in await P.photo_take(me, "селфи", "только мне")
    me.report.clear()
    assert "Enough photos" in await P.photo_take(me, "ещё", "только мне")
    assert ("photogen", "cap") == seen[-1][:2] and "1 из 1" in seen[-1][2]        # видно в «мозге», а не молча



async def test_check_asks_for_nipples_on_a_bare_chest(tmp_path):
    """Кадр 16 ночи 18.12: голая грудь без сосков прошла проверку как «анатомия в порядке» — теперь зрение спрашивают
    об этом прямо."""
    eng, P, calls, sent = _pg(tmp_path)
    asked = []

    async def look(ctx, images, question, **kw):
        asked.append(question)
        return '{"ok": false, "why": "bare breasts without nipples"}'
    P.look = look
    ok, why, _ = await P.check(Ctx(eng, OWNER, "owner", OWNER, []), b"jpg", [], True)
    assert not ok and "nipples" in why and "missing, smooth or blurred-out nipples" in asked[0]


async def test_check_traces_arms_on_closeups_with_its_own_model(tmp_path):
    """Кадр «сфоткай себя» 19.12: от одного плеча две руки (у груди и к камере) — gemini-flash не видит. Зоркая модель
    (models.photocheck) и крупные части кадра — видит. Насчитано больше двух рук при ответе «ok» — всё равно брак."""
    import io
    from PIL import Image
    eng, P, calls, sent = _pg(tmp_path)
    b = io.BytesIO()
    Image.new("RGB", (40, 60), "white").save(b, "JPEG")
    got = []

    async def look(ctx, images, question, **kw):
        got.append((len(images), kw, question))
        return '{"arms": ["chest -> left", "to camera -> left", "down -> right"], "ok": true, "why": "fine"}'
    P.look = look
    ok, why, _ = await P.check(Ctx(eng, OWNER, "owner", OWNER, []), b.getvalue(), [], False)
    n, kw, q = got[0]
    assert not ok and "лишняя рука (3)" in why
    assert n == 3 and kw.get("role") == "photocheck" and "close-ups" in q and "follow it to the shoulder" in q
    assert P.closeups(b"jpg") == []                         # не картинка — проверка без крупных частей, не падает


def test_only_she_is_in_her_frame(tmp_path):
    """В сцене партнёр рядом — а в кадре только персона: Grok дорисовал голову партнёра на коленях (2026-12-18)."""
    eng, P, calls, sent = _pg(tmp_path)
    assert "Only the persona is in the frame" in P.COMPOSE and "anyone else in the frame" in P.CHECK


def test_short_take_it_off_counts_as_asked_to_undress():
    """«что на тебе?» — ответ — «сними»: это просьба раздеться (сандбокс 2026-12-18); «сними себя» — сфоткаться."""
    from app.persona import Persona
    rx = Persona(Path(__file__).resolve().parent.parent / "plugins" / "photogen" / "persona").words("nude_ask")
    for t in ("сними", "сними!", "снимай", "сними её", "стяни их", "take it off", "strip for me"):
        assert rx.search(t), t
    for t in ("сними себя", "сними видео", "сними на камеру", "снимай как идёшь", "скинь фотку", "take a pic"):
        assert not rx.search(t), t


async def test_fresh_flirt_shot_still_goes_when_flirt_closed_by_send_time(tmp_path, monkeypatch):
    """Фон снимал минуту-две; к отправке флирт закрылся — свой только что снятый кадр всё равно уходит владельцу."""
    import core.chat.gallery as G
    eng, P, calls, sent = _pg(tmp_path)
    me = Ctx(eng, OWNER, "owner", OWNER, [])
    monkeypatch.setattr(G, "flirt_open", lambda ctx: False)          # именно там, где media_send проверяет заново
    out = await P.photo_take(me, "в худи на кровати", "флирт")
    assert out.startswith("Sent"), out
    assert sent and sent[0][0] == OWNER
    assert any(r["text"].startswith("[фото:") for r in eng.db.recent_messages(OWNER, 5))
    assert any(d for d in eng.db.conn.execute("SELECT 1 FROM messages WHERE text LIKE '[фото: %'"))


async def test_fresh_flirt_shot_not_sent_to_guest_or_group(tmp_path, monkeypatch):
    """Доступ не ослаблен: откровенный кадр гостю и в группу не уходит, даже как «свежий»."""
    import core.chat.gallery as G
    from app.sdk import gallery_add, gallery_send
    eng, P, calls, sent = _pg(tmp_path)
    monkeypatch.setattr(G, "flirt_open", lambda ctx: False)
    gid = gallery_add(Ctx(eng, OWNER, "owner", OWNER, []), JPG + b"2", "флирт", "в худи", "in my hoodie / в худи")
    for chat, tier in ((GUEST, "guest"), (GROUP, "guest")):
        out = await gallery_send(Ctx(eng, chat, tier, GUEST, []), gid)
        assert not out.startswith("Sent"), out
    group_as_owner = Ctx(eng, GROUP, "owner", OWNER, [])
    assert not (await gallery_send(group_as_owner, gid)).startswith("Sent")
    assert not sent


async def test_fresh_shot_from_background_goes_at_once_not_into_after_text(tmp_path):
    """Фон отправляет сразу, даже если у исходного хода нет turn_over и есть after_text: очередь хода уже не сольют."""
    eng, P, calls, sent = _pg(tmp_path)
    me = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "скинь фото")])
    me.report["t0"] = 1.0                                             # ход идёт и не кончился
    out = await P.photo_take(me, "селфи", "только мне")
    assert out.startswith("Sent"), out
    assert sent and not me.report.get("after_text")


async def test_photo_decision_only_after_it_went_else_fail(tmp_path, monkeypatch):
    eng, P, calls, sent = _pg(tmp_path)
    me = Ctx(eng, OWNER, "owner", OWNER, [])
    log = []
    monkeypatch.setattr(P.thoughts, "decision", lambda ctx, *a: log.append(a))

    async def nope(ctx, id, caption=""):
        return "Nothing fitting — nothing was sent"
    monkeypatch.setattr(P, "gallery_send", nope)
    await P.photo_take(me, "селфи", "только мне")
    assert ("photogen", "fail") == log[-1][:2] and "Nothing fitting" in log[-1][2]
    assert not any(a[1] == "photo" for a in log)


async def test_clothed_decision_drops_explicit_and_uses_the_plain_path(tmp_path):
    """explicit, но кадр без одежды не просили (wear решён «в одежде») — обычный путь: без двух шагов и правки.
    Прямая просьба без одежды — откровенный путь как раньше."""
    edit = [{"type": "http", "url": "http://pc/gen"}]
    eng, P, calls, sent = _pg(tmp_path, explicit={"edit": edit}, backends=[{"type": "http", "url": "http://pc/gen"}])
    eng.cfg.set("behavior.flirtPhotosAnytime", True)
    f = tmp_path / "persona" / "фото.md"
    f.write_text(f.read_text() + "\n## секси одежда\n- OUTFIT-ONE\n")
    eng.db.add_message(OWNER, "in", "а что-нибудь погорячее?")
    out = await P.photo_take(Ctx(eng, OWNER, "owner", OWNER, []), "на кровати", "флирт", explicit=True)
    assert "Sent" in out
    system = next(c for c in calls if c[0] == "ask")[1]
    assert "DRESSED" not in system and "OUTFIT-ONE" in next(c for c in calls if c[0] == "ask")[2]
    assert not [c for c in calls if c[0] == "edit"]
    calls.clear()
    eng.db.add_message(OWNER, "in", "разденься для меня")
    await P.photo_take(Ctx(eng, OWNER, "owner", OWNER, []), "на кровати", "флирт", explicit=True)
    assert "DRESSED" in next(c for c in calls if c[0] == "ask")[1] and [c for c in calls if c[0] == "edit"]
