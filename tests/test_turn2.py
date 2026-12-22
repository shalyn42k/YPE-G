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
    orig = t2.notes_by_thought

    async def spy(engine, ctx, topic, named):
        seen.append(ctx.report.get("scene"))
        return await orig(engine, ctx, topic, named)
    monkeypatch.setattr(t2, "notes_by_thought", spy)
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
    (tmp_path / "persona" / "SOUL.md").write_text("Ты Бета. " + secret + ".")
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


# --- the thought field `facts` (step 3, device A; docs/architecture.md §4, §7) -------------------------------------------
def test_think_prompt_describes_the_facts_field():
    from app.turn2 import THINK, THOUGHT_KEYS
    assert "facts" in THOUGHT_KEYS and len(THOUGHT_KEYS) == 14
    assert '"facts": which numbered time facts (F0, F1, F2) your reply relies on' in THINK
    assert "not two that disagree" in THINK


@pytest.mark.parametrize("raw,want", [("F1", ["F1"]), ("f1", ["F1"]), (1, ["F1"]), ("1", ["F1"]), (" f 2 ", ["F2"]),
                                      (["F1", "f2", 2], ["F1", "F2"]), ("F1, F2", ["F1", "F2"]), ("F1 F2", ["F1", "F2"]), ([], []), (None, []), ("", []),
                                      ([["F1"]], ["[['F1']]"]), ({"a": 1}, ["{'a': 1}"]), (True, ["True"]), ("abc", ["abc"]),
                                      (1.5, ["1.5"]), ("F9", ["F9"])])
def test_parse_thought_facts_is_tolerant(raw, want):
    assert parse_thought(json.dumps({"form": "text", "facts": raw}))["facts"] == want


def test_parse_thought_without_facts_has_an_empty_list_and_a_failure_in_the_field_is_not_fatal(monkeypatch, caplog):
    import app.turn2 as t2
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
                                         (1, True, False), ("1", True, False), (["F1", "F2"], True, True), ([], False, False),
                                         (["F0"], False, False)])
async def test_say_gets_the_facts_the_thought_chose(tmp_path, monkeypatch, facts, f1, f2):
    eng, ch, m = _day(tmp_path, monkeypatch, facts)
    await eng.reply([m])
    say = _say(eng)
    assert "F0: since the last message in this chat: 9 min" in say                 # the clock and F0 are always there
    assert (F1_TEXT in say) is f1 and (F2_TEXT in say) is f2
    assert [t for _, t in ch.sent] == ["ну"]
    note = next(line for line in say.splitlines() if line.startswith("[Time:"))      # chosen lines stand inside the same brackets
    assert note.endswith("]") and (F2_TEXT in note) is f2


@pytest.mark.parametrize("junk", [[["F1"]], None, "банан", {"a": 1}, True, 7.5, ["F9"], "F9", 9, "F3", ["", None, []]])
async def test_junk_in_facts_does_not_break_the_turn(tmp_path, monkeypatch, junk):
    eng, ch, m = _day(tmp_path, monkeypatch, junk)
    await eng.reply([m])
    say = _say(eng)
    assert F1_TEXT not in say and F2_TEXT not in say and "F0: since" in say
    assert [t for _, t in ch.sent] == ["ну"]
    bad = [json.loads(r["data"]) for r in eng.db.events("thought_bad_fact")]
    if junk in (["F9"], "F9", 9, "F3"):                                             # a number that this turn does not have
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
    """tools/eval calls think() without the time hook: no report["time_lines"] — the field is read, F0..F2 are valid names."""
    import app.turn2 as t2
    assert t2.known_facts({}) == {"F0", "F1", "F2"}
    assert t2.known_facts({"time_lines": [("F0", "F0: x"), ("F1", "F1: y")]}) == {"F0", "F1"}
