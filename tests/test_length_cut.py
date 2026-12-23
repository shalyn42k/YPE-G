"""Кусок 1б: срез длины последним шагом (`behavior.voice.lengthAfterHooks`), в сценах — по `capInScene`.
Без ключа — путь как раньше, байт в байт; с ключом — хук `cap_length` (order 999) режет то, что реально уйдёт."""
import json
import time

import pytest

from app.llm.base import ChatResult
from tests.test_skills import OWNER, make, msg
from tests.test_turn2 import V2, thought

KEY = {"lengthAfterHooks": True}


def voice(**kw):
    return {**V2, "behavior": {"voice": kw}}


def pairs(text):
    from app.text import split_bubbles
    return [(b.text, b.reply_to) for b in split_bubbles(text, 10 ** 6)]


# --- чистая функция: срез по пузырям -------------------------------------------------------------------------------

LONG = "а" * 130
CASES = [
    # (текст, allow, ожидание)
    ("*a*\n*b*\nраз\nдва\nтри", 2, "*a*\n\n*b*\n\nраз\n\nдва"),                       # ремарки сверх, всего ≤ 2×allow
    ("а / б / в", 2, "а\n\nб"),                                                         # « / » считается после деления
    (f"{LONG}\n\nраз\n\nдва", 2, f"{LONG}\n\nраз"),                                         # длинная строка — одна строка
    ("- a\n- b\n- c\n\nхвост", 2, "- a\n- b"),                                          # список — один пузырь весом 3: берутся первые строки
    (f"{LONG}\nраз\nдва", 2, f"{LONG}\nраз"),                                         # абзац с длинной строкой — один пузырь, строки считаются
    ("*действие* слова\nраз\nдва", 2, "*действие* слова\n\nраз"),                       # «*действие* слова» — реплика
    ("[[reply_to:7]] раз\nдва\nтри", 2, "[[reply_to:7]] раз\n\nдва"),                   # цитата возвращается
    ("[[reply_to_current]] раз\nдва\nтри", 2, "[[reply_to_current]] раз\n\nдва"),
    ("раз\nдва\n\n[[reply_to:9]] три\nчетыре", 2, "раз\n\nдва"),
    ("раз\nдва\n[[reply_to:9]] три", 3, None),                                          # влезло — текст как есть
]


@pytest.mark.parametrize("text,allow,want", CASES)
def test_cap_bubbles_cases(text, allow, want):
    from app.text import cap_bubbles
    out, info = cap_bubbles(text, allow)
    assert out == (text if want is None else want)
    if want is None:
        assert info["cut"] == 0
    else:
        assert pairs(out) == pairs(want)                       # склейка делится на те же пары (текст, цитата)
        assert info["cut"] > 0


@pytest.mark.parametrize("text,allow,want", [c for c in CASES if c[2]])
def test_cap_bubbles_rejoin_keeps_text_and_quote_pairs(text, allow, want):
    from app.text import cap_bubbles
    out, _ = cap_bubbles(text, allow)
    kept = pairs(out)
    assert kept == pairs(want) and all(t for t, _ in kept)
    if "[[reply_to:7]]" in text:
        assert kept[0] == ("раз", 7)
    if "[[reply_to_current]]" in text:
        assert kept[0] == ("раз", -1)


def test_code_block_is_one_unit_and_never_cut():
    from app.text import cap_bubbles, count_lines
    t = "раз\n```\nx\ny\nz\n```\nдва\nтри"
    assert cap_bubbles(t, 1) == (t, {"cut": 0}) and count_lines(t) == (1, 0)


def test_cap_bubbles_no_cut_returns_the_same_string_and_counts():
    from app.text import cap_bubbles, count_lines
    t = "раз  \n\n\nдва\n*a*"
    out, info = cap_bubbles(t, 5)
    assert out is t and info["cut"] == 0
    assert count_lines("*a*\nраз / два\n- x\n- y") == (5, 1)


Y = "я" * 130
# ожидания — вывод cap_lines и drop_meta кода 96bfdce (до куска 1б); придуманные ответы
OLD_CASES = [
    ("а / б / в / г", "1", "а / б / в / г", 0),
    ("*a*\n*b*\nраз\nдва\nтри\nчетыре\nпять\nшесть", "1", "*a*\n*b*\nраз\nдва", 4),
    ("- a\n- b\n- c\n- d\n- e", "1-2", "- a\n- b\n- c", 2),
    ("[[reply_to:7]] раз\nдва\nтри\nчетыре", "1", "[[reply_to:7]] раз\nдва", 2),
    ("[[reply_to_current]] раз\n\nдва\n\nтри", "1", "[[reply_to_current]] раз\n\nдва", 1),
    ("раз\n```\nx\ny\n```\nдва\nтри\nчетыре", "1", "раз\n```", 6),
    ("раз\n\n\nдва\n\n\nтри\n\nчетыре", "1", "раз\n\n\nдва", 2),
    ("*вздыхает*\nнет, ну ты чего", "1", "*вздыхает*\nнет, ну ты чего", 0),
    (f"{Y}\nраз\nдва\nтри", "1", f"{Y}\nраз", 2),
    ("*действие* слова\nраз\nдва\nтри", "1", "*действие* слова\nраз", 2),
    ("*a*\n*b*\n*c*\n*d*\n*e*\n*f*", "2-3", "*a*\n*b*\n*c*\n*d*\n*e*\n*f*", 0),
    ("раз / два\nтри / четыре\nпять", "2", "раз / два\nтри / четыре\nпять", 0),
    ("## мысль\nраз\nдва\nтри\nчетыре", "1-2", "раз\nдва\nтри", 1),
    ("раз\nдва", "3-5", "раз\nдва", 0),
    ("а\nб\nв\nг", "", "а\nб\nв\nг", 0),
]


@pytest.mark.parametrize("text,length,want,cut", OLD_CASES)
def test_without_key_prep_branch_equals_the_old_cap_lines(text, length, want, cut):
    from app.turn2 import cap_lines, drop_meta
    assert cap_lines(drop_meta(text), length, 1) == (want, cut)


# --- ход целиком ------------------------------------------------------------------------------------------------

async def run(tmp_path, raw, extra, length="1", service=False):
    eng, ch = make(tmp_path, [thought(length=length), ChatResult(raw, [], "x:y")], extra=extra)
    await eng.reply([msg(OWNER, "расскажи", mid=5)])
    return eng, [t for _, t in ch.sent]


async def test_without_key_the_path_is_as_today_byte_for_byte(tmp_path):
    """Тот же ответ модели: без ключа — старый срез в prep (событие suppressed), хука нет, length_cut нет."""
    raw = "*a*\n*b*\nраз\nдва\nтри\nчетыре\nпять\nшесть"
    eng, sent = await run(tmp_path, raw, V2)
    assert sent == ["*a*", "*b*", "раз", "два"]                                   # cap_lines: 2 + 1 запас, всего ≤ 4
    ev = eng.db.events("suppressed")
    assert len(ev) == 1 and json.loads(ev[0]["data"])["what"] == "over_length"
    assert not eng.db.events("length_cut")
    eng2, sent2 = await run(tmp_path / "b", "а / б / в", V2)
    assert sent2 == ["а", "б", "в"] and not eng2.db.events("suppressed")           # « / » мимо среза — как сегодня
    

async def test_with_key_slash_bubbles_are_counted(tmp_path):
    eng, sent = await run(tmp_path, "а / б / в", voice(**KEY))
    assert sent == ["а", "б"]
    over = [json.loads(e["data"]) for e in eng.db.events("suppressed")]
    assert [o["what"] for o in over] == ["over_length"] and over[0]["lines"] == 1      # срезал хук, не prep
    assert len(eng.db.events("length_cut")) == 1


async def test_event_fields_on_cut(tmp_path):
    eng, sent = await run(tmp_path, "*a*\nраз / два / три\n*b*", voice(**KEY))
    d = json.loads(eng.db.events("length_cut")[0]["data"])
    assert sent == ["*a*", "раз", "два"]
    assert d["chat"] == OWNER and d["length"] == "1" and d["allow"] == 2 and d["hook"] is True and "mode" not in d
    assert (d["lines_raw"], d["actions_raw"]) == (5, 2) and d["lines_in"] == 5
    assert (d["lines_out"], d["actions_out"], d["sent"]) == (3, 1, 3)
    over = json.loads(eng.db.events("suppressed")[0]["data"])
    assert over["what"] == "over_length" and over["lines"] == 2 and over["length"] == "1"


async def test_event_without_cut(tmp_path):
    eng, sent = await run(tmp_path, "ну привет", voice(**KEY))
    d = json.loads(eng.db.events("length_cut")[0]["data"])
    assert sent == ["ну привет"] and d["hook"] is True and "skipped" not in d
    assert d["lines_in"] == d["lines_out"] == d["lines_raw"] == 1 and d["sent"] == 1
    assert not eng.db.events("suppressed")


async def test_event_hook_false_when_a_filter_dropped_the_text(tmp_path):
    from app.skills import Hook
    eng, ch = make(tmp_path, [thought(length="1"), ChatResult("раз два", [], "x:y")], extra=voice(**KEY))
    eng.reg.hooks.setdefault("outgoing", []).append(Hook("outgoing", lambda ctx, text: None, 20, "tests.eat"))
    eng.reg.hooks["outgoing"].sort(key=lambda h: h.order)
    await eng.reply([msg(OWNER, "расскажи", mid=5)])
    d = json.loads(eng.db.events("length_cut")[0]["data"])
    assert ch.sent == [] and d["hook"] is False and d["sent"] == 0 and "lines_in" not in d and d["lines_raw"] == 1


async def test_no_event_without_length_digits_and_on_v1(tmp_path):
    eng, sent = await run(tmp_path, "а\nб\nв\nг\nд", voice(**KEY), length="")
    assert sent == ["а", "б", "в", "г", "д"] and not eng.db.events("length_cut")      # пустая длина — предела нет
    eng1, ch1 = make(tmp_path / "v1", [ChatResult("а / б / в / г", [], "x:y")],
                     extra={"behavior": {"voice": KEY}})
    await eng1.reply([msg(OWNER, "расскажи", mid=5)])
    assert len(ch1.sent) == 4 and not eng1.db.events("length_cut")                    # v1 предела не кладёт


async def test_service_turn_is_cut_unless_uncapped(tmp_path):
    from app.engine import Ctx
    eight = "\n".join(f"пункт {i}" for i in range(8))
    eng, ch = make(tmp_path, [thought(length="1-2"), ChatResult(eight, [], "x:y")] * 3, extra=voice(**KEY))
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    assert len(await c.say("перескажи сводку", uncapped=True)) == 8
    assert len(eng.db.events("length_cut")) == 0
    eng.db.add_message(OWNER, "in", "ок")
    assert len(await Ctx(eng, OWNER, "owner", OWNER, []).say("перескажи сводку")) == 3
    assert len(eng.db.events("length_cut")) == 1


async def test_rethink_v2_first_pass_has_no_event(tmp_path):
    """Первый проход v2 ушёл в rethink — события нет; событие пишет только второй (настоящий) ход."""
    eng, ch = make(tmp_path, [thought(length="1"), ChatResult("ответ на первое", [], "x:y"),
                              thought(length="1"), ChatResult("ответ на всё", [], "x:y")], extra=voice(**KEY))
    real, calls = eng.llm.run, []

    async def run(req, run_tool, role="chat", max_rounds=8, on_step=None):
        calls.append(1)
        if len(calls) == 1:
            await eng.on_message(msg(OWNER, "а ещё я сегодня уволился", mid=2))
        return await real(req, run_tool, role=role, max_rounds=max_rounds, on_step=on_step)
    eng.llm.run = run
    await eng.reply([msg(OWNER, "короче слушай", mid=1)])
    assert [t for _, t in ch.sent] == ["ответ на всё"] and len(eng.db.events("length_cut")) == 1


# --- ключи: неверный тип; порядок хука; чистка; документация ------------------------------------------------------

@pytest.mark.parametrize("key,bad", [("lengthAfterHooks", "true"), ("lengthAfterHooks", 1), ("capInScene", "no"),
                                     ("capInScene", 0)])
def test_bad_key_types_are_dropped_with_a_load_log(caplog, key, bad):
    from app.config import persona_layer
    with caplog.at_level("WARNING", logger="config"):
        layer = persona_layer({"behavior": {"voice": {key: bad, "tinyReply": 0.2}}})
    assert layer["behavior"]["voice"] == {"tinyReply": 0.2} and key in caplog.text


def test_good_key_values_stay():
    from app.config import persona_layer
    v = persona_layer({"behavior": {"voice": {"lengthAfterHooks": True, "capInScene": False}}})
    assert v["behavior"]["voice"] == {"lengthAfterHooks": True, "capInScene": False}


def test_cap_length_is_the_last_outgoing_hook(tmp_path):
    eng, _ = make(tmp_path)
    hooks = eng.reg.hooks_for("outgoing")
    last = max(h.order for h in hooks)
    assert hooks[-1].func.__name__ == "cap_length" and hooks[-1].order == last == 999
    assert [h.func.__name__ for h in hooks].count("cap_length") == 1 and sum(h.order == 999 for h in hooks) == 1


async def test_length_cut_events_are_cleaned_by_think_input_days(tmp_path):
    from app.engine import Ctx
    from core.debug import thoughts
    eng, _ = make(tmp_path, extra={"debug": {"thinkInputDays": 2}})
    now = time.time()
    for ts in (now - 3 * 86400, now - 3600):
        eng.db.conn.execute("INSERT INTO events(ts, kind, data) VALUES (?, 'length_cut', '{}')", (ts,))
    await thoughts.hourly_digest(Ctx(eng, OWNER, "owner", OWNER, []))
    assert eng.db.conn.execute("SELECT COUNT(*) FROM events WHERE kind='length_cut'").fetchone()[0] == 1


def test_docs_mention_the_keys_and_the_event():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    setup = (root / "docs/setup.md").read_text(encoding="utf-8")
    arch = (root / "docs/architecture.md").read_text(encoding="utf-8")
    for k in ("lengthAfterHooks", "capInScene"):
        assert k in setup
    assert "cap_length" in arch and "length_cut" in arch and "order 999" in arch


# --- ред. 3: в сцене среза нет (behavior.voice.capInScene) ----------------------------------------------------------

FIVE = "раз\nдва\nтри\nчетыре\nпять"
NO_SCENE = {"capInScene": False}


async def run_scene(tmp_path, scene, extra, raw=FIVE, card=None):
    eng, ch = make(tmp_path, [thought(length="1", scene=scene), ChatResult(raw, [], "x:y")], extra=extra)
    if card:
        eng.db.set("scene:card", card)
    await eng.reply([msg(OWNER, "расскажи", mid=5)])
    return eng, [t for _, t in ch.sent]


@pytest.mark.parametrize("hooks", [False, True])
async def test_defaults_cut_in_scene_as_before(tmp_path, hooks):
    extra = voice(**(KEY if hooks else {}))
    _, sent = await run_scene(tmp_path, "сцена", extra)
    assert len(sent) < 5 and sent[:2] == ["раз", "два"]
    extra2 = voice(**({**KEY, "capInScene": True} if hooks else {"capInScene": True}))
    _, sent2 = await run_scene(tmp_path / "b", "сцена", extra2)
    assert sent2 == sent


@pytest.mark.parametrize("hooks", [False, True])
async def test_scene_with_cap_in_scene_false_is_not_cut(tmp_path, hooks):
    eng, sent = await run_scene(tmp_path, "сцена", voice(**NO_SCENE, **(KEY if hooks else {})))
    assert sent == ["раз", "два", "три", "четыре", "пять"]
    assert not eng.db.events("suppressed")
    if hooks:
        d = json.loads(eng.db.events("length_cut")[0]["data"])
        assert d["skipped"] == "scene" and d["hook"] is False and d["sent"] == 5
    else:
        assert not eng.db.events("length_cut")


async def test_scene_not_cut_but_bubble_limit_stays(tmp_path):
    raw = "\n\n".join(f"п{i}" for i in range(14))
    _, sent = await run_scene(tmp_path, "сцена", voice(**NO_SCENE, **KEY), raw=raw)
    assert 5 < len(sent) <= 10


@pytest.mark.parametrize("hooks", [False, True])
@pytest.mark.parametrize("scene", ["флирт", None, "нет"])
async def test_other_scene_values_are_cut_with_the_key_off(tmp_path, hooks, scene):
    eng, sent = await run_scene(tmp_path, scene, voice(**NO_SCENE, **(KEY if hooks else {})))
    assert len(sent) < 5 and eng.db.events("suppressed")
    if hooks:
        assert "skipped" not in json.loads(eng.db.events("length_cut")[0]["data"])


@pytest.mark.parametrize("hooks", [False, True])
async def test_service_turn_is_cut_with_the_key_off(tmp_path, hooks):
    from app.engine import Ctx
    eng, ch = make(tmp_path, [thought(length="1", scene="сцена"), ChatResult(FIVE, [], "x:y")] * 2,
                   extra=voice(**NO_SCENE, **(KEY if hooks else {})))
    eng.db.add_message(OWNER, "in", "ок")
    got = await Ctx(eng, OWNER, "owner", OWNER, []).say("перескажи сводку")
    assert len(got) < 5


@pytest.mark.parametrize("hooks", [False, True])
async def test_scene_ended_this_turn_is_cut(tmp_path, hooks):
    card = {"mode": "секстинг", "phase": "разгон", "ts": time.time()}       # сцена была на прошлом ходе
    eng, sent = await run_scene(tmp_path, "нет", voice(**NO_SCENE, **(KEY if hooks else {})), card=card)
    assert len(sent) < 5 and eng.db.events("suppressed")


def test_removed_keys_are_gone_from_code_and_docs():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    for f in ("app/text.py", "app/config.py", "app/turn2.py", "core/chat/length.py", "docs/setup.md", "docs/architecture.md"):
        s = (root / f).read_text(encoding="utf-8")
        assert "actionsInLength" not in s and "actionsMax" not in s, f
    assert "capInScene" in (root / "docs/setup.md").read_text(encoding="utf-8")
    assert "capInScene" in (root / "docs/architecture.md").read_text(encoding="utf-8")
