"""Обещания (plugins/promises): обещание на потом запоминается со сроком и вспоминается в срок."""
import sys
import time

from app.engine import Ctx
from tests.test_skills import GUEST, OWNER, make, msg

ON = {"plugins": {"enabled": ["promises"]}}


def _pr(eng):
    return sys.modules[[h.module for h in eng.reg.hooks_for("turn_done") if h.module.endswith("promises.promises")][0]]


async def test_promise_remembered_and_kept_on_time(tmp_path, monkeypatch):
    eng, _ = make(tmp_path, extra=ON)
    P = _pr(eng)
    asked = []

    async def ask(ctx, system, user, **k):
        asked.append(user)
        return '{"promise": true, "what": "прислать ему фото", "in_minutes": 360}'
    monkeypatch.setattr(P, "ask", ask)
    me = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "ну кинь фотку")])
    await P.catch(me, {"sent": ["не сейчас"]})                              # нет срока — модель не зовём
    assert asked == []
    await P.catch(me, {"sent": ["ладно", "в обед пришлю одну"]})
    await P.catch(me, {"sent": ["в обед пришлю одну"]})                    # то же второй раз не пишет
    items = P.open_items(me)
    assert len(items) == 1 and items[0]["what"] == "прислать ему фото"
    assert "прислать ему фото" in P.promise_note(me, "")                    # про фото напомнил владелец — помнится
    assert "прислать ему фото" in P.promise_signal(me)                      # v2 — тем же фактом
    assert P.promise_note(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "я только проснулся")]), "") is None   # не напоминает без повода
    assert P.promise_note(Ctx(eng, GUEST, "guest", GUEST, [msg(GUEST, "привет")]), "") is None
    said = []

    async def say(chat_id, prompt, role="chat", label=""):
        said.append(prompt)
        return ["ок"]
    eng.service_turn = say
    await P.keep(me)
    assert said == []                                                       # ещё не время
    st = P._st(me)
    st["items"][0]["due"] = time.time() - 1
    P._save(me, st)
    eng.db.set(f"pause:{OWNER}", True)                                      # тренажёр держит личку — ждёт
    await P.keep(me)
    assert said == []
    eng.db.delete(f"pause:{OWNER}")
    await P.keep(me)
    assert len(said) == 1 and "прислать ему фото" in said[0] and "NO_REPLY" in said[0]
    assert eng.db.get("flirt:allow")                                        # на этот ход «флирт» открыт
    items = P.open_items(me)
    assert items and items[0]["due"] > time.time() + 3000                   # фото не ушло — ещё висит, позже
    st = P._st(me)
    st["items"][0]["due"] = time.time() - 1
    P._save(me, st)

    async def say_pic(chat_id, prompt, role="chat", label=""):
        said.append(prompt)
        eng.db.add_message(OWNER, "out", "[фото: голая в зеркале]")
        return ["ок"]
    eng.service_turn = say_pic
    eng.db.delete("initiate:log")                                           # общая пауза между инициативами — не предмет этого теста
    await P.keep(me)
    await P.keep(me)
    assert len(said) == 2 and P.open_items(me) == []                        # выполнено — одно обещание один раз


async def test_not_in_other_chats(tmp_path, monkeypatch):
    eng, _ = make(tmp_path, extra=ON)
    P = _pr(eng)

    async def ask(ctx, system, user, **k):
        raise AssertionError("не должна звать модель")
    monkeypatch.setattr(P, "ask", ask)
    await P.catch(Ctx(eng, GUEST, "guest", GUEST, [msg(GUEST, "x")]), {"sent": ["завтра покажу"]})


def test_refusals_catch_her_real_forms(tmp_path):
    eng, _ = make(tmp_path)
    from core.chat import facts
    for i, t in enumerate(["Не не сегодня", "Закатай губу", "днём будет", "я сказала в обед и не сдвинусь"]):
        eng.db.add_message(OWNER, "out", t, tg_id=i + 1)
    assert facts.refusals(Ctx(eng, OWNER, "owner", OWNER, [])) == 4


def test_flirt_gate_sees_nudes_asks():
    from pathlib import Path
    from app.persona import Persona
    flirt = Persona(Path(__file__).resolve().parent.parent / "plugins" / "relationship" / "persona").words("flirt")
    for t in ("скинь голенькую фотку", "кидай нюдсы", "Голая?", "ну стояк"):
        assert flirt.search(t), t
