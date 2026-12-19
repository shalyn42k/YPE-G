"""Тренажёр: «собеседник» начинает разговор, владелец отвечает от лица персоны → пара в реплики.md; база и ход персоны не трогаются."""
import asyncio
import json
import sys

from app.llm.base import ChatResult
from tests.test_skills import GUEST, OWNER, make, msg


def _tr(eng):
    return sys.modules[[h.module for h in eng.reg.hooks_for("panel") if "trainer" in h.module][0]]


def _setup(tmp_path, monkeypatch, his):
    eng, ch = make(tmp_path, [ChatResult("я тут", [], "x:y")], extra={"plugins": {"enabled": ["learning"]}})
    tr = _tr(eng)
    tr._tasks.clear()
    tr._pending.clear()
    replies = iter(his)

    async def ask(ctx, system, user, **kw):
        ask.users.append(system + "\n" + user)                    # весь промпт собеседнику: правила, сцена, голос собеседника
        ask.hist.append(kw.get("history") or [])                  # переписка по ролям
        return json.dumps(next(replies), ensure_ascii=False)
    ask.users = []
    ask.hist = []
    monkeypatch.setattr(tr, "ask", ask)
    monkeypatch.setattr(tr, "QUIET_SEC", 0)

    async def act(*a, **k):
        return True
    eng.act = act                                                 # без настоящих пауз «печатает»
    return eng, ch, tr, ask


async def _settle(tr):
    await asyncio.sleep(0)
    await asyncio.gather(*tr._tasks.values(), return_exceptions=True)


async def test_trainer_dialog_records_only_her_side(tmp_path, monkeypatch):
    eng, ch, tr, ask = _setup(tmp_path, monkeypatch, [
        {"messages": ["доброе", "спишь?"], "end": False},
        {"messages": ["ахах ну давай вставай"], "end": False}])
    from app.engine import Ctx
    ctx = Ctx(eng, OWNER, "owner", OWNER, [])
    eng.db.add_message(OWNER, "in", "чё делаешь", tg_id=1, sender_id=OWNER)   # голос собеседника
    tr.on_press(ctx, "tr:on:m")
    await _settle(tr)
    sent = [t for _, t in ch.sent]
    assert sent[0].startswith("🎬 Тема: ") and "Как играть:" in sent[0]          # сначала — что играем
    assert sent[1:] == ["доброе", "спишь?"] and eng.busy(OWNER)                 # чат на паузе — персона не встревает
    assert "чё делаешь" in ask.users[0]
    n_msgs = eng.db.conn.execute("SELECT count(*) FROM messages").fetchone()[0]
    await eng.on_message(msg(OWNER, "не", mid=10))
    await eng.on_message(msg(OWNER, "кофе жду", mid=11))
    await _settle(tr)
    await _settle(tr)
    body = (tmp_path / "persona" / "реплики.md").read_text()
    assert "- ты: доброе / спишь? → я: не / кофе жду" in body
    assert ch.sent[-1][1] == "ахах ну давай вставай"
    assert ask.hist[1] == [{"role": "assistant", "content": '{"messages": ["доброе", "спишь?"], "end": false}'},
                           {"role": "user", "content": "не\nкофе жду"}]     # персона — собеседник, а не строка «она:»
    assert eng.db.conn.execute("SELECT count(*) FROM messages").fetchone()[0] == n_msgs   # в базу персоны не попало
    assert eng.llm.reqs == []                                                              # ход персоны не вызывался


async def test_trainer_off_gives_chat_back(tmp_path, monkeypatch):
    eng, ch, tr, ask = _setup(tmp_path, monkeypatch, [{"messages": ["йо"], "end": False}])
    from app.engine import Ctx
    ctx = Ctx(eng, OWNER, "owner", OWNER, [])
    tr.on_press(ctx, "tr:on:m")
    await _settle(tr)
    await eng.on_message(msg(GUEST, "привет"))                   # чужие чаты тренажёр не трогает
    assert tr._pending == []
    await eng.on_message(msg(OWNER, "/stop"))
    assert not eng.busy(OWNER) and not eng.db.get("trainer")["on"]
    await eng.reply([msg(OWNER, "ты тут?", mid=20)])
    assert ch.sent[-1][1] == "я тут"                              # снова отвечает персона


def test_trainer_parse_and_scenarios():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("trainer_t", Path("plugins/learning/trainer.py"))
    tr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tr)
    assert tr.parse('ну вот {"messages": ["а", " ", "б"], "end": true}') == (["а", "б"], True)
    assert tr.parse("мусор") == ([], False)
    sc = tr.scenarios()                                   # нейтральная библиотека плагина (persona/scenarios.md)
    assert {"утро", "ночь", "спор", "собеседнику плохо", "ролевая"} <= set(sc) and sum(map(len, sc.values())) >= 50
    lib = tr.library()
    assert lib["утро"]["time"] == "08:40" and lib["утро"]["en"] == "morning" and "flirt" in lib["флирт"]["tags"]
    assert {"flirt", "scene"} <= lib["ролевая"]["tags"] and "роли:" in lib["ролевая"]["by_seed"]
    assert not any(x.startswith(("!", ">")) for t in lib.values() for x in t["seeds"])


async def test_real_lines_go_into_turn(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("ок", [], "x:y")])
    (tmp_path / "persona" / "реплики.md").write_text(
        "## утро\n- он: доброе / спишь? → она: не / кофе жду\n- он: проснулась? → она: ага\n"
        "## грустит\n- он: мне хреново → она: эй. ты как\n- (первая) она: доброе / я живая\n")
    eng.db.add_message(OWNER, "out", "ага", tg_id=50)                         # сегодня уже отправлено — не берём
    await eng.reply([msg(OWNER, "доброе, спишь?")])
    turn = eng.llm.reqs[0].messages[-1]["content"]
    assert "you: не / кофе жду" in turn and "you: эй. ты как" in turn and "you: ага" not in turn
    assert "(you first) you: доброе / я живая" in turn


def test_trainer_wraps_up_long_topic(tmp_path, monkeypatch):
    import asyncio as _a
    eng, ch, tr, ask = _setup(tmp_path, monkeypatch, [{"messages": ["ну ладно"], "end": False}] * 3)
    from app.engine import Ctx
    ctx = Ctx(eng, OWNER, "owner", OWNER, [])
    d = []
    for i in range(12):
        d += [{"w": "he", "t": f"а{i}"}, {"w": "she", "t": f"б{i}"}, {"w": "she", "t": "ещё"}]
    assert tr.exchanges({"dialog": d}) == 12
    st = {"dialog": d}
    loop = _a.new_event_loop()
    _, end = loop.run_until_complete(tr.his_turn(ctx, st))
    assert "сворачивай" in ask.users[-1] and not end
    st["dialog"] = d + [{"w": "he", "t": "x"}, {"w": "she", "t": "y"}] * 3
    _, end = loop.run_until_complete(tr.his_turn(ctx, st))
    assert end                                                  # через 3 после лимита — конец в любом случае
    loop.close()


def test_trainer_flirts_only_in_flirty_topics(tmp_path, monkeypatch):
    import asyncio as _a
    eng, ch, tr, ask = _setup(tmp_path, monkeypatch, [{"messages": ["ок"], "end": False}] * 2)
    from app.engine import Ctx
    ctx = Ctx(eng, OWNER, "owner", OWNER, [])
    loop = _a.new_event_loop()
    loop.run_until_complete(tr.his_turn(ctx, {"topic": "его день", "seed": "он на работе"}))
    loop.run_until_complete(tr.his_turn(ctx, {"topic": "флирт", "seed": "он говорит, что скучал"}))
    loop.close()
    assert "Это НЕ флирт" in ask.users[0] and "Флирт тут уместен" in ask.users[1]


def test_trainer_scene_time(tmp_path, monkeypatch):
    import asyncio as _a
    eng, ch, tr, ask = _setup(tmp_path, monkeypatch, [{"messages": ["ты не спишь?"], "end": False}])
    from app.engine import Ctx
    loop = _a.new_event_loop()
    loop.run_until_complete(tr.his_turn(Ctx(eng, OWNER, "owner", OWNER, []), {"topic": "ночь", "seed": "не спится"}))
    loop.close()
    assert "Сейчас у тебя 01:30" in ask.users[0]


async def test_trainer_remembers_previous_topic_and_merges_continuation(tmp_path, monkeypatch):
    eng, ch, tr, ask = _setup(tmp_path, monkeypatch, [{"messages": ["йо"], "end": False}, {"messages": ["привет"], "end": False}])
    from app.engine import Ctx
    ctx = Ctx(eng, OWNER, "owner", OWNER, [])
    eng.db.set("trainer", {"on": True, "topic": "ревность", "answered": True, "last": __import__("time").time(),
                           "dialog": [{"w": "he", "t": "пил кофе с одногруппницей"}, {"w": "she", "t": "хорошо попили?"}]})
    await tr.start_topic(ctx, "вечер")
    assert "пил кофе с одногруппницей" in ask.users[-1] and "хорошо попили?" in ask.users[-1]
    tr.save(ctx, "вечер", ["спокойной ночи"], ["ну и сплю"])
    tr.save(ctx, "вечер", [], ["[гифка]"], cont=True)
    body = (tmp_path / "persona" / "реплики.md").read_text()
    assert "- ты: спокойной ночи → я: ну и сплю / [гифка]" in body and "(начало)" not in body


def test_replica_labels_come_from_the_file(tmp_path, monkeypatch):
    """Метки пары задаёт файл персоны, а не код: старый файл «он → она» пишется дальше так же, новый — «ты → я»;
    ход читает оба (и любые свои метки)."""
    eng, ch, tr, ask = _setup(tmp_path, monkeypatch, [])
    from app.engine import Ctx
    from core.chat import replicas
    ctx = Ctx(eng, OWNER, "owner", OWNER, [])
    p = tmp_path / "persona" / "реплики.md"
    p.write_text("## утро\n- он: доброе → она: ага\n- (первая) она: эй\n", encoding="utf-8")
    tr.save(ctx, "утро", ["спишь?"], ["неа"])
    tr.save(ctx, "утро", [], ["я тут"])
    body = p.read_text(encoding="utf-8")
    assert "- он: спишь? → она: неа" in body and "- (первая) она: я тут" in body
    p.write_text("## утро\n- собеседник: привет → персона: йо\n- ты: доброе → я: ага\n- (начало) я: эй\n", encoding="utf-8")
    assert [(i["his"], i["she"]) for i in replicas.load(ctx)] == [("привет", "йо"), ("доброе", "ага"), ("", "эй")]
    p.unlink()
    tr.save(ctx, "утро", ["спишь?"], ["неа"])
    assert "- ты: спишь? → я: неа" in p.read_text(encoding="utf-8")


def test_trainer_screen_counts_by_topic(tmp_path, monkeypatch):
    eng, ch, tr, ask = _setup(tmp_path, monkeypatch, [])
    from app.engine import Ctx
    ctx = Ctx(eng, OWNER, "owner", OWNER, [])
    tr.save(ctx, "флирт", ["скучал"], ["привееет"])
    tr.save(ctx, "флирт", ["как ты"], ["норм"])
    tr.save(ctx, "ночь", ["не спишь?"], ["неа"])
    assert tr.by_topic(ctx) == {"флирт": 2, "ночь": 1}
    text, kb = tr.screen(ctx)
    rows = [line.replace("<pre>", "").split() for line in text.split("</pre>")[0].split("\n") if "<pre>" in line or line[:1].isalpha()]
    table = [r for r in rows if r and r[-1] in ("2", "1", "—")]
    assert table[0] == ["flirting", "2"] and table[1] == ["night", "1"] and ["morning", "—"] in table and "19 not tried yet" in text
    (t2, kb2), _ = tr.on_press(ctx, "tr:topics")                    # пульт по-английски, темы — из таблицы TOPIC_EN
    assert any(b["text"] == "flirting · 2" for row in kb2 for b in row)


async def test_no_copy_of_owner_replicas(tmp_path):
    from core.chat import replicas as R
    eng, ch = make(tmp_path, [ChatResult("ну и не пиши тогда", [], "x:y")])
    (tmp_path / "persona" / "реплики.md").write_text(
        "## ревность\n- он: ну ок / спокойной ночи → она: Из за фигни? / Понятно / Все можешь мне не писать сегодня\n")
    from app.engine import Ctx
    ctx = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "спокойной")])
    grams = R.corpus(ctx)
    assert R.copied("все можешь мне не писать сегодня", grams) and not R.copied("понятно", grams)
    out = await R.no_copy(ctx, "понятно\nвсе можешь мне не писать сегодня\nи завтра тоже")
    assert out == "понятно\nи завтра тоже"                                   # дословную строку убрали, своё оставили
    out = await R.no_copy(ctx, "все можешь мне не писать сегодня")          # нечего оставить — переписать
    assert out == "ну и не пиши тогда"
    assert await R.no_copy(ctx, "ахах ну да") == "ахах ну да"


async def test_flirty_replicas_only_with_owner(tmp_path):
    """Темы с тегом private в scenarios.md — образцы только в личке с владельцем; без файла сценариев всё личное."""
    eng, ch = make(tmp_path, [ChatResult("ок", [], "x:y"), ChatResult("ок", [], "x:y"), ChatResult("ок", [], "x:y")])
    (tmp_path / "persona" / "реплики.md").write_text(
        "## флирт\n- он: скучал → она: жду пупс\n## утро\n- он: доброе → она: я уже давно встала\n")
    (tmp_path / "persona" / "scenarios.md").write_text("## флирт\n! tags: flirt, private\nx\n## утро\nx\n")
    await eng.reply([msg(GUEST, "доброе")])
    turn = eng.llm.reqs[-1].messages[-1]["content"]
    assert "давно встала" in turn and "пупс" not in turn
    await eng.reply([msg(OWNER, "доброе")])
    assert "пупс" in eng.llm.reqs[-1].messages[-1]["content"]
    (tmp_path / "persona" / "scenarios.md").unlink()
    eng.persona.extra = None                         # и без шаблона плагина: файла сценариев нет нигде
    await eng.reply([msg(GUEST, "доброе")])
    assert "давно встала" not in eng.llm.reqs[-1].messages[-1]["content"]          # не знаем, что личное, — не берём


def test_trainer_retries_broken_reply(tmp_path, monkeypatch):
    """«Он» вернул не JSON (или обрезанный) — тренажёр спрашивает ещё раз, а не замолкает молча."""
    import asyncio as _a
    eng, ch, tr, ask = _setup(tmp_path, monkeypatch, [])
    answers = iter(['{"messages": ["обре', '{"messages": ["ну ок, прости"], "end": false}'])

    async def flaky(ctx, system, user, **kw):
        flaky.n += 1
        return next(answers)
    flaky.n = 0
    monkeypatch.setattr(tr, "ask", flaky)
    from app.engine import Ctx
    loop = _a.new_event_loop()
    msgs, end = loop.run_until_complete(tr.his_turn(Ctx(eng, OWNER, "owner", OWNER, []), {"topic": "спор", "seed": "x"}))
    loop.close()
    assert msgs == ["ну ок, прости"] and not end and flaky.n == 2


def test_trainer_never_speaks_for_her():
    import importlib.util
    import random as _r
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("trainer_c", Path("plugins/learning/trainer.py"))
    tr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tr)
    assert tr.clean(["ты: ну ок", "персона: я тут", "Мей: ой", "норм"], "Мей") == ["ну ок", "норм"]
    d = [{"w": "he", "t": "ахаха ну ты даешь"}, {"w": "she", "t": "да"}, {"w": "he", "t": "ахах а че делала?"},
         {"w": "she", "t": "ниче"}, {"w": "he", "t": "хаха ясно, а пицца была?"}]
    notes = tr.turn_notes(d, _r.Random(1))
    assert "а че делала?" in notes and "без «ахаха»" in notes and "В этот раз" in notes
    assert [h["role"] for h in tr.history(d)] == ["assistant", "user", "assistant", "user", "assistant"]


def test_trainer_passive_topic(tmp_path, monkeypatch):
    import asyncio as _a
    eng, ch, tr, ask = _setup(tmp_path, monkeypatch, [{"messages": ["ага"], "end": False}])
    from app.engine import Ctx
    loop = _a.new_event_loop()
    loop.run_until_complete(tr.his_turn(Ctx(eng, OWNER, "owner", OWNER, []), {"topic": "персона ведёт", "seed": "скучно"}))
    loop.close()
    assert "разговор тянет персона" in ask.users[0] and {"персона ведёт", "хобби и мнения", "обычная болтовня",
                                                          "персона расспрашивает"} <= set(tr.scenarios())


def test_trainer_rp_topic(tmp_path, monkeypatch):
    """Тема с тегом «сцена»: правило «только намёками» снято, указания — из темы, сцена длиннее."""
    import asyncio as _a
    eng, ch, tr, ask = _setup(tmp_path, monkeypatch, [{"messages": ["иди ко мне"], "end": False}])
    from app.engine import Ctx
    loop = _a.new_event_loop()
    loop.run_until_complete(tr.his_turn(Ctx(eng, OWNER, "owner", OWNER, []), {"topic": "ролевая", "seed": "сцена"}))
    loop.close()
    assert "Это ролевая сцена" in ask.users[0] and "только намёками" not in ask.users[0]
    assert "ролевая" in tr.scenarios()


async def test_fix_reply_saves_pair_and_rewrites_her_memory(tmp_path, monkeypatch):
    """/так реплаем на сообщение персоны: пара «он → как надо» в реплики.md, ответ в памяти заменён; персоне это не ход."""
    from tests.test_skills import msg
    eng, ch, tr, ask = _setup(tmp_path, monkeypatch, [])

    async def pick(ctx, system, user, **kw):
        return "утро"
    monkeypatch.setattr(tr, "ask", pick)
    eng.db.add_message(OWNER, "in", "доброе", tg_id=10, sender_id=OWNER)
    eng.db.add_message(OWNER, "in", "спишь?", tg_id=11, sender_id=OWNER)
    eng.db.add_message(OWNER, "out", "а ты молчал всю ночь", tg_id=12)
    eng.db.add_message(OWNER, "out", "ну и ладно", tg_id=13)
    eng.db.append_history(OWNER, [{"role": "user", "content": "#10 доброе\n#11 спишь?"},
                                  {"role": "assistant", "content": "а ты молчал всю ночь\n\nну и ладно"}])
    await eng.on_message(msg(OWNER, "/так не / только проснулась / ты чего так рано", mid=14, reply_to=13))
    body = (tmp_path / "persona" / "реплики.md").read_text(encoding="utf-8")
    assert "## утро" in body and "- ты: доброе / спишь? → я: не / только проснулась / ты чего так рано" in body
    mem = [m["content"] for m in eng.db.history(OWNER) if m["role"] == "assistant"]
    assert mem == ["не\n\nтолько проснулась\n\nты чего так рано"]
    assert ch.sent[-1][1].startswith("✍️ в реплики (утро)")
    assert not eng.db.conn.execute("SELECT 1 FROM messages WHERE text LIKE '/так%'").fetchone()   # команда — не в базу персоны
    await eng.on_message(msg(GUEST, "/так ну ок", mid=15, reply_to=13))                             # чужому — обычный текст
    assert "ну ок" not in (tmp_path / "persona" / "реплики.md").read_text(encoding="utf-8")
    await eng.on_message(msg(OWNER, "/так а ты чего", mid=16, reply_to=12))       # ещё /так на тот же ответ — дописать
    body = (tmp_path / "persona" / "реплики.md").read_text(encoding="utf-8")
    assert "- ты: доброе / спишь? → я: не / только проснулась / ты чего так рано / а ты чего" in body
    assert body.count("- ты: доброе") == 1
    mem = [m["content"] for m in eng.db.history(OWNER) if m["role"] == "assistant"]
    assert mem == ["не\n\nтолько проснулась\n\nты чего так рано\n\nа ты чего"]
    assert ch.sent[-1][1].startswith("✍️ дописано к прошлой правке (утро)")


def test_trainer_screen_table_and_buttons(tmp_path, monkeypatch):
    """Экран тренажёра: темы — ровной таблицей (сколько записано, «—» — не было), подсказка свёрнута, без смайликов."""
    eng, ch, tr, ask = _setup(tmp_path, monkeypatch, [])
    from app.engine import Ctx
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    tr.save(c, "утро", ["доброе"], ["ммм"])
    text, kb = tr.screen(c)
    assert "<pre>" in text and "<blockquote expandable>" in text and "1 line recorded" in text
    assert any(line.replace("<pre>", "").split() == ["morning", "1"] for line in text.split("\n"))
    btn = [b for row in kb for b in row]
    assert btn[0]["text"] == "▶️ Turn on" and btn[0]["style"] == "success"
    (t2, kb2), _ = tr.on_press(c, "tr:topics")
    assert all(len(row) <= 2 for row in kb2)


def test_trainer_she_leads_scene_he_stays_short(tmp_path, monkeypatch):
    import asyncio as _a
    eng, ch, tr, ask = _setup(tmp_path, monkeypatch, [{"messages": ["ммм"], "end": False}] * 2)
    from app.engine import Ctx
    ctx = Ctx(eng, OWNER, "owner", OWNER, [])
    (tmp_path / "persona" / "scenarios.md").write_text(        # свой файл персоны главнее библиотеки плагина
        "## сцена у неё\n! tags: scene\n! partner: ОБЩЕЕ\n! «ведёт персона»: ВЕДЁТ ПЕРСОНА\n"
        "ведёт персона: зовёт к себе\nсосед за солью\n", encoding="utf-8")
    loop = _a.new_event_loop()
    loop.run_until_complete(tr.his_turn(ctx, {"topic": "сцена у неё", "seed": "ведёт персона: зовёт к себе"}))
    loop.run_until_complete(tr.his_turn(ctx, {"topic": "сцена у неё", "seed": "сосед за солью"}))
    loop.close()
    assert "ВЕДЁТ ПЕРСОНА" in ask.users[0] and "ВЕДЁТ ПЕРСОНА" not in ask.users[1]
    assert "ОБЩЕЕ" in ask.users[0] and "ОБЩЕЕ" in ask.users[1] and "только намёками" not in ask.users[1]
    assert list(tr.scenarios(ctx)) == ["сцена у неё"] and "ролевая" not in tr.scenarios(ctx)


def test_trainer_partner_gender_chosen_before_start(tmp_path, monkeypatch):
    import asyncio as _a
    eng, ch, tr, ask = _setup(tmp_path, monkeypatch, [{"messages": ["привет"], "end": False}] * 2)
    from app.engine import Ctx
    ctx = Ctx(eng, OWNER, "owner", OWNER, [])
    text, kb = tr.on_press(ctx, "tr:on")[0]
    assert "tr:on:m" in str(kb) and "tr:on:f" in str(kb) and not tr._st(ctx).get("on")
    monkeypatch.setattr(tr, "_spawn", lambda name, coro: coro.close())
    tr.on_press(ctx, "tr:on:f")
    st = tr._st(ctx)
    assert st["on"] and st["his"] == "f"
    loop = _a.new_event_loop()
    loop.run_until_complete(tr.his_turn(ctx, {**st, "topic": "его день", "seed": "на работе"}))
    loop.run_until_complete(tr.his_turn(ctx, {"topic": "его день", "seed": "на работе", "his": "m"}))
    loop.close()
    assert "Ты играешь девушку." in ask.users[0] and "Ты играешь парня." in ask.users[1]   # выбор — фактом, без замены рода
    tr.set_on(ctx, False)
