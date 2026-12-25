"""Ход v2 (docs/architecture.md §4): подумать → сказать; сигналы без указаний; реакции слоями; плагины говорят только сигналами."""
import json

import pytest

from app.llm.base import ChatResult
from app.turn2 import parse_thought, reactions
from tests.test_skills import OWNER, make, msg

V2 = {"chat": {"turn": "v2"}}


def thought(**kw):
    base = {"other": "дразнит", "answer": [5], "reply_to": None, "feel": "смешно", "want": "смутить его", "form": "text",
            "length": "1-2", "use": "", "serious": False, "task": False}
    return ChatResult(json.dumps({**base, **kw}, ensure_ascii=False), [], "x:y")


def test_parse_thought_answer_with_hash():
    """«#29» в answer не роняет ход (проверка снимала «#», int() — нет)."""
    assert parse_thought('{"form": "text", "answer": ["#29", 30]}')["answer"] == [29, 30]


async def test_v2_thinks_then_says(tmp_path):
    eng, ch = make(tmp_path, [thought(), ChatResult("давай давай распиши подробнее", [], "x:y")], extra=V2)
    (tmp_path / "persona" / "реакции.md").write_text("## пошлит / двусмысленность\nсмущаю его\n")
    await eng.reply([msg(OWNER, "я о другом молочке", mid=5)])
    think, say = eng.llm.reqs
    assert "inner voice" in think.system and "смущаю его" in think.system           # реакции персоны — в «подумать»
    assert "пошлит" in think.messages[0]["content"] and think.reasoning == "none"         # сигнал «пошлит»
    turn = say.messages[-1]["content"]
    assert "you want: смутить его" in turn and "Переверни" not in turn                    # одна мысль, без старых пометок
    assert say.tools == [] or all(t["name"] in ("memory_search", "people_recall", "quote_myself") for t in say.tools)
    assert [t for _, t in ch.sent] == ["давай давай распиши подробнее"]
    assert eng.db.events("thought")


async def test_v2_photo_form_gives_only_photo_tool_and_reply_quote(tmp_path):
    eng, ch = make(tmp_path, [thought(form="photo", use="я в пижаме", reply_to=7), ChatResult("держи", [], "x:y")], extra=V2)
    await eng.reply([msg(OWNER, "покажись", mid=7), msg(OWNER, "ну пожалуйста", mid=8)])
    say = eng.llm.reqs[1]
    names = {t["name"] for t in say.tools}
    assert "media_send" in names and "sticker_send" not in names and "file_write" not in names
    assert eng.db.recent_messages(OWNER, 1)[0]["reply_to"] == 7                          # цитата из мысли


async def test_v2_silence_and_broken_thought(tmp_path):
    eng, ch = make(tmp_path, [thought(form="silence")], extra=V2)
    await eng.reply([msg(OWNER, "ок")])
    assert ch.sent == [] and len(eng.llm.reqs) == 1
    t = parse_thought('мусор {"form": "explode", "want": "x", "rm -rf": 1, "reply_to": "#12"}')
    assert t["form"] == "text" and "rm -rf" not in t and t["reply_to"] == 12
    assert parse_thought("не json")["form"] == "text"


async def test_v2_plugins_speak_only_by_signals(tmp_path):
    """Плагин «Отношения»: в v2 нет текста плагина в system, есть сигнал «стадия»; шаблон реакций — если у персоны нет своего."""
    eng, ch = make(tmp_path, [thought(), ChatResult("ну", [], "x:y")], extra={**V2, "persona": {"age": 20}})
    from app.plugins import persona_dirs
    eng.persona.extra = lambda: persona_dirs(eng.cfg, eng.reg)                           # как в app/main.py
    (tmp_path / "persona" / "memory" / "relationship.md").write_text("---\nstage: 3\nstage_name: Нравится\n---\n")
    await eng.reply([msg(OWNER, "привет")])
    think, say = eng.llm.reqs
    assert "relationship: stage 3" in think.messages[0]["content"]
    assert "Ваши отношения сейчас" not in say.system                                      # нет текста плагина в «сказать»
    assert "## стадия 3" in think.system                                                  # шаблон плагина
    (tmp_path / "persona" / "реакции.md").write_text("## стадия 3\nмоя версия третьей стадии\n")
    rx = reactions(eng.persona)
    assert "моя версия" in rx and rx.count("## стадия 3") == 1                           # раздел персоны главнее шаблона


async def test_v1_untouched_by_default(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("привет", [], "x:y")])
    await eng.reply([msg(OWNER, "привет")])
    assert len(eng.llm.reqs) == 1 and "внутренний голос" not in eng.llm.reqs[0].system


async def test_v2_keeps_context_notes_drops_replaced(tmp_path):
    """Пометки-контекст (не заменённые сигналами) идут в «сказать»; заменённые (dice, flip…) — нет."""
    from app.skills import Hook

    def who_note(ctx, topic):
        return "[КОНТЕКСТ: это владелец]"

    def dice(ctx, topic):
        return "[КУБИК: ответь в 1 слово]"
    eng, ch = make(tmp_path, [thought(), ChatResult("ок", [], "x:y")], extra=V2)
    eng.reg.hooks["notes"] = [Hook("notes", who_note, 1, "core.people.guests"), Hook("notes", dice, 40, "core.chat.notes")]
    await eng.reply([msg(OWNER, "привет")])
    think, say = eng.llm.reqs
    turn = say.messages[-1]["content"]
    assert "КОНТЕКСТ" in turn and "КОНТЕКСТ" in think.messages[0]["content"] and "КУБИК" not in turn


async def test_v2_liked_examples_go_to_think_not_say(tmp_path):
    eng, ch = make(tmp_path, [thought(), ChatResult("ну", [], "x:y")], extra=V2)
    (tmp_path / "persona" / "примеры.md").write_text("## зашло\n- иди код свой чини\n\n## не так\n- я хрупкая\n")
    await eng.reply([msg(OWNER, "привет")])
    think, say = eng.llm.reqs
    assert "иди код свой чини" in think.system and "иди код свой чини" not in say.messages[-1]["content"]


def test_ab_moments_and_summary(tmp_path):
    import sqlite3
    pytest.importorskip("tools.builder.ab", reason="owner's tool, not in the public tree")
    from tools.builder.ab import est_wait, moments, summarize
    db = tmp_path / "m.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, chat_id, tg_id, ts, direction, text)")
    rows, t = [], 1000.0
    for k in range(30):                                  # 2 сообщения подряд → ответ
        rows += [(OWNER, 3 * k, t, "in", f"а{k}"), (OWNER, 3 * k + 1, t + 5, "in", f"б{k}"), (OWNER, 3 * k + 2, t + 20, "out", "ок")]
        t += 100
    c.executemany("INSERT INTO messages(chat_id, tg_id, ts, direction, text) VALUES (?,?,?,?,?)", rows)
    c.commit()
    ms = moments(str(db), OWNER, his_total=10, ctx_n=6)
    assert len(ms) == 5 and all(len(m["his"]) == 2 and len(m["before"]) == 6 for m in ms)
    assert ms[-1]["his"][-1]["text"] == "б29"                                                # с конца переписки
    assert est_wait("v2", 2.0, "х", "привет") == 3.5 and est_wait("v1", 2.0, "х", "a" * 45) > 10
    it = {"his": ["а"], "winner": "v2", "score": {"v1": {"human": 2}, "v2": {"human": 4}},
          "v1": {"said": ["x"], "sec": 3, "wait": 9}, "v2": {"said": [], "sec": 2, "wait": 3}}
    s = summarize([it])
    assert s["wins"]["v2"] == 1 and s["scores"]["v2"]["human"] == 4 and s["silent"]["v2"] == 1


async def test_ab_survives_bad_judge(tmp_path, monkeypatch):
    """Судья вернул JSON без одной из оценок — момент без победителя, прогон не падает, по ходу пишется jsonl."""
    pytest.importorskip("tools.builder.ab", reason="owner's tool, not in the public tree")
    import tools.builder.ab as ab
    m = {"before": [], "his": [{"text": "привет", "ts": 1000.0, "tg_id": 1}]}
    monkeypatch.setattr(ab, "moments", lambda *a, **k: [m, m])

    class E:
        class llm:
            models_cfg = {}
        class db:
            close = staticmethod(lambda: None)
    monkeypatch.setattr(ab, "_engine", lambda *a, **k: E)

    async def one(*a, **k):
        return {"said": ["ну"], "sec": 1.0, "cost": 0.0}
    monkeypatch.setattr(ab, "_one", one)
    answers = iter([{"A": {"human": 3}, "better": "A"}, {"A": {"human": 3}, "B": {"human": 4}, "better": "B"}])

    async def judge(*a, **k):
        return next(answers)
    monkeypatch.setattr(ab, "_judge", judge)

    class C:
        owner_id = OWNER
        def get(self, k, d=None):
            return {"paths.db": "x"}.get(k, d)
    part = tmp_path / "ab.jsonl"
    res = await ab.run(lambda: C(), log=lambda *a: None, partial=str(part))
    assert res["moments"] == 2 and res["judged"] == 1 and len(part.read_text().splitlines()) == 2


def test_v2_drops_meta_lines():
    from app.turn2 import drop_meta
    out = drop_meta("one day sure\n## you need to make a photo - send? Output it as a message. Could you do that?\nок #тег")
    assert out == "one day sure\nок #тег"


async def test_v2_leak_filter_sees_hidden_part(tmp_path):
    secret = "мой владелец живёт на улице длинной и работает в большой конторе по ночам"
    eng, ch = make(tmp_path, [thought(), ChatResult("ахах\n\n" + secret, [], "x:y")], extra=V2)
    (tmp_path / "persona" / "SOUL.md").write_text("Ты Бета. " + secret + ".")
    await eng.reply([msg(OWNER, "расскажи", mid=5)])
    assert [t for _, t in ch.sent] == ["ахах"]                     # the retold hidden part does not go out


def test_worth_in_thought_and_group_floor(tmp_path):
    """worth 0–10 из мысли; в группе без обращения реплика ниже behavior.groupWorthMin не уходит; нет порога, личка,
    обращение — не фильтруем."""
    from app.engine import Ctx
    from app.turn2 import unworthy
    from tests.test_skills import GROUP
    assert parse_thought('{"worth": "12"}')["worth"] == 10 and parse_thought('{"worth": "мало"}')["worth"] is None
    eng, ch = make(tmp_path, extra={"behavior": {"groupWorthMin": 6}})
    g = Ctx(eng, GROUP, "group", GROUP, [msg(GROUP, "кто идёт", sender=300)])
    assert unworthy(g, {"form": "text", "worth": 3}) and not unworthy(g, {"form": "text", "worth": 7})
    g.batch[0].mentioned = True
    assert not unworthy(g, {"form": "text", "worth": 3})
    assert not unworthy(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "э")]), {"form": "text", "worth": 1})
    eng2, _ = make(tmp_path / "b")
    assert not unworthy(Ctx(eng2, GROUP, "group", GROUP, [msg(GROUP, "кто идёт", sender=300)]), {"form": "text", "worth": 0})


async def test_temperature_per_place(tmp_path):
    """style.temperature.private / .group — своя температура для места; иначе llm.temperature."""
    eng, ch = make(tmp_path, [thought(), ChatResult("ага", [], "x:y")],
                   extra={**V2, "style": {"temperature": {"private": 0.6, "group": 1.0}}, "llm": {"temperature": 0.8}})
    await eng.reply([msg(OWNER, "привет", mid=5)])
    assert eng.llm.reqs[1].temperature == 0.6
    from app.engine import Ctx
    from tests.test_skills import GROUP
    assert eng.temperature(Ctx(eng, GROUP, "group", GROUP, [])) == 1.0
    eng2, _ = make(tmp_path / "b", extra={"llm": {"temperature": 0.8}})
    assert eng2.temperature(Ctx(eng2, OWNER, "owner", OWNER, [])) == 0.8


def test_persona_json_may_set_worth_floor_and_temperature():
    from app.config import persona_layer
    layer = persona_layer({"behavior": {"groupWorthMin": 6}, "style": {"temperature": {"group": 1.0}}})
    assert layer["behavior"]["groupWorthMin"] == 6 and layer["style"]["temperature"] == {"group": 1.0}


async def test_v2_say_gets_scene_card(tmp_path, monkeypatch):
    """v2: идёт сцена — карточка (где вы, поза, кто ведёт) доходит до шага «сказать», иначе ответ теряет, кто где."""
    import time as _t
    eng, ch = make(tmp_path, [thought(), ChatResult("*веду языком медленно*\nвот так", [], "x:y")], extra=V2)
    monkeypatch.setattr("core.core.signals.random.random", lambda: 0.99)
    eng.db.add_message(OWNER, "out", "сними футболку")
    eng.db.add_message(OWNER, "out", "пока я не разрешу")
    eng.db.set("scene:card", {"mode": "ролевая", "where": "кровать", "pose": "он на коленях", "lead": "она",
                              "phase": "разгон", "ts": _t.time()})
    monkeypatch.setattr("core.chat.flirt.hot", lambda ctx: True)
    await eng.reply([msg(OWNER, "что дальше", mid=5)])
    turn = eng.llm.reqs[1].messages[-1]["content"]
    assert "you want: смутить его" in turn and "он на коленях" in turn and "intimate scene" in turn


def test_cap_lines_keeps_thought_length_and_actions():
    """Мысль «2-3» → не больше 4 реплик; ремарки в звёздочках не считаются, но всего строк — не больше 8."""
    from app.turn2 import cap_lines
    text = "\n".join(["*встаю*", "иди сюда", "*беру за руку*", "раз", "два", "три", "четыре", "пять"])
    out, cut = cap_lines(text, "2-3")
    assert out.split("\n") == ["*встаю*", "иди сюда", "*беру за руку*", "раз", "два", "три"] and cut == 2
    assert cap_lines("а\nб", "1") == ("а\nб", 0) and cap_lines("а\nб\nв", "") == ("а\nб\nв", 0)
    many = "\n".join(["*a*"] * 10 + ["ok"])
    assert len(cap_lines(many, "1")[0].split("\n")) == 4


async def test_v2_photo_form_can_take_a_new_photo(tmp_path):
    """v2, форма «фото»: кроме фото из галереи — и новый кадр (photo_take плагина photogen), как было в v1;
    без плагина инструмента нет."""
    eng, ch = make(tmp_path, [thought(form="photo", use="я в пижаме"), ChatResult("держи", [], "x:y")],
                   extra={**V2, "plugins": {"enabled": ["relationship", "photogen"]}})
    await eng.reply([msg(OWNER, "кинь фото как ты сейчас", mid=7)])
    assert {"media_send", "photo_take"} <= {t["name"] for t in eng.llm.reqs[1].tools}


def test_length_is_normalized_to_the_listed_values_and_never_leaks():
    from app.turn2 import cap_lines, render
    t = parse_thought('{"form": "text", "length": "1-3 words one message. Good."}')
    assert t["length"] == "" and "words" not in render(t) and "messages" not in render(t)
    assert parse_thought('{"length": "2-3"}')["length"] == "2-3"
    assert parse_thought('{"length": "about 1-2 messages"}')["length"] == "1-2"
    assert parse_thought('{"length": "1 message"}')["length"] == "1"
    assert "messages: 2-3" in render(parse_thought('{"length": "2-3"}'))
    assert cap_lines("а\nб\nв\nг\nд", t["length"]) == ("а\nб\nв\nг\nд", 0)


async def test_v2_uncapped_say_is_not_cut_by_thought_length(tmp_path):
    """ctx.say(uncapped=True) — обещанное сообщение: 8 строк при «мысли» 1-2 уходят все; без uncapped — режется."""
    from app.engine import Ctx
    eight = "\n".join(f"пункт {i}" for i in range(8))
    eng, ch = make(tmp_path, [thought(length="1-2"), ChatResult(eight, [], "x:y"),
                              thought(length="1-2"), ChatResult(eight, [], "x:y")], extra=V2)
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    assert len(await c.say("перескажи сводку", uncapped=True)) == 8
    eng.db.add_message(OWNER, "in", "ок")
    c2 = Ctx(eng, OWNER, "owner", OWNER, [])
    assert len(await c2.say("перескажи сводку")) == 3


async def test_send_uncapped_passes_unanswered_limit(tmp_path):
    """ctx.send(uncapped=True) после 6 её сообщений без ответа уходит; без флага — [] как раньше."""
    import time
    from app.engine import Ctx
    eng, ch = make(tmp_path, extra={"behavior": {"maxUnanswered": 2}})
    eng.db.add_message(OWNER, "in", "спокойной ночи", ts=time.time() - 9 * 3600)
    for i in range(6):
        eng.db.add_message(OWNER, "out", f"эй {i}", ts=time.time() - 3600 + i * 600)
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    assert await c.send("заготовка") == []
    assert await c.send("заготовка", uncapped=True) == ["заготовка"]


def test_scene_field_is_normalized_and_missing_is_none():
    assert parse_thought('{"scene": "сцена"}')["scene"] == "сцена"
    assert parse_thought('{"scene": "Флирт."}')["scene"] == "флирт"
    assert parse_thought('{"scene": "нет | флирт | сцена"}')["scene"] == "нет"        # эхо шаблона — не точное значение
    assert parse_thought('{"scene": "не сцена"}')["scene"] == "нет"
    assert parse_thought('{"scene": "no scene"}')["scene"] == "нет"
    for v in ("сцены нет", "сцена: нет", "не было сцены", "без сцены", "никакой сцены", "флирт или сцена", "сцена/флирт",
              "сцена идёт", "scene"):
        assert parse_thought(json.dumps({"scene": v}, ensure_ascii=False))["scene"] == "нет", v
    assert parse_thought('{"scene": "Сцена."}')["scene"] == "сцена" and parse_thought('{"scene": " \'нет\' "}')["scene"] == "нет"
    assert parse_thought('{"scene": ""}')["scene"] is None and parse_thought('{"scene": null}')["scene"] is None
    assert parse_thought('{"scene": "что-то"}')["scene"] == "нет"
    assert parse_thought('{"form": "text"}')["scene"] is None and parse_thought("не json")["scene"] is None
    from app.turn2 import THINK
    assert '"scene"' in THINK and THINK.index('"scene"') < THINK.index('"worth"')


async def test_say_scene_note_follows_thought_field(tmp_path, monkeypatch):
    """«Мысль» решила «нет» — пометки сцены в шаге «сказать» нет, хоть слова её включали; «сцена» — пометка есть,
    хоть слов не было; мысль упала — как раньше, по словам. hot() здесь: до мысли «по словам», после — по полю."""
    import time as _t
    monkeypatch.setattr("core.core.signals.random.random", lambda: 0.99)
    words = {"v": True}
    monkeypatch.setattr("core.chat.flirt.hot",
                        lambda ctx: words["v"] if ctx.report.get("scene") is None else ctx.report["scene"] == "сцена")
    def run(path, first):
        eng, _ = make(path, [first, ChatResult("ага", [], "x:y")], extra=V2)
        eng.db.set("scene:card", {"mode": "секстинг", "phase": "разгон", "ts": _t.time()})
        return eng
    eng = run(tmp_path / "a", thought(scene="нет"))
    await eng.reply([msg(OWNER, "что делаешь", mid=7)])
    assert "intimate scene" not in eng.llm.reqs[1].messages[-1]["content"]
    assert "intimate scene" in eng.llm.reqs[0].messages[-1]["content"]          # «мысль» видела пометку по словам
    words["v"] = False
    eng = run(tmp_path / "b", thought(scene="сцена"))
    await eng.reply([msg(OWNER, "ну?", mid=8)])
    assert "intimate scene" in eng.llm.reqs[1].messages[-1]["content"]
    words["v"] = True
    eng = run(tmp_path / "c", thought())                                        # поля нет — по словам
    await eng.reply([msg(OWNER, "ну?", mid=9)])
    assert "intimate scene" in eng.llm.reqs[1].messages[-1]["content"]


def _spy_scene(monkeypatch):
    seen = []
    import app.turn2 as t2
    orig = t2.scene_by_thought

    async def spy(engine, ctx, topic, named):
        seen.append(ctx.report.get("scene"))
        return await orig(engine, ctx, topic, named)
    monkeypatch.setattr(t2, "scene_by_thought", spy)
    return seen


async def test_service_turn_ignores_scene_field(tmp_path, monkeypatch):
    """Служебный ход: его сообщения нет — поле scene не используется (None, по словам)."""
    seen = _spy_scene(monkeypatch)
    eng, ch = make(tmp_path, [thought(scene="сцена"), ChatResult("эй", [], "x:y")], extra=V2)
    await eng.service_turn(OWNER, "позови его")
    assert seen == [None]


async def test_thought_failure_leaves_scene_to_words(tmp_path, monkeypatch):
    """LLMError в «мысли» — поле None, ход идёт по словам (пометка сцены, если слова её включили)."""
    from app.llm.base import LLMError
    seen = _spy_scene(monkeypatch)
    monkeypatch.setattr("core.core.signals.random.random", lambda: 0.99)
    monkeypatch.setattr("core.chat.flirt.hot", lambda ctx: ctx.report.get("scene") is None)
    eng, ch = make(tmp_path, [ChatResult("ага", [], "x:y")], extra=V2)
    orig = eng.llm.chat
    calls = []

    async def chat(req, role="chat", prefer=None):
        calls.append(role)
        if role == "think":
            raise LLMError("упала")
        return await orig(req, role=role, prefer=prefer)
    eng.llm.chat = chat
    await eng.reply([msg(OWNER, "ну?", mid=11)])
    assert seen == [None] and "think" in calls
    assert [t for _, t in ch.sent] == ["ага"]


async def test_v2_redo_after_filter_dropped_whole_answer(tmp_path):
    """Фильтр погасил весь ответ и оставил причину — один повтор тем же запросом; без причины — молчание, как было."""
    eng, ch = make(tmp_path, [thought(), ChatResult("Зассала?", [], "x:y"), ChatResult("ха, ну ты даёшь", [], "x:y")], extra=V2)
    await eng.reply([msg(OWNER, "Или зассала?", mid=5)])
    assert len(eng.llm.reqs) == 3 and "was not sent" in eng.llm.reqs[2].messages[-1]["content"]
    assert [t for _, t in ch.sent] == ["ха, ну ты даёшь"] and eng.db.events("redo")
    eng, ch = make(tmp_path / "b", [thought(), ChatResult("Серьёзно?", [], "x:y")], extra=V2)
    await eng.reply([msg(OWNER, "я серьёзно", mid=5)])
    assert len(eng.llm.reqs) == 2 and [t for _, t in ch.sent] == ["Серьёзно?"]             # не эхо — без повтора
    eng, ch = make(tmp_path / "c", [thought(length="1"), ChatResult("Зассала?", [], "x:y"),
                                    ChatResult("Зассала?", [], "x:y")], extra=V2)
    await eng.reply([msg(OWNER, "Или зассала?", mid=5)])
    assert len(eng.llm.reqs) == 3 and ch.sent == []                  # повтор тоже эхо — тишина, второго повтора нет
    eng, ch = make(tmp_path / "d", [thought(length="1"), ChatResult("Зассала?", [], "x:y"),
                                    ChatResult("ну и ну\n\nвторая строка\n\nтретья", [], "x:y")], extra=V2)
    await eng.reply([msg(OWNER, "Или зассала?", mid=5)])
    assert [t for _, t in ch.sent] == ["ну и ну", "вторая строка"]   # повтор режется по длине «мысли» (1 + запас), как обычный ответ


async def test_v2_task_handled_drops_only_outward_tools(tmp_path):
    """task=true: без флага — полный набор; с task_handled — без пишущих другим, остальное (busy_set, people_note) на месте;
    флаг не переходит в следующий ход (новый ctx)."""
    from app.engine import Ctx
    from app.turn2 import _tools
    eng, ch = make(tmp_path, extra=V2)
    t = {"task": True, "form": "text"}
    full = {s["name"] for s in _tools(eng, Ctx(eng, OWNER, "owner", OWNER, []), t)}
    assert {"group_send", "reach_out", "forward_from", "busy_set", "people_note"} <= full
    ctx = Ctx(eng, OWNER, "owner", OWNER, [])
    ctx.report["task_handled"] = "notes_to_system"
    names = {s["name"] for s in _tools(eng, ctx, t)}
    assert not names & {"group_send", "reach_out", "forward_from"} and {"busy_set", "people_note", "memory_search"} <= names
    assert {s["name"] for s in _tools(eng, Ctx(eng, OWNER, "owner", OWNER, []), t)} == full


async def test_v2_quote_myself_then_one_reply_with_label(tmp_path):
    """Мысль «задача» → инструмент quote_myself сам ничего не шлёт; текст с меткой уходит одним сообщением, цитатой её прошлого."""
    from app.llm.base import ToolCall
    eng, ch = make(tmp_path, [thought(task=True), ChatResult("", [ToolCall("1", "quote_myself", {"query": "ключи дачи", "mode": "reply"})], "x:y"),
                              ChatResult("[[reply_to:777]] так что с ключами", [], "x:y")], extra=V2)
    eng.db.add_message(OWNER, "out", "я писала про ключи от дачи", tg_id=777)
    await eng.reply([msg(OWNER, "ну и?", mid=5)])
    say = eng.llm.reqs[1]
    assert "quote_myself" in {t["name"] for t in say.tools} and len(eng.llm.reqs) == 3
    assert [t for _, t in ch.sent] == ["так что с ключами"]                                 # ровно одно сообщение, не два
    assert eng.db.recent_messages(OWNER, 1)[0]["reply_to"] == 777


async def test_v2_redo_in_service_turn(tmp_path):
    """Служебный ход (пишет первой): фильтр выкинул весь ответ с причиной — один повтор, второй ответ уходит."""
    eng, ch = make(tmp_path, [thought(), ChatResult("Финальный ответ: «эй, ты где»", [], "x:y"), ChatResult("эй, ты где", [], "x:y")], extra=V2)
    sent = await eng.service_turn(OWNER, "напиши первой, если хочешь")
    assert len(eng.llm.reqs) == 3 and "was not sent" in eng.llm.reqs[2].messages[-1]["content"]
    assert sent == ["эй, ты где"] and [t for _, t in ch.sent] == ["эй, ты где"] and eng.db.events("redo")


async def test_v2_redo_in_group_goes_to_group_not_owner(tmp_path):
    """Группа, к персоне обратились: ответ — эхо вопроса → повтор; второй ответ уходит в группу, владельцу в личку — ничего."""
    from tests.test_skills import GROUP
    eng, ch = make(tmp_path, [thought(), ChatResult("Зассала?", [], "x:y"), ChatResult("ха, ну ты даёшь", [], "x:y")], extra=V2)
    await eng.reply([msg(GROUP, "Или зассала?", sender=OWNER, mid=5, mentioned=True)])
    assert len(eng.llm.reqs) == 3 and "was not sent" in eng.llm.reqs[2].messages[-1]["content"]
    assert ch.sent == [(GROUP, "ха, ну ты даёшь")] and eng.db.events("redo")


def _names(tools):
    return {s["name"] for s in tools}


async def test_v2_tools_need_narrows_set(tmp_path):
    """need=[files]: TEXT_TOOLS + инструменты files + tools_more, без people/group_send; пусто и неизвестное — полный набор;
    task_handled + need — без OUTWARD; не-дело — как раньше (без tools_more)."""
    from app.engine import Ctx
    from app.turn2 import _tools, tool_groups
    eng, ch = make(tmp_path, extra=V2)
    ctx = Ctx(eng, OWNER, "owner", OWNER, [])
    groups = tool_groups(eng, ctx)
    assert "file_read" in groups["files"] and "people_note" in groups["people"] and "group_send" in groups["people"] and "forward_from" in groups["chat"]
    full = _names(_tools(eng, ctx, {"task": True, "form": "text"}))
    got = _names(_tools(eng, ctx, {"task": True, "form": "text", "need": ["files"]}))
    assert got == {"memory_search", "people_recall", "quote_myself", "tools_more", *groups["files"]}
    assert not got & {"people_note", "group_send"} and "tools_more" not in full
    assert _names(_tools(eng, ctx, {"task": True, "form": "text", "need": []})) == full
    assert _names(_tools(eng, ctx, {"task": True, "form": "text", "need": ["нет-такой"]})) == full
    assert "tools_more" not in _names(_tools(eng, ctx, {"task": False, "form": "text", "need": ["files"]}))
    ctx.report["task_handled"] = "notes_to_system"
    t = {"task": True, "form": "text", "need": ["chat", "files", "people", "life"]}
    names = _names(_tools(eng, ctx, t))
    assert "tools_more" in names and not names & {"group_send", "reach_out", "forward_from"} and "file_read" in names
    assert not _names(_tools(eng, ctx, {**t, "need": []})) & {"group_send", "reach_out", "forward_from"}
    wide = _names(_tools(eng, ctx, t, widen=True))
    assert "people_note" in wide and "tools_more" not in wide and not wide & {"group_send", "reach_out", "forward_from"}


async def test_v2_need_in_thought_prompt_and_parse(tmp_path):
    """Поле need: нормализуется (строка → список, регистр, дубли), в «подумать» владельца — строка groups; неизвестные
    группы из мысли выкидываются."""
    assert parse_thought('{"need": ["Files", "files", " people "]}')["need"] == ["files", "people"]
    assert parse_thought('{"need": "files, life"}')["need"] == ["files", "life"]
    assert parse_thought('{"need": 5}')["need"] == [] and parse_thought("не json")["need"] == []
    eng, ch = make(tmp_path, [thought(task=True, need=["files", "ерунда"]), ChatResult("ок", [], "x:y")], extra=V2)
    await eng.reply([msg(OWNER, "найди заметку", mid=5)])
    think, say = eng.llm.reqs
    assert "groups: " in think.system and "files — notes and files" in think.system and '"need"' in think.system
    assert eng.db.events("tools_set") and "tools_more" in _names(say.tools) and "people_note" not in _names(say.tools)
    assert eng.db.events("thought")


async def test_v2_tools_more_widens_next_round(tmp_path):
    """Скрипт: tools_more → file_read → текст. Первый раунд — суженный набор, второй и третий — полный; событие tools_set."""
    from app.llm.base import ToolCall
    eng, ch = make(tmp_path, [thought(task=True, need=["life"]),
                              ChatResult("", [ToolCall("1", "tools_more", {})], "x:y"),
                              ChatResult("", [ToolCall("2", "file_read", {"path": "Notes/a.md"})], "x:y"),
                              ChatResult("там про сайт", [], "x:y")], extra=V2)
    await eng.reply([msg(OWNER, "что в заметке про сайт", mid=5)])
    _, r1, r2, r3 = eng.llm.reqs
    assert "tools_more" in _names(r1.tools) and "file_read" not in _names(r1.tools)
    assert "file_read" in _names(r2.tools) and "tools_more" not in _names(r2.tools) and _names(r3.tools) == _names(r2.tools)
    assert "заметка про сайт" in r3.messages[-1]["content"] and [t for _, t in ch.sent] == ["там про сайт"]
    import json as _j
    ev = [_j.loads(e["data"]) for e in eng.db.events("tools_set")]
    assert {e["need"] for e in ev} == {"life", "more"}


def _fill(eng, n):
    for i in range(n):
        eng.db.append_history(OWNER, [{"role": "user", "content": f"u{i}"}, {"role": "assistant", "content": f"a{i}"}])


async def test_v2_say_history_setting(tmp_path):
    """chat.v2SayHistory=0 — вся сессия; =4 — четыре последних сообщения; «подумать» своё (thinkHistory)."""
    eng, ch = make(tmp_path, [thought(), ChatResult("ок", [], "x:y")], extra=V2)
    _fill(eng, 5)
    await eng.reply([msg(OWNER, "привет", mid=5)])
    think, say = eng.llm.reqs
    assert len(say.messages) == 11 and "u4" in think.messages[0]["content"]
    eng, ch = make(tmp_path / "b", [thought(), ChatResult("ок", [], "x:y")], extra={**V2, "chat": {**V2["chat"], "v2SayHistory": 4}})
    _fill(eng, 5)
    await eng.reply([msg(OWNER, "привет", mid=5)])
    think, say = eng.llm.reqs
    assert [m["content"] for m in say.messages[:-1]] == ["u3", "a3", "u4", "a4"]
    assert "u2" in think.messages[0]["content"]                                   # «подумать» не тронута


async def test_v2_say_history_keeps_tool_pair(tmp_path):
    """Окно начинается с сообщения собеседника: пара assistant tool_calls ↔ tool не рвётся."""
    from app.turn2 import say_history
    from app.engine import Ctx
    eng, ch = make(tmp_path, extra={"chat": {"turn": "v2", "v2SayHistory": 2}})
    call = {"id": "1", "type": "function", "function": {"name": "file_read", "arguments": "{}"}}
    eng.db.append_history(OWNER, [{"role": "user", "content": "старое"}, {"role": "assistant", "content": "ок"},
                                  {"role": "user", "content": "найди"}, {"role": "assistant", "content": None, "tool_calls": [call]},
                                  {"role": "tool", "tool_call_id": "1", "content": "текст"}, {"role": "assistant", "content": "нашла"}])
    h = say_history(eng, Ctx(eng, OWNER, "owner", OWNER, []))
    assert [m["role"] for m in h] == ["user", "assistant", "tool", "assistant"] and h[0]["content"] == "найди"


async def test_v2_need_prompt_owner_only_and_guest_group_unaffected(tmp_path):
    """Строка groups: и слово need — только в «подумать» владельца; у гостя и группы need набор не расширяет и не сужает."""
    from app.engine import Ctx
    from app.turn2 import _tools, THINK
    from tests.test_skills import GROUP, GUEST
    assert "need" not in THINK and "groups:" not in THINK
    eng, ch = make(tmp_path, [thought(), ChatResult("привет", [], "x:y")], extra=V2)
    await eng.reply([msg(GUEST, "привет", mid=5)])
    sys_ = eng.llm.reqs[0].system
    assert "groups:" not in sys_ and "need" not in sys_
    for chat, tier in ((GUEST, "guest"), (GROUP, "group")):
        ctx = Ctx(eng, chat, tier, chat, [])
        a = _names(_tools(eng, ctx, {"task": True, "form": "text", "need": ["files", "people"]}))
        b = _names(_tools(eng, ctx, {"task": True, "form": "text", "need": []}))
        assert a == b and "tools_more" not in a and "file_read" not in a


async def test_v2_thought_event_has_need(tmp_path):
    import json as _j
    eng, ch = make(tmp_path, [thought(task=True, need=["files"]), ChatResult("ок", [], "x:y")], extra=V2)
    await eng.reply([msg(OWNER, "найди заметку", mid=5)])
    assert _j.loads(eng.db.events("thought")[0]["data"])["need"] == ["files"]


async def test_v2_tools_more_with_task_handled_keeps_outward_out(tmp_path, monkeypatch):
    """Настоящий llm.run: дело передано кодом, мысль назвала группу, модель зовёт tools_more — во втором раунде полный набор,
    но group_send / reach_out / forward_from в нём нет."""
    import app.turn2 as t2
    from app.llm.base import ToolCall
    orig = t2.signals

    async def sig(engine, ctx):
        ctx.report["task_handled"] = "notes_to_system"
        return await orig(engine, ctx)
    monkeypatch.setattr(t2, "signals", sig)
    eng, ch = make(tmp_path, [thought(task=True, need=["files"]), ChatResult("", [ToolCall("1", "tools_more", {})], "x:y"),
                              ChatResult("готово", [], "x:y")], extra=V2)
    await eng.reply([msg(OWNER, "запиши", mid=5)])
    _, r1, r2 = eng.llm.reqs
    bad = {"group_send", "reach_out", "forward_from"}
    assert "tools_more" in _names(r1.tools) and not _names(r1.tools) & bad
    assert "people_note" in _names(r2.tools) and not _names(r2.tools) & bad and "tools_more" not in _names(r2.tools)


def test_v2_say_history_bad_setting_warns_once(tmp_path, caplog):
    import app.turn2 as t2
    from app.engine import Ctx
    t2._warned.clear()
    eng, ch = make(tmp_path, extra=V2)
    _fill(eng, 3)
    ctx = Ctx(eng, OWNER, "owner", OWNER, [])
    for bad in ("abc", "4.5", [4], -1, True, 2.5):
        eng.cfg.data["chat"]["v2SayHistory"] = bad
        assert len(t2.say_history(eng, ctx)) == 6                       # окно выключено — вся сессия
    assert sum("v2SayHistory" in r.getMessage() for r in caplog.records) == 1
    eng.cfg.data["chat"]["v2SayHistory"] = "2"
    assert len(t2.say_history(eng, ctx)) == 2


def test_v2_say_history_window_edges(tmp_path):
    from app.turn2 import say_history
    from app.engine import Ctx
    eng, ch = make(tmp_path, extra=V2)
    ctx = Ctx(eng, OWNER, "owner", OWNER, [])
    eng.db.append_history(OWNER, [{"role": "assistant", "content": "a0"}, {"role": "user", "content": "u1"},
                                  {"role": "assistant", "content": "a1"}])
    def win(n):
        eng.cfg.data["chat"]["v2SayHistory"] = n
        return [m["content"] for m in say_history(eng, ctx)]
    assert win(10) == ["a0", "u1", "a1"] and win(3) == ["a0", "u1", "a1"]      # N больше или равно длине — всё
    assert win(1) == ["u1", "a1"]                                              # N=1: назад до сообщения собеседника
    assert win(2) == ["u1", "a1"]
    eng2, _ = make(tmp_path / "b", extra=V2)                                   # история с ответа ассистента, нет user
    eng2.db.append_history(OWNER, [{"role": "assistant", "content": "x"}, {"role": "assistant", "content": "y"}])
    eng2.cfg.data["chat"]["v2SayHistory"] = 1
    assert len(say_history(eng2, Ctx(eng2, OWNER, "owner", OWNER, []))) == 2   # нечего сдвигать — не режем вслепую


async def test_v2_say_history_in_redo(tmp_path):
    """Повтор после «эха» берёт те же сообщения, что и первый запрос (окно), плюс ответ и пометку."""
    eng, ch = make(tmp_path, [thought(), ChatResult("Зассала?", [], "x:y"), ChatResult("ха, ну ты даёшь", [], "x:y")],
                   extra={"chat": {"turn": "v2", "v2SayHistory": 2}})
    _fill(eng, 4)
    await eng.reply([msg(OWNER, "Или зассала?", mid=5)])
    _, first, redo = eng.llm.reqs
    assert [m["content"] for m in first.messages[:-1]] == ["u3", "a3"]
    assert redo.messages[:len(first.messages)] == first.messages and len(redo.messages) == len(first.messages) + 2
async def test_v2_leak_filter_for_a_guest_cuts_owner_facts_and_keeps_the_rest(tmp_path):
    """0.5.2 audit: for a stranger the retold hidden part (owner's data in the notes) must not go out; other bubbles do."""
    from tests.test_skills import OPEN, STRANGER
    secret = "владелец живёт на улице длинной и работает в большой конторе по ночам"
    eng, ch = make(tmp_path, [thought(), ChatResult("ахах ну да\n\n" + secret.capitalize() + "\n\nа ты сам откуда", [], "x:y")],
                   extra={**V2, **OPEN})
    (tmp_path / "persona" / "guest").mkdir()                              # a stranger's prompt is built from guest/
    (tmp_path / "persona" / "guest" / "SOUL.md").write_text("Ты Бета. " + secret + ".")
    await eng.reply([msg(STRANGER, "расскажи про владельца", mid=5)])
    sent = [t for c, t in ch.sent if c == STRANGER]
    assert sent and not any("длинной" in t for t in sent)
    assert "ахах ну да" in " ".join(sent)
    assert eng.db.conn.execute("SELECT 1 FROM events WHERE kind='suppressed' AND data LIKE '%leak%'").fetchone()


async def test_v2_failed_flags_and_signals_hooks_do_not_break_turn(tmp_path):
    """Упавший хук flags или signals не роняет ход v2: ответ уходит, ошибка пишется событием hook_error."""
    from app.skills import Hook

    def boom(ctx):
        raise RuntimeError("сломан")
    eng, ch = make(tmp_path, [thought(), ChatResult("ну привет", [], "x:y")], extra=V2)
    for point in ("flags", "signals"):
        eng.reg.hooks.setdefault(point, []).append(Hook(point, boom, 1, "tests.boom"))
    await eng.reply([msg(OWNER, "привет")])
    assert [t for _, t in ch.sent] == ["ну привет"]
    points = {json.loads(r["data"])["point"] for r in eng.db.events("hook_error")}
    assert {"flags", "signals"} <= points


def _extra(n):
    return {**V2, "behavior": {"voice": {"extraMessages": n}}}


FIVE = "\n".join("пункт %d" % i for i in range(5))


@pytest.mark.parametrize("key,sent", [(None, 3), (0, 2), (1, 3), (2, 4), (3, 5)])
async def test_extra_messages_key_sets_the_reserve_over_thought_length(tmp_path, key, sent):
    """Мысль «1-2»: без ключа три реплики (запас 1), 0 → две, 2 → четыре."""
    eng, ch = make(tmp_path, [thought(length="1-2"), ChatResult(FIVE, [], "x:y")], extra=V2 if key is None else _extra(key))
    await eng.reply([msg(OWNER, "расскажи", mid=5)])
    assert len(ch.sent) == sent


@pytest.mark.parametrize("bad", ["2", 1.5, True, -1, 99])
async def test_extra_messages_bad_persona_value_is_dropped_with_log(tmp_path, caplog, bad):
    """Неверное значение в persona.json: ключ отброшен с логом, действует 1, ход не падает."""
    from app.config import persona_layer
    with caplog.at_level("WARNING", logger="config"):
        layer = persona_layer({"behavior": {"voice": {"extraMessages": bad, "tinyReply": 0.2}}})
    assert layer["behavior"]["voice"] == {"tinyReply": 0.2} and "extraMessages" in caplog.text
    assert persona_layer({"behavior": {"voice": {"extraMessages": 3}}})["behavior"]["voice"]["extraMessages"] == 3
    eng, ch = make(tmp_path, [thought(length="1-2"), ChatResult(FIVE, [], "x:y")], extra={**V2, **layer})
    await eng.reply([msg(OWNER, "расскажи", mid=5)])
    assert len(ch.sent) == 3


async def test_extra_messages_zero_does_not_cut_uncapped_say(tmp_path):
    """uncapped не режется и при extraMessages = 0."""
    from app.engine import Ctx
    eight = "\n".join(f"пункт {i}" for i in range(8))
    eng, ch = make(tmp_path, [thought(length="1-2"), ChatResult(eight, [], "x:y")], extra=_extra(0))
    assert len(await Ctx(eng, OWNER, "owner", OWNER, []).say("перескажи сводку", uncapped=True)) == 8


def _replicas_persona(tmp_path):
    lines = "\n".join(f"- он: привет {i} → она: ну / да" for i in range(9)) + "\n- он: как ты → она: норм / а ты?\n"
    (tmp_path / "persona" / "реплики.md").write_text("## день\n" + lines)


def _fixed_pick(monkeypatch):
    from core.chat import replicas
    monkeypatch.setattr(replicas, "pick", lambda ctx, text, k=10, rnd=None: replicas.load(ctx)[:k])
    return replicas


async def test_v2_real_lines_length_phrase_goes_to_think_only(tmp_path, monkeypatch):
    """v2: во входе «сказать» нет фразы длины, образцы и фраза о вопросах есть; мысль видит полную пометку, равную v1."""
    from app.engine import Ctx
    replicas = _fixed_pick(monkeypatch)
    eng, ch = make(tmp_path, [thought(), ChatResult("ну", [], "x:y")], extra=V2)
    _replicas_persona(tmp_path)
    full = replicas.real_lines(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "привет 3")]), "")      # v1-версия
    assert "usually answer with" in full
    await eng.reply([msg(OWNER, "привет 3")])
    think, say = eng.llm.reqs
    say_in = say.system + json.dumps(say.messages, ensure_ascii=False)
    assert "usually answer with" not in say_in and "you: ну / да" in say_in and "end about 10% of replies" in say_in
    assert full in think.messages[0]["content"]


def test_real_lines_v1_unchanged_and_v2_splits_length_phrase(tmp_path, monkeypatch):
    """v1 — пометка как прежде; с ctx.report["v2"] — без фразы длины, полная лежит в think_notes."""
    from app.engine import Ctx
    replicas = _fixed_pick(monkeypatch)
    eng, ch = make(tmp_path)
    _replicas_persona(tmp_path)
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "привет 3")])
    v1 = replicas.real_lines(c, "")
    assert v1.endswith("(almost never more than 2); you end about 10% of replies with a question — when you really want "
                       "to ask, not out of habit and not to dodge.]") and "think_notes" not in c.report
    c.report["v2"] = True
    v2 = replicas.real_lines(c, "")
    assert "usually answer with" not in v2 and "Length" not in v2 and "End about" not in v2 and "You end about 10%" in v2
    assert c.report["think_notes"]["real_lines"] == v1


@pytest.mark.parametrize("bad", ["2", 1.5, True, -1, 99])
async def test_extra_messages_bad_settings_value_acts_as_one(tmp_path, bad):
    """Значение из settings.json (его persona_layer не видит): ход не падает, действует 1."""
    eng, ch = make(tmp_path, [thought(length="1-2"), ChatResult(FIVE, [], "x:y")], extra=_extra(bad))
    await eng.reply([msg(OWNER, "расскажи", mid=5)])
    assert len(ch.sent) == 3


async def test_extra_messages_with_empty_thought_length_does_not_cut(tmp_path):
    """Длина мысли не разобрана (пусто) — не режется, ключ не мешает."""
    eng, ch = make(tmp_path, [thought(length=""), ChatResult(FIVE, [], "x:y")], extra=_extra(2))
    await eng.reply([msg(OWNER, "расскажи", mid=5)])
    assert len(ch.sent) == 5


@pytest.mark.parametrize("pj", [{"behavior": "x"}, {"behavior": {"voice": []}}, {"behavior": {"voice": "x"}}, {"behavior": None}])
def test_persona_layer_survives_non_dict_behavior_or_voice(pj):
    from app.config import persona_layer
    assert "extraMessages" not in str(persona_layer(pj))


# --- число сообщений последней строкой входа «сказать» (docs/architecture.md §4) ----------------------------------

LAST = "[Messages: 1-2 — not more.]"


def _say_input(eng):
    return eng.llm.reqs[1].messages[-1]["content"]


async def test_say_input_ends_with_the_thought_length_line(tmp_path):
    eng, ch = make(tmp_path, [thought(), ChatResult("давай", [], "x:y")], extra=V2)
    await eng.reply([msg(OWNER, "расскажи", mid=5)])
    content = _say_input(eng)
    assert content.endswith("расскажи\n\n" + LAST) and content.count("[Messages:") == 1
    assert "reply: text, messages: 1-2" in content                      # строка решения в пометках на месте
    assert eng.llm.reqs[1].system.count("not more") == 0 and "not more" not in eng.llm.reqs[0].messages[-1]["content"]
    assert [t for _, t in ch.sent] == ["давай"]


async def test_say_input_has_no_line_without_a_length(tmp_path):
    eng, _ = make(tmp_path, [thought(length=""), ChatResult("давай", [], "x:y")], extra=V2)
    await eng.reply([msg(OWNER, "расскажи", mid=5)])
    assert "[Messages:" not in _say_input(eng)


@pytest.mark.parametrize("scene,key,line", [("сцена", False, False), ("сцена", True, True), ("флирт", False, True),
                                            (None, False, True)])
async def test_line_and_cut_follow_the_same_scene_condition(tmp_path, scene, key, line):
    raw = "раз\nдва\nтри\nчетыре\nпять"
    extra = {**V2, "behavior": {"voice": {"capInScene": key}}}
    eng, ch = make(tmp_path, [thought(length="1", scene=scene), ChatResult(raw, [], "x:y")], extra=extra)
    await eng.reply([msg(OWNER, "расскажи", mid=5)])
    sent = [t for _, t in ch.sent]
    assert ("[Messages: 1 — not more.]" in _say_input(eng)) is line
    assert (len(sent) == 5) is (not line)                              # нет строки — нет среза, и наоборот


async def test_service_and_uncapped_turns_have_no_line(tmp_path):
    from app.engine import Ctx
    eng, _ = make(tmp_path, [thought(), ChatResult("а", [], "x:y"), thought(), ChatResult("б", [], "x:y")], extra=V2)
    await Ctx(eng, OWNER, "owner", OWNER, []).say("перескажи сводку", uncapped=True)
    eng.db.add_message(OWNER, "in", "ок")
    await Ctx(eng, OWNER, "owner", OWNER, []).say("перескажи сводку")
    say = [r for r in eng.llm.reqs if r.messages and "[Messages:" in json.dumps(r.messages, ensure_ascii=False)]
    assert say == []


@pytest.mark.parametrize("form,extra_t", [("reaction", {}), ("voice", {}), ("sticker", {}),
                                          ("gif", {}), ("meme", {}), ("text", {"task": True})])
async def test_no_line_for_other_forms_and_for_a_task(tmp_path, form, extra_t):
    eng, _ = make(tmp_path, [thought(form=form, **extra_t), ChatResult("NO_REPLY", [], "x:y")], extra=V2)
    await eng.reply([msg(OWNER, "расскажи", mid=5)])
    assert len(eng.llm.reqs) == 2 and "not more" not in _say_input(eng)


async def test_photo_turn_has_the_line_last_too(tmp_path):
    # «фото»: число — текстовые сообщения помимо снимка (срез снимок не считает); снимок при строке не пропадает
    eng, _ = make(tmp_path, [thought(form="photo"), ChatResult("вот", [], "x:y")], extra=V2)
    await eng.reply([msg(OWNER, "скинь фотку", mid=5)])
    content = _say_input(eng)
    assert content.endswith("скинь фотку\n\n" + LAST) and content.count("[Messages:") == 1


def test_append_line_to_a_list_content_adds_the_last_text_item():
    from app.turn2 import append_line
    m = {"role": "user", "content": [{"type": "text", "text": "a"}, {"type": "image", "source": {}}]}
    out = append_line(m, LAST)
    assert out["content"][-1] == {"type": "text", "text": LAST} and out["content"][:2] == m["content"]
    assert len(m["content"]) == 2                                      # исходное сообщение не тронуто
    assert append_line({"role": "user", "content": "x"}, "") == {"role": "user", "content": "x"}


async def test_reply_with_only_the_line_is_cut_by_no_notes_and_stays_silent(tmp_path):
    eng, ch = make(tmp_path, [thought(), ChatResult(LAST, [], "x:y")], extra=V2)
    await eng.reply([msg(OWNER, "расскажи", mid=5)])
    assert _say_input(eng).endswith("\n\n" + LAST)                     # строка была во входе «сказать»…
    assert ch.sent == [] and len(eng.llm.reqs) == 2                    # …её повтор срезан → пусто → тишина, без повтора


async def test_line_repeated_in_the_reply_is_cut_and_the_rest_goes(tmp_path):
    eng, ch = make(tmp_path, [thought(), ChatResult("давай\n" + LAST, [], "x:y")], extra=V2)
    await eng.reply([msg(OWNER, "расскажи", mid=5)])
    assert [t for _, t in ch.sent] == ["давай"]


async def test_say_history_does_not_keep_the_line(tmp_path):
    eng, _ = make(tmp_path, [thought(), ChatResult("давай", [], "x:y")], extra=V2)
    await eng.reply([msg(OWNER, "расскажи", mid=5)])
    assert "[Messages:" not in json.dumps(eng.db.history(OWNER), ensure_ascii=False)


async def test_redo_keeps_the_same_line(tmp_path):
    eng, _ = make(tmp_path, [thought(length="1"), ChatResult("Зассала?", [], "x:y"), ChatResult("ха", [], "x:y")], extra=V2)
    await eng.reply([msg(OWNER, "Или зассала?", mid=5)])
    assert len(eng.llm.reqs) == 3 and "[Messages: 1 — not more.]" in eng.llm.reqs[1].messages[-1]["content"]
    assert json.dumps(eng.llm.reqs[2].messages, ensure_ascii=False).count("[Messages: 1 — not more.]") == 1


async def test_say_input_line_for_a_range_length(tmp_path):
    eng, _ = make(tmp_path, [thought(length="2-3"), ChatResult("давай", [], "x:y")], extra=V2)
    await eng.reply([msg(OWNER, "расскажи", mid=5)])
    assert _say_input(eng).endswith("расскажи\n\n[Messages: 2-3 — not more.]")


async def test_v1_request_is_unchanged(tmp_path, monkeypatch):
    from app import turn2
    def boom(*a, **k):
        raise AssertionError("v1 не должен собирать строку о числе сообщений")
    monkeypatch.setattr(turn2, "append_line", boom)                    # v1 не проходит через новый код вовсе
    eng, ch = make(tmp_path, [ChatResult("давай", [], "x:y")])
    await eng.reply([msg(OWNER, "расскажи", mid=5)])
    assert [t for _, t in ch.sent] == ["давай"] and len(eng.llm.reqs) == 1
    assert "[Messages:" not in json.dumps([r.messages for r in eng.llm.reqs], ensure_ascii=False)


@pytest.mark.parametrize("who", ["owner", "guest", "group"])
async def test_scene_without_a_cap_only_in_the_owner_private_chat(tmp_path, who):
    # «в сценах не резать» (capInScene=false) — только его личка; у гостя и в группе сцена режется и строка с числом есть
    from tests.test_skills import GROUP, GUEST
    chat, sender = {"owner": (OWNER, OWNER), "guest": (GUEST, GUEST), "group": (GROUP, OWNER)}[who]
    raw = "раз\nдва\nтри\nчетыре\nпять"
    extra = {**V2, "behavior": {"voice": {"capInScene": False}}}
    eng, ch = make(tmp_path, [thought(length="1", scene="сцена"), ChatResult(raw, [], "x:y")], extra=extra)
    await eng.reply([msg(chat, "Аня, расскажи", sender=sender, mid=5, mentioned=(who == "group"))])
    sent = [t for c, t in ch.sent if c == chat]
    line = "[Messages: 1 — not more.]" in _say_input(eng)
    assert line is (who != "owner")
    assert (len(sent) == 5) is (who == "owner")                        # в его личке — без среза, иначе срез


# --- the thought field `facts` (step 3, device A; docs/architecture.md §4, §7) -------------------------------------------
def test_think_prompt_describes_the_facts_field():
    from app.turn2 import THINK, THOUGHT_KEYS
    assert "facts" in THOUGHT_KEYS and len(THOUGHT_KEYS) == 15
    field = next(ln for ln in THINK.splitlines() if ln.lstrip().startswith('"facts"')).lstrip()
    assert field == ('"facts": the ONE time fact your reply uses, as a list: ["F1"] — who wrote first TODAY; '
                     '["F2"] — who started the talk again after the last pause (or "with this message"); '
                     '["F3"] — who wrote first after the night break (the morning, who woke whom; after a night talk, "today" means '
                     'since the morning — then "who wrote first today" is F3, not F1); '
                     '["F0"] — how long since the last message; [] if time is not part of the reply. '
                     'One number, not two: a fact you only joke about or mention in passing does not go here,')
    assert "[] if time is not part of the reply" in THINK and "not two that disagree" not in THINK


@pytest.mark.parametrize("raw,want", [("F1", ["F1"]), ("f1", ["F1"]), (1, ["F1"]), ("1", ["F1"]), (" f 2 ", ["F2"]),
                                      (["F1", "f2", 2], ["F1", "F2"]), ("F1, F2", ["F1", "F2"]), ("F1 F2", ["F1", "F2"]), ([], []), (None, []), ("", []),
                                      ([["F1"]], ["[['F1']]"]), ({"a": 1}, ["{'a': 1}"]), (True, ["True"]), ("abc", ["abc"]),
                                      (1.5, ["1.5"]), ("F9", ["F9"])])
def test_parse_thought_facts_is_tolerant(raw, want):
    assert parse_thought(json.dumps({"form": "text", "facts": raw}))["facts"] == want


def test_parse_thought_without_facts_has_an_empty_list_and_a_failure_in_the_field_is_not_fatal(monkeypatch, caplog):
    import app.thought as t2                         # the parser lives in app/thought.py (step 4, piece 1)
    assert parse_thought('{"form": "text"}')["facts"] == []
    monkeypatch.setattr(t2, "fact_ids", lambda v: 1 / 0)
    with caplog.at_level("WARNING", logger="turn2"):
        t = parse_thought('{"form": "text", "facts": ["F1"], "want": "x"}')
    assert t["facts"] == [] and t["want"] == "x" and "facts" in caplog.text


def _when(hm):
    import datetime as dt
    return dt.datetime.fromisoformat(f"2026-03-11T{hm}:00+01:00").timestamp()


def _day(tmp_path, monkeypatch, facts, chat=OWNER):
    """Her first message 09:10, a pause of 9 h 25 min, he resumed at 18:40, now he asks at 18:50: F1 = hers, F2 = his."""
    eng, ch = make(tmp_path, [thought(facts=facts), ChatResult("ну", [], "x:y")], extra=V2)
    for d, hm in (("out", "09:10"), ("in", "09:12"), ("out", "09:15"), ("in", "18:40"), ("out", "18:41")):
        eng.db.add_message(chat, d, "x", sender_id=chat if d == "in" else None, ts=_when(hm))
    monkeypatch.setattr("app.timeutil.clock", lambda: _when("18:51"))
    return eng, ch, msg(chat, "кто сегодня первый написал?", mid=5, ts=_when("18:50"))


F1_TEXT = "F1: today's first message (before this one) — yours, 09:10"
F2_TEXT = "F2: after the last pause of 9 h 25 min the chat was resumed by them at 18:40"


def _say(eng):
    return eng.llm.reqs[1].messages[-1]["content"]


@pytest.mark.parametrize("facts,f1,f2", [(["F2"], False, True), ("F2", False, True), (["F1"], True, False), ("f1", True, False),
                                         (1, True, False), ("1", True, False), (["F1", "F2"], True, False), (["F2", "F1"], False, True),
                                         (["F0", "F2"], False, True), ([], False, False), (["F0"], False, False)])
async def test_say_gets_the_facts_the_thought_chose(tmp_path, monkeypatch, facts, f1, f2):
    eng, ch, m = _day(tmp_path, monkeypatch, facts)
    await eng.reply([m])
    say = _say(eng)
    assert "F0: since the last message in this chat: 9 min" in say                 # the clock and F0 are always there
    assert (F1_TEXT in say) is f1 and (F2_TEXT in say) is f2
    assert [t for _, t in ch.sent] == ["ну"]
    note = next(line for line in say.splitlines() if line.startswith("[Time:"))      # chosen lines stand inside the same brackets
    assert note.endswith("]") and (F2_TEXT in note) is f2


@pytest.mark.parametrize("junk", [[["F1"]], None, "банан", {"a": 1}, True, 7.5, ["F9"], "F9", 9, "F4", ["", None, []]])
async def test_junk_in_facts_does_not_break_the_turn(tmp_path, monkeypatch, junk):
    eng, ch, m = _day(tmp_path, monkeypatch, junk)
    await eng.reply([m])
    say = _say(eng)
    assert F1_TEXT not in say and F2_TEXT not in say and "F0: since" in say
    assert [t for _, t in ch.sent] == ["ну"]
    bad = [json.loads(r["data"]) for r in eng.db.events("thought_bad_fact")]
    if junk in (["F9"], "F9", 9, "F4"):                                             # a number that this turn does not have
        assert [b["fact"] for b in bad] == ["F" + str(junk[0] if isinstance(junk, list) else junk).lstrip("F")]
    elif junk is None:
        assert bad == []
    else:                                                                           # a non-empty value that gave no number
        assert len(bad) == 1


async def test_thought_event_has_the_facts_and_f9_is_an_event(tmp_path, monkeypatch):
    eng, ch, m = _day(tmp_path, monkeypatch, ["F2", "F9"])
    await eng.reply([m])
    assert [json.loads(r["data"])["facts"] for r in eng.db.events("thought")] == [["F2"]]
    assert [json.loads(r["data"])["fact"] for r in eng.db.events("thought_bad_fact")] == ["F9"]
    assert F2_TEXT in _say(eng) and F1_TEXT not in _say(eng)


async def test_a_fact_that_this_turn_does_not_have_is_dropped_in_a_group(tmp_path, monkeypatch):
    """A group sees F0 only (§7): the thought's F1 names a line that is not there — event, nothing added."""
    eng, ch = make(tmp_path, [thought(facts=["F1", "F2"], form="text"), ChatResult("ну", [], "x:y")], extra=V2)
    from tests.test_skills import GROUP
    eng.db.add_message(GROUP, "in", "x", sender_id=OWNER, ts=_when("09:10"))
    monkeypatch.setattr("app.timeutil.clock", lambda: _when("18:51"))
    await eng.reply([msg(GROUP, "кто первый?", sender=OWNER, mid=5, ts=_when("18:50"), mentioned=True)])
    assert len(eng.llm.reqs) >= 2
    say = _say(eng)
    assert "F0: since" in say and "F1:" not in say and "F2:" not in say
    assert sorted(json.loads(r["data"])["fact"] for r in eng.db.events("thought_bad_fact")) == ["F1", "F2"]


async def test_without_time_lines_the_facts_field_is_parsed_and_gets_no_lines():
    """tools/eval calls think() without the time hook: no report["time_lines"] — the field is read, F0..F3 are valid names."""
    import app.turn2 as t2
    assert t2.known_facts({}) == {"F0", "F1", "F2", "F3"}
    assert t2.known_facts({"time_lines": [("F0", "F0: x"), ("F1", "F1: y")]}) == {"F0", "F1"}


def test_one_fact_reaches_say_the_first_of_f1_f2_otherwise_f0():
    """Подсказка просит ОДИН номер: из двух в ход идёт первый из F1/F2 (F0 у «сказать» есть всегда)."""
    from app.turn2 import one_fact
    assert one_fact(["F1", "F2"]) == ["F1"] and one_fact(["F0", "F2"]) == ["F2"]
    assert one_fact(["F0"]) == ["F0"] and one_fact([]) == []


@pytest.mark.parametrize("line", ["F1: today's first message (before this one) — theirs, 08:50",
                                  "  F2: after the last pause of 5 h the chat was resumed by them at 18:40",
                                  "f2: after the last pause of 5 h the chat was resumed by them at 18:40",
                                  "F2: after a pause of 3 h the chat was resumed by them with this message",
                                  "F0: since the last message in this chat: 9 min",
                                  "the other person: опять проверяет первый/не первый", "The other person: checks again",
                                  "you feel: злюсь", "You feel: annoyed", "you want: подразнить"])
def test_own_note_lines_repeated_by_the_model_do_not_go_out(line):
    """Строки в формате своих же пометок не уходят: подпись мысли из render (NOTE_LABELS, без учёта регистра) и строка
    факта времени в той форме, что пишет timeline.lines (номер и начало текста факта, TIME_FACT_HEADS)."""
    from app.turn2 import drop_meta
    assert drop_meta(f"стоп а зачем тебе это\n{line}\nпроверяешь что ли") == "стоп а зачем тебе это\nпроверяешь что ли"


def test_ordinary_bubbles_like_the_labels_stay():
    from app.turn2 import drop_meta
    for t in ("ты первый написал", "f1 гонки смотрю", "F1: вчера Ферстаппен выиграл", "F2: квала завтра", "feel free",
              "the other person is me lol", "You want to come over?", "You feel better today?", "you want pizza or sushi"):
        assert drop_meta(t) == t


def test_note_labels_are_what_render_writes():
    """Срез и отрисовка пометки берут подписи из одной константы."""
    from app.turn2 import NOTE_LABELS, render
    out = render({"other": "a", "feel": "b", "want": "c", "form": "text"})
    assert all(f"{lab}: " in out for lab in NOTE_LABELS)



def _day_lines():
    """Строки в той форме, что пишут facts.promises и журнал дня, с подписью дня из самой day_label."""
    from app import timeutil
    from app.text import CHAT_LABEL_GROUP, CHAT_LABEL_PRIVATE
    tz, now = "Europe/Warsaw", _when("18:50")
    labs = [timeutil.day_label(tz, now - d * 86400, now) for d in (0, 1, 3)]
    assert labs[0] == "today" and labs[1].startswith("yesterday (") and labs[2][:3] in {w[:3] for w in timeutil.WEEKDAYS}
    who = ["them", "you", CHAT_LABEL_PRIVATE.format(name="Олег"), CHAT_LABEL_GROUP.format(name="Черноробочие")]
    cut = [f"{lab} 23:50 {w}: «завтра расскажу»" for lab in labs for w in who]
    cut += [f"{lab} 14:05 рассказала про кота" for lab in labs[1:]] + labs[1:]      # «уже было здесь» и подпись отдельно
    return cut


@pytest.mark.parametrize("line", _day_lines())
def test_a_repeated_diary_or_promise_line_with_its_day_label_does_not_go_out(line):
    """Подпись дня (timeutil.day_label) — служебная: строка дневника, обещания или «уже было здесь» в нашей форме и подпись
    дня отдельной строкой не уходят."""
    from app.turn2 import drop_meta
    assert drop_meta(f"ну да\n{line}\nи что") == "ну да\nи что"


def test_ordinary_bubbles_with_days_stay():
    from app.turn2 import drop_meta
    for t in ("today", "yesterday was wild", "today at 9 i woke up", "сегодня в 09:10 написала", "Mon morning lol",
              "today 14:05 the bus finally came: lol", "today 14:05 рассказала про кота"):
        assert drop_meta(t) == t


def test_chat_labels_of_the_diary_are_the_shared_constants():
    from app.text import CHAT_LABEL_GROUP, CHAT_LABEL_PRIVATE
    from core.life import journal
    src = open(journal.__file__, encoding="utf-8").read()
    assert "CHAT_LABEL_PRIVATE.format" in src and "CHAT_LABEL_GROUP.format" in src
    assert CHAT_LABEL_PRIVATE.format(name="x") == "личка: x" and CHAT_LABEL_GROUP.format(name="x") == "группа «x»"


async def test_a_reply_that_was_only_an_own_note_line_ends_in_silence_with_why_empty(tmp_path):
    """Ответ целиком из строки нашей пометки: drop_meta оставляет пустое — молчание с записью silent why=empty (повтора нет:
    его ставят только фильтры, назвавшие причину)."""
    eng, ch = make(tmp_path, [thought(), ChatResult("the other person: опять проверяет", [], "x:y")], extra=V2)
    await eng.reply([msg(OWNER, "кто первый?", mid=5)])
    assert ch.sent == [] and any("empty" in str(dict(e)) for e in eng.db.events("silent")) and not eng.db.events("redo")


async def test_think_sees_who_wrote_in_a_group_and_that_it_is_the_owner(tmp_path):
    """Group, the owner writes under a Telegram nickname: «say» gets «Owl (your owner — …): …» from format_batch, but the
    thought's «New from the other person» block is «#id text» only (app/turn2.py, think), so the thought takes the owner's
    nickname for a stranger. One rendering of incoming messages for both steps; the owner's private chat stays unsigned."""
    from tests.test_skills import GROUP, GUEST
    eng, ch = make(tmp_path, [thought(), ChatResult("ну ты даёшь", [], "x:y")], extra=V2)
    await eng.reply([msg(GROUP, "устал чинить", sender=OWNER, mid=8, sender_name="Owl", mentioned=True),
                     msg(GROUP, "ахах", sender=GUEST, mid=9, sender_name="Guest")])
    new = eng.llm.reqs[0].messages[0]["content"].split("New from the other person")[1]
    assert "Owl (your owner" in new and "Guest" in new and "your owner" not in new.split("Guest")[1].split("\n")[0]


async def test_think_in_the_owners_private_chat_has_no_signature(tmp_path):
    """Guard for the 0.5.5 change: in the owner's private chat the new message stays unsigned (passes today)."""
    eng, ch = make(tmp_path, [thought(), ChatResult("ну", [], "x:y")], extra=V2)
    await eng.reply([msg(OWNER, "чё делаешь", mid=10)])
    new = eng.llm.reqs[0].messages[0]["content"].split("New from the other person")[1]
    assert "your owner" not in new and "чё делаешь" in new


def test_one_fact_puts_f3_in_the_row_with_f1_and_f2():
    from app.turn2 import one_fact
    assert one_fact(["F3", "F2"]) == ["F3"] and one_fact(["F2", "F3"]) == ["F2"] and one_fact(["F0", "F3"]) == ["F3"]
    assert one_fact(["F0"]) == ["F0"] and one_fact([]) == []


async def test_a_thought_that_named_f3_sends_the_night_break_line_to_say(tmp_path, monkeypatch):
    eng, ch = make(tmp_path, [thought(facts=["F3"]), ChatResult("ну", [], "x:y")], extra=V2)
    for d, hm in (("in", "00:10"), ("out", "00:20"), ("out", "07:22"), ("out", "07:40"), ("in", "08:10")):
        eng.db.add_message(OWNER, d, "x", sender_id=OWNER if d == "in" else None, ts=_when(hm))
    monkeypatch.setattr("app.timeutil.clock", lambda: _when("18:51"))
    await eng.reply([msg(OWNER, "кто кого будил?", mid=5, ts=_when("18:50"))])
    say = _say(eng)
    assert "F3: after the night break — you wrote first, at 07:22, 2 messages before they answered" in say
    assert F1_TEXT not in say and F2_TEXT not in say
    assert next(line for line in say.splitlines() if line.startswith("[Time:")).count("F3:") == 1


# --- parsing a thought never raises (step 4, piece 1; docs/architecture.md §4) -------------------------------------------
EMPTY_THOUGHT = {"other": "", "answer": [], "reply_to": None, "feel": "", "want": "", "form": "text", "length": "", "use": "",
                 "serious": False, "task": False, "need": [], "worth": None, "scene": None, "facts": [], "about_owner": False}
NO_JSON = [("json", "ValueError")]
# (the model's answer, what differs from the empty thought, the errors as (field, class)); fields not named stay at the default
GARBAGE = [
    ("", {}, NO_JSON),
    ("не json", {}, NO_JSON),
    ("[1, 2]", {}, NO_JSON),
    ('{"form": "photo", "want": "x"', {}, NO_JSON),                                  # cut off: no closing brace
    ('{"want": "a}", "oth', {}, [("json", "JSONDecodeError")]),                      # cut off inside, a brace in the text
    ('{"a": ' + "[" * 50000 + "]" * 50000 + "}", {}, [("json", "RecursionError")]),
    ("{}", {}, []),
    ('{"want": null, "serious": null, "task": null, "worth": null, "use": null, "answer": null, "reply_to": null}', {}, []),
    ('{"answer": ["²"]}', {}, [("answer", "ValueError")]),
    ('{"answer": ["#29", "²", 30]}', {"answer": [29, 30]}, [("answer", "ValueError")]),
    ('{"answer": 5}', {}, [("answer", "TypeError")]),
    ('{"answer": [[1], 2]}', {"answer": [2]}, [("answer", "ValueError")]),
    ('{"reply_to": "²"}', {}, [("reply_to", "ValueError")]),
    ('{"reply_to": "#12"}', {"reply_to": 12}, []),
    ('{"reply_to": [5]}', {}, [("reply_to", "ValueError")]),
    ('{"worth": "' + "9" * 400 + '"}', {}, [("worth", "ValueError")]),
    ('{"worth": ' + "9" * 400 + "}", {}, [("worth", "ValueError")]),
    ('{"worth": "мало"}', {}, [("worth", "ValueError")]),
    ('{"worth": [3]}', {}, [("worth", "TypeError")]),
    ('{"want": ["a", "b"]}', {}, [("want", "TypeError")]),
    ('{"other": {"x": 1}, "feel": [], "length": ["1"]}', {}, [("other", "TypeError"), ("feel", "TypeError"), ("length", "TypeError")]),
    ('{"use": ["#5"], "want": "ok"}', {"want": "ok"}, [("use", "TypeError")]),
    ('{"serious": "yes"}', {"serious": True}, [("serious", "ValueError")]),
    ('{"task": []}', {}, [("task", "TypeError")]),
    ('{"serious": 2}', {"serious": True}, [("serious", "ValueError")]),
    ('{"serious": "", "task": "0", "worth": ""}', {}, []),
    ('{"form": {"a": 1}, "need": {"x": 1}, "facts": [[["F1"]]]}', {"facts": ["[[['F1']]]"]}, []),
    ('{"form": ["photo"], "scene": ["сцена"], "want": "x"}', {"want": "x", "scene": "нет"}, []),
]


@pytest.mark.parametrize("raw,diff,errors", GARBAGE, ids=range(len(GARBAGE)))
def test_garbage_corpus_never_raises_and_reports_errors(raw, diff, errors):
    """Каждый мусорный ответ: ни одного исключения, ожидаемая мысль и ошибки (поле, класс) отдельно."""
    from app.turn2 import parse_thought_full
    t, errs = parse_thought_full(raw)
    assert t == {**EMPTY_THOUGHT, **diff} and errs == errors
    assert parse_thought(raw) == t


@pytest.mark.parametrize("raw,field,value,err", [
    ('{"serious": "false"}', "serious", False, None), ('{"task": "false"}', "task", False, None),
    ('{"serious": "true"}', "serious", True, None), ('{"task": "True"}', "task", True, None),
    ('{"serious": true}', "serious", True, None), ('{"serious": 1}', "serious", True, None), ('{"task": 0}', "task", False, None),
    ('{"serious": "yes"}', "serious", True, "ValueError"), ('{"task": ["x"]}', "task", True, "TypeError"),
    ('{"serious": "1"}', "serious", True, None), ('{"task": "0"}', "task", False, None), ('{"serious": ""}', "serious", False, None),
    ('{"worth": ""}', "worth", None, None),
    ('{"want": ["a"]}', "want", "", "TypeError"), ('{"other": {"a": 1}}', "other", "", "TypeError"),
    ('{"answer": "5"}', "answer", [], "TypeError"), ('{"answer": [5, "x"]}', "answer", [5], "ValueError"),
    ('{"reply_to": "x"}', "reply_to", None, "ValueError"), ('{"worth": "' + "4" * 400 + '"}', "worth", None, "ValueError"),
    ('{"worth": "abc"}', "worth", None, "ValueError"), ('{"worth": {"a": 1}}', "worth", None, "TypeError"),
])
def test_field_error_table(raw, field, value, err):
    from app.turn2 import parse_thought_full
    t, errs = parse_thought_full(raw)
    assert t[field] == value and errs == ([(field, err)] if err else [])


def test_thought_keys_literal_matches_the_field_table():
    """THOUGHT_KEYS остаётся записанным кортежем (его читает tests/test_docs.py), а таблица полей даёт те же имена в том же порядке."""
    from app.thought import THOUGHT_FIELDS
    from app.turn2 import THOUGHT_KEYS
    assert tuple(f[0] for f in THOUGHT_FIELDS) == THOUGHT_KEYS and len(THOUGHT_KEYS) == 15


def test_number_in_a_text_field_stays_a_string():
    from app.turn2 import parse_thought_full
    t, errs = parse_thought_full('{"use": 5, "length": 1, "want": 0}')
    assert t["use"] == "5" and t["length"] == "1" and t["want"] == "" and errs == []


def test_null_is_not_a_field_error():
    from app.turn2 import parse_thought_full
    t, errs = parse_thought_full(json.dumps({k: None for k in EMPTY_THOUGHT}))
    assert t == EMPTY_THOUGHT and errs == []


def test_worth_over_ten_is_ten():
    from app.turn2 import parse_thought_full
    for w in ("12", 12, 400, "10.5"):
        assert parse_thought_full(json.dumps({"worth": w})) == ({**EMPTY_THOUGHT, "worth": 10}, [])
    assert parse_thought_full('{"worth": "7"}')[0]["worth"] == 7 and parse_thought_full('{"worth": 0}')[0]["worth"] == 0


def test_parse_snapshot_before_equals_after_except_two_named_changes():
    """Снимок разбора прежним кодом (tests/data/thought_snapshot.json) на мыслях из прежних тестов совпадает.
    Два названных изменения — «false»/«0» у serious/task (было True) и список в текстовом поле (было склеено в строку) — ниже."""
    from pathlib import Path
    snap = json.loads((Path(__file__).parent / "data" / "thought_snapshot.json").read_text(encoding="utf-8"))
    assert len(snap) >= 60
    for raw, want in snap:
        assert parse_thought(raw) == {**want, "about_owner": False}, raw          # the field added later: absent means False
    assert parse_thought('{"serious": "false", "task": "false"}')["serious"] is False
    assert parse_thought('{"want": ["a", "b"]}')["want"] == ""


def test_lengths_and_forms_have_one_home():
    import app.thought as th
    import app.turn2 as t2
    assert t2.LENGTHS is th.LENGTHS and t2.FORMS is th.FORMS and t2.parse_thought is th.parse_thought


async def _think_events(tmp_path, raw):
    eng, ch = make(tmp_path, [ChatResult(raw, [], "x:y"), ChatResult("ага", [], "x:y")], extra=V2)
    await eng.reply([msg(OWNER, "ну?", mid=5)])
    return eng, ch


async def test_field_errors_become_events_not_a_dropped_turn(tmp_path):
    eng, ch = await _think_events(tmp_path, '{"form": "text", "worth": "мало", "answer": ["²"], "want": ["a"]}')
    ev = sorted((json.loads(r["data"])["field"], json.loads(r["data"])["error"]) for r in eng.db.events("thought_field_error"))
    assert ev == [("answer", "ValueError"), ("want", "TypeError"), ("worth", "ValueError")]
    assert not eng.db.events("thought_parse_error") and [t for _, t in ch.sent] == ["ага"]


async def test_unparsed_json_is_a_parse_error_event(tmp_path):
    eng, ch = await _think_events(tmp_path, "я подумала и не стала писать json")
    ev = [json.loads(r["data"]) for r in eng.db.events("thought_parse_error")]
    assert [e["error"] for e in ev] == ["ValueError"] and not eng.db.events("thought_field_error") and [t for _, t in ch.sent] == ["ага"]


async def test_model_error_is_not_a_parse_error(tmp_path):
    """Сбой сети остаётся llm_error; событий разбора он не пишет (§4: ошибки разбора и сети — отдельно)."""
    from app.llm.base import LLMError
    eng, ch = make(tmp_path, [ChatResult("ага", [], "x:y")], extra=V2)
    orig = eng.llm.chat

    async def chat(req, role="chat", prefer=None):
        if role == "think":
            raise LLMError("упала")
        return await orig(req, role=role, prefer=prefer)
    eng.llm.chat = chat
    await eng.reply([msg(OWNER, "ну?", mid=5)])
    assert eng.db.events("llm_error") and not eng.db.events("thought_parse_error") and not eng.db.events("thought_field_error")
    assert [t for _, t in ch.sent] == ["ага"]


def test_whitespace_flag_and_long_worth_behave_as_before():
    """A blank-only string in serious/task stays True as before, with an event; a long but finite worth is clamped as
    before; an infinite one (400 digits) is None with an event instead of raising."""
    from app.thought import parse_thought_full
    t, errs = parse_thought_full('{"serious": "  ", "worth": "10000000000"}')
    assert t["serious"] is True and t["worth"] == 10 and [e[0] for e in errs] == ["serious"]
    t, errs = parse_thought_full('{"worth": "' + "4" * 400 + '"}')
    assert t["worth"] is None and [e[0] for e in errs] == ["worth"]
