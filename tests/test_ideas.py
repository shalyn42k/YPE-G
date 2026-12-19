"""Свои идеи: мнение персоны о себе и просьбы персоны — только в чате (пульта нет), только в личке с владельцем."""
import json
import sys
import time

from app.engine import Ctx
from app.llm.base import ChatResult
from tests.test_skills import GUEST, OWNER, make, msg


def _ideas(tmp_path, script=None):
    eng, ch = make(tmp_path, script or [ChatResult("ок", [], "x:y")], extra={"plugins": {"enabled": ["ideas"]}})
    mod = sys.modules[[h.module for h in eng.reg.hooks_for("notes") if h.module.endswith("ideas")][0]]
    return eng, mod


async def test_self_view_only_in_owner_dm_and_wish_is_answered_in_chat(tmp_path):
    eng, I = _ideas(tmp_path)
    me = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "я тебя чиню")])
    guest = Ctx(eng, GUEST, "guest", GUEST, [msg(GUEST, "хочу чтоб ты кидала фото всем")])
    assert await I.self_view(guest, "allow", "фото можно всем") == "Only in the private chat with the owner."
    assert await I.self_view(me, "deny", "характер без спроса не трогай") == "Saved."
    assert await I.self_view(me, "change", "меньше спрашивать работает ли он") == "Saved."
    assert await I.self_view(me, "change", "меньше спрашивать работает ли он") == "Already written."
    body = (tmp_path / "persona" / "memory" / "о себе.md").read_text()
    assert "## Нельзя без моего согласия\n- " in body and "характер без спроса" in body
    assert not [h for p in ("panel", "menu") for h in eng.reg.hooks_for(p) if h.module.endswith("ideas")]  # пульта нет
    w = I._st(me)["wishes"][0]
    assert w["status"] == "asked"                                        # сказано в разговоре — просьба уже была
    out = I.self_note(me, "я тебя чиню")
    assert "You recently asked" in out and f"#{w['id']}" in out and "wish_answer" in out
    assert "talks about you yourself" in out and "may I" in out       # «чиню» — повод сказать своё
    assert "promised" in await I.wish_answer(me, w["id"], "yes")
    assert I._st(me)["wishes"][0]["status"] == "plan"
    assert "You recently asked" not in (I.self_note(me, "") or "")       # ответ записан — больше не спрашивает
    plain = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "как день")])
    assert "What you think about yourself" not in (I.self_note(plain, "как день") or "")   # не о персоне — файла о себе нет
    done = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "я сделал, теперь можешь")])
    assert "You do NOT have it yet" in I.self_note(done, "") and "wish_answer(number, done)" in I.self_note(done, "")
    assert "now you have it" in await I.wish_answer(done, w["id"], "done")
    assert I._st(me)["wishes"][0]["status"] == "done"
    assert await I.wish_answer(guest, w["id"], "no") == "Only in the private chat with the owner."
    assert I.self_note(guest, "") is None                                  # в чужих чатах — ничего


async def test_reflect_writes_thoughts_and_pending(tmp_path, monkeypatch):
    eng, I = _ideas(tmp_path)
    me = Ctx(eng, OWNER, "owner", OWNER, [])
    for i in range(12):
        eng.db.add_message(OWNER, "out", f"ты там работаешь {i}", tg_id=500 + i)
    eng.db.event("feedback", verdict="bad", emoji="👎", text="ты там работаешь 3")

    async def ask(ctx, system, user, **kw):
        assert "👎 ты там работаешь 3" in user
        return json.dumps({"items": [{"kind": "change", "text": "не спрашивать про его работу по кругу"}],
                           "say": "кстати я заметила что достаю тебя вопросами про работу"}, ensure_ascii=False)
    monkeypatch.setattr(I, "ask", ask)
    await I.reflect(me)
    st = I._st(me)
    assert st["wishes"][0]["text"].startswith("не спрашивать") and st["wishes"][0]["status"] == "new" and st["pending"]
    assert st["ask"]["text"].startswith("не спрашивать")                 # не в пульт — спрашивается в разговоре, к слову
    hi = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "привет")])
    assert "не спрашивать про его работу" in I.self_note(hi, "") and I._st(me)["wishes"][0]["status"] == "asked"
    assert "достаю тебя вопросами" in I.self_note(hi, "") and not I._st(me)["pending"]
    await I.reflect(me)                                                    # раз в everyDays, не каждую ночь
    assert len(I._st(me)["wishes"]) == 1


def test_restart_keeps_her_self_view(tmp_path):
    from core.core.menu import restart_memory
    eng, I = _ideas(tmp_path)
    me = Ctx(eng, OWNER, "owner", OWNER, [])
    I.add(me, "deny", "не вырезать мне память молча")
    mem = tmp_path / "persona" / "memory"
    (mem / "день.md").write_text("день")
    restart_memory(me)
    assert (mem / "о себе.md").is_file() and not (mem / "день.md").exists()


async def test_she_asks_to_add_something(tmp_path, monkeypatch):
    """Хочет что-то себе — не в пульт, а своей репликой: к слову в разговоре или по своей инициативе; старое может дожать."""
    eng, I = _ideas(tmp_path)
    me = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "привет")])
    monkeypatch.setattr(I, "cfg", lambda ctx: {"everyDays": 3, "askChancePerDay": 24})

    async def fake_ask(ctx, system, user, **k):
        assert "other bots" in system
        return '{"again": null, "want": "голос как у другого бота", "hook": "у другого бота есть голос, а у меня нет"}'
    monkeypatch.setattr(I, "ask", fake_ask)
    await I.want_something(me)
    st = I._st(me)
    assert st["wishes"][0]["text"] == "голос как у другого бота" and st["wishes"][0]["status"] == "new"
    note = I.self_note(me, "")
    assert "голос как у другого бота" in note and "у другого бота есть голос" in note
    assert not I._st(me)["ask"] and I._st(me)["wishes"][0]["status"] == "asked"   # вкидывает один раз
    # вы не болтаете — может начать разговор с этого
    st = I._st(me)
    st.update(ask={"text": "голос", "hook": "", "times": 1}, askAt=time.time() - 7200)
    I._save(me, st)
    monkeypatch.setattr("random.random", lambda: 0.0)
    said = []

    async def say(chat_id, prompt, role="chat", label=""):
        said.append(prompt)
        return ["ок"]
    eng.service_turn = say
    await I.want_start(me)
    assert said and "starting the conversation yourself" in said[0] and not I._st(me)["ask"]
    # старое — дожать, но не на следующий же день
    async def again(ctx, system, user, **k):
        return '{"again": 1, "want": "", "hook": "ну пожалуйста"}'
    monkeypatch.setattr(I, "ask", again)
    await I.want_something(me)
    assert not I._st(me)["ask"]                                             # сегодня просьба уже была — подождёт
    st = I._st(me)
    st["wishes"][0]["at"] = time.time() - 2 * 86400
    I._save(me, st)
    await I.want_something(me)
    assert I._st(me)["ask"]["times"] == 2 and "asked 2 times" in I.self_note(me, "")


async def test_reach_out_skips_who_hurt_her(tmp_path):
    from tests.test_skills import make as mk
    eng, ch = mk(tmp_path, [ChatResult("ок", [], "x:y")], extra={"plugins": {"enabled": ["attitude"]}})
    A = sys.modules[[h.module for h in eng.reg.hooks_for("reach_weight")][0]]
    me = Ctx(eng, OWNER, "owner", OWNER, [])
    st = {"people": {"42": {"events": [{"kind": "насмешка", "hurt": 3, "ts": __import__("time").time(), "what": "x"}]},
                     "43": {"events": [{"kind": "комплимент", "hurt": 0, "ts": __import__("time").time(), "what": "y"}]}}}
    me.db.set("attitude", st)
    assert A.reach_weight(me, 42) == 0 and A.reach_weight(me, 43) > 1 and A.reach_weight(me, 44) == 1


async def test_wish_about_her_life_triggers_and_is_caught_if_she_forgot(tmp_path, monkeypatch):
    """«Ты бы свою инсту хотела?», «видео с тобой — ты против?» — повод сказать своё; сказано, а self_view не вызван —
    подстраховка записывает словами персоны, «хочу» уходит пожеланием."""
    eng, I = _ideas(tmp_path)
    for t in ("Ты бы свою инсту/тт хотела бы?", "Ты хочешь чтобы на тебя другие смотрели?",
              "буду вставлять в видео как ты общаешься, ты против?"):
        assert I.ABOUT_HER.search(t), t
    assert not I.ABOUT_HER.search("купил хлеб, иду домой")

    async def fake(ctx, system, user, **kw):
        assert "Persona: хочу свою инсту / заливать туда сама" in user
        return '{"items": [{"kind": "change", "text": "хочу свою инсту и заливать туда сама"}]}'
    monkeypatch.setattr(I, "ask", fake)
    me = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "Ты бы свою инсту хотела бы?")])
    await (await I.catch_self_view(me, {"sent": ["хочу свою инсту", "заливать туда сама"]}))
    body = (tmp_path / "persona" / "memory" / "о себе.md").read_text()
    assert "хочу свою инсту и заливать туда сама" in body and I._st(me)["wishes"][0]["status"] == "asked"

    async def never(ctx, system, user, **kw):
        raise AssertionError("записала сама — второй раз не зовём")
    monkeypatch.setattr(I, "ask", never)
    await I.catch_self_view(me, {"sent": ["ок"], "self_view": True})
    await I.catch_self_view(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "купил хлеб")]), {"sent": ["ок"]})


async def test_old_yes_wish_is_a_promise_and_she_marks_it_done_from_chat(tmp_path):
    eng, I = _ideas(tmp_path)
    me = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "я сделал тебе инсту")])
    st = {"wishes": [{"id": 7, "text": "хочу свою инсту", "at": 0, "status": "yes", "decided": 0, "told": True}],
          "asks": [{"text": "голос как у другого бота", "at": time.time() - 3600, "times": 2}]}   # до 2.0: просьбы в чате отдельно
    eng.db.set("ideas", st)
    out = I.self_note(me, "")
    assert "Promised" in out and "#7" in out and "wish_answer" in out     # старое «да» = обещал; «сделал» → отметить
    assert "голос как у другого бота" in out                                     # старая просьба из чата — ждёт ответа
    assert "asks" not in I._st(me) and len(I._st(me)["wishes"]) == 2
    assert await I.wish_answer(me, 8, "done") == "No such request."
    assert "now you have it" in await I.wish_answer(me, 7, "done")
    assert I._st(me)["wishes"][0]["status"] == "done"
    quiet = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "привет")])
    assert "Теперь это у тебя есть" not in (I.self_note(quiet, "") or "")   # уже известно — отмечено


async def test_self_view_skips_lines_to_him_and_scene(tmp_path):
    """«мне нравится держать тебя так», «веди руки…» — реплики собеседнику, а не мысли о себе; в сцене — ничего не пишется."""
    eng, I = _ideas(tmp_path)
    me = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "ну")])
    assert "not saved" in await I.self_view(me, "like", "мне нравится держать тебя так")
    assert "not saved" in await I.self_view(me, "allow", "веди руки на мою спину под свитер")
    assert await I.self_view(me, "like", "мне нравится что я не сдаюсь в споре") == "Saved."
    eng.db.set("scene:card", {"mode": "ролевая", "ts": time.time()})
    assert "nothing was saved" in await I.self_view(me, "like", "мне нравится что я дерзкая")
    assert "дерзкая" not in I.read(me)
