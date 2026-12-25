"""Наборы плагинов (docs/architecture.md §3, §12): выключил — следа нет; зависимости; пресеты; служебные ходы v2; манера из md."""
import json

from app.engine import Ctx
from app.llm.base import ChatResult
from app.plugins import PRESETS, apply_preset, enabled, enabled_names, plugin_of
from tests.test_skills import OWNER, make, msg

V2 = {"chat": {"turn": "v2"}}


def thought(**kw):
    base = {"other": "болтает", "feel": "норм", "want": "ответить", "form": "text", "length": "1"}
    return ChatResult(json.dumps({**base, **kw}, ensure_ascii=False), [], "x:y")


def _all_plugins(eng):
    return [p for p in eng.reg.plugins.values() if not p.error]


def test_sets_found_and_on_by_default(tmp_path):
    eng, _ = make(tmp_path)
    names = {p.name for p in _all_plugins(eng)}
    assert {"life", "gallery", "stickers", "memes", "proactive", "social", "work", "learning", "editor"} <= names
    assert enabled(eng.cfg, eng.reg, "core.life.sleep") and enabled(eng.cfg, eng.reg, "core.core.memory")
    assert plugin_of("core.life.sleep", eng.reg) == "life" and plugin_of("core.core.memory", eng.reg) is None


async def test_every_plugin_off_leaves_no_trace(tmp_path):
    """Каждый плагин по очереди: выключен → ни хуков, ни инструментов, ни задач, ни сигналов, ни шаблона реакций."""
    eng, _ = make(tmp_path, extra={**V2, "persona": {"age": 20}})
    from app import turn2
    from app.plugins import persona_dirs
    eng.persona.extra = lambda: persona_dirs(eng.cfg, eng.reg)
    for p in _all_plugins(eng):
        eng.cfg.set("plugins.disabled", [p.name])
        mine = lambda m: plugin_of(m, eng.reg) == p.name     # noqa: E731
        hooks = [h.func.__name__ for pt in eng.reg.hooks for h in eng.reg.hooks_for(pt) if mine(h.module)]
        tools = [t["name"] for t in eng.reg.specs("owner") if mine(eng.reg.tools[t["name"]].module)]
        jobs = [j for j in eng.reg.jobs.values() if mine(j.module) and eng.reg.is_on(j.module)]
        assert (hooks, tools, jobs) == ([], [], []), p.name
        ctx = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "я с одногруппницей кофе пил, скинь фотку")])
        await turn2.signals(eng, ctx)
        assert not [s for m, s in ctx.report["signals_by"] if mine(m)], p.name
        if p.persona_dir:
            assert p.persona_dir not in eng.persona.layers(), p.name
    eng.cfg.set("plugins.disabled", [])


def test_relationship_off_means_no_flirt_words(tmp_path):
    """Слова флирта и сцены — у плагина «Отношения»: выключен — их нет нигде, «пошлит» код не узнаёт."""
    from core.core import signals
    eng, _ = make(tmp_path)
    ctx = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "давай секс")])
    assert eng.persona.words("dirty") and "пошлит / двусмысленность" in signals.his_kind(ctx)
    eng.cfg.set("plugins.disabled", ["relationship"])
    assert eng.persona.words("dirty") is None and "пошлит / двусмысленность" not in signals.his_kind(ctx)


async def test_life_off_means_no_sleep_signal(tmp_path):
    eng, _ = make(tmp_path, extra=V2)
    from app import turn2
    from core.life import state as S
    eng.db.set("sleep", {"asleep": True, "since": 1, "wakeAt": 10**10})
    assert S.asleep(eng.db)
    ctx = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "привет")])
    on = [s for s in await turn2.signals(eng, ctx) if "asleep" in s]
    eng.cfg.set("plugins.disabled", ["life"])
    off = [s for s in await turn2.signals(eng, Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "привет")])) if "asleep" in s]
    assert on and off == []


def test_requires_and_presets(tmp_path):
    eng, _ = make(tmp_path)                                  # yandere requires relationship
    assert enabled(eng.cfg, eng.reg, "yandere")
    eng.cfg.set("plugins.disabled", ["relationship"])
    assert not enabled(eng.cfg, eng.reg, "yandere")          # зависимость выключена — молчит
    eng.cfg.set("plugins.disabled", [])
    on = apply_preset(eng.cfg, eng.reg, "assistant")
    assert set(on) >= {"work", "stickers"} and "life" not in enabled_names(eng.cfg, eng.reg)
    assert not enabled(eng.cfg, eng.reg, "core.life.proactive")
    apply_preset(eng.cfg, eng.reg, "full")
    assert {p.name for p in _all_plugins(eng)} <= enabled_names(eng.cfg, eng.reg)
    assert set(PRESETS) == {"assistant", "friend", "full"}


async def test_v2_service_turn_goes_through_thought(tmp_path):
    eng, ch = make(tmp_path, [thought(want="сказать что скучала"), ChatResult("эй", [], "x:y")], extra=V2)
    await eng.service_turn(OWNER, "Повод: давно не писал. Или NO_REPLY.")
    think, say = eng.llm.reqs
    assert "Повод" in think.messages[0]["content"] and "you want: сказать что скучала" in say.messages[-1]["content"]
    assert [t for _, t in ch.sent] == ["эй"]


async def test_v2_service_silence_only_if_allowed(tmp_path):
    eng, ch = make(tmp_path, [thought(form="silence"), ChatResult("напоминаю: созвон", [], "x:y")], extra=V2)
    await eng.service_turn(OWNER, "Напомни ему про созвон в 18:00.")
    assert [t for _, t in ch.sent] == ["напоминаю: созвон"]  # напоминание не проглатывается
    eng2, ch2 = make(tmp_path / "b", [thought(form="silence")], extra=V2)
    await eng2.service_turn(OWNER, "Можешь написать первой. Или NO_REPLY.")
    assert ch2.sent == [] and len(eng2.llm.reqs) == 1


def test_manner_section_from_numbers(tmp_path):
    from tools.builder.manner import apply, section
    sec = section({"dropCommas": 0.9, "dropEndDot": True, "lowerStart": 0.97, "capsChance": 0.35, "splitWords": 8})
    assert "запятых почти нет" in sec and "маленькой буквы" in sec and "раз из 3" in sec and "8 слов" in sec
    (tmp_path / "STYLE.ru.md").write_text("# стиль\n\n## Смешно\n- ахах\n")
    (tmp_path / "STYLE.en.md").write_text("# style\n")
    changed = apply(tmp_path, {"dropCommas": 0.9})
    assert len(changed) == 2 and "## Смешно" in (tmp_path / "STYLE.ru.md").read_text()
    assert "almost no commas" in (tmp_path / "STYLE.en.md").read_text()
    assert apply(tmp_path, {"dropCommas": 0.9}) == []                                   # повторно — без изменений
    apply(tmp_path, {"dropCommas": 0.5})
    assert (tmp_path / "STYLE.ru.md").read_text().count("## Как выглядят мои сообщения") == 1


async def test_v2_does_not_rewrite_form_in_code(tmp_path):
    chat = {"style": {"chat": {"dropCommas": 1.0, "lowerStart": 1.0, "splitWords": 3}}}
    eng, ch = make(tmp_path, [thought(), ChatResult("Ну, я тут сижу и думаю", [], "x:y")], extra={**V2, **chat})
    await eng.reply([msg(OWNER, "привет")])
    assert [t for _, t in ch.sent] == ["Ну, я тут сижу и думаю"]                       # v2: форма из md персоны, не кодом
    eng1, ch1 = make(tmp_path / "v1", [ChatResult("Ну, я тут сижу и думаю", [], "x:y")], extra=chat)
    await eng1.reply([msg(OWNER, "привет")])
    assert [t for _, t in ch1.sent] != ["Ну, я тут сижу и думаю"]                      # v1 — как раньше


def test_sdk_signal_and_module_on(tmp_path):
    from app import sdk
    eng, _ = make(tmp_path)
    ctx = Ctx(eng, OWNER, "owner", OWNER, [])
    assert sdk.module_on(ctx, "life.sleep")
    eng.cfg.set("plugins.disabled", ["life"])
    assert not sdk.module_on(ctx, "life.sleep") and sdk.module_on(ctx, "core.memory")

    @sdk.signal(order=7)
    def x(ctx):
        return "факт"
    assert x.__skill_hook__ == {"point": "signals", "order": 7}


def test_reaction_alone_only_for_short_message(tmp_path):
    from app.engine import Ctx
    from core.core.react import enough
    from tests.test_skills import OWNER, make, msg
    from app.llm.base import ChatResult
    eng, ch = make(tmp_path, [ChatResult("ок", [], "x:y")])
    one = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "ахах")])
    many = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "сейчас ты мне больше нравишься"), msg(OWNER, "шаришь")])
    ask = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "ты где?")])
    assert enough(one) and not enough(many) and not enough(ask)


def test_free_now_holds_until_block_end(tmp_path):
    import time as _t
    from core.life import state as S
    from tests.test_skills import make
    from app.llm.base import ChatResult
    eng, ch = make(tmp_path, [ChatResult("ок", [], "x:y")])
    eng.db.set("busy", {"until": _t.time() + 3600, "why": "пары", "byPlan": True})
    assert S.busy(eng.db) and S.free_now(eng.db)
    assert not S.busy(eng.db) and S.freed(eng.db)                # план не вернёт занятость до конца блока


def test_slash_bubbles():
    from core.chat.replicas import slash_bubbles
    assert slash_bubbles(None, "шаришь он /") == "шаришь он"
    assert slash_bubbles(None, "да / тут я") == "да\nтут я"
    assert slash_bubbles(None, "глянь https://a.b/c / d") == "глянь https://a.b/c / d"
    assert slash_bubbles(None, "и/или") == "и/или"


def test_free_plugin_button(tmp_path):
    import sys
    import time as _t
    from core.life import state as S
    from tests.test_skills import make
    from app.engine import Ctx
    from app.llm.base import ChatResult
    eng, ch = make(tmp_path, [ChatResult("ок", [], "x:y")])
    mod = sys.modules[[h.module for h in eng.reg.hooks_for("panel") if h.module.endswith("free")][0]]
    ctx = Ctx(eng, 1, "owner", 1, [])
    assert mod.menu_button(ctx) is None
    eng.db.set("busy", {"until": _t.time() + 3600, "why": "пары", "byPlan": True})
    assert "💼 Busy until" in mod.menu_button(ctx)[0]["text"] and "free now" in mod.menu_button(ctx)[0]["text"]
    (text, kb), note = mod.on_press(ctx, "free:now")
    assert not S.busy(eng.db) and S.freed(eng.db) and mod.menu_button(ctx) is None


def test_closeness_grows_with_chat(tmp_path):
    import time as _t
    from app.engine import Ctx
    from core.people import closeness as C
    from tests.test_skills import GUEST, OWNER, make
    from app.llm.base import ChatResult
    eng, ch = make(tmp_path, [ChatResult("ок", [], "x:y")])
    g = Ctx(eng, GUEST, "guest", GUEST, [])
    first = C.closeness_note(g, "")
    assert "stranger" in first and "tell nothing about yourself" in first and "until they say who they are" in first
    assert "If your notes here do not say who they are" in first
    assert "oblige" not in first and "interrogation" not in first      # how she keeps the distance is the persona's own file
    assert C.closeness_note(Ctx(eng, OWNER, "owner", OWNER, []), "") is None
    for i in range(40):
        eng.db.add_message(GUEST, "in" if i % 2 else "out", f"м{i}", tg_id=1000 + i)
    eng.db.conn.execute("UPDATE messages SET ts=? WHERE chat_id=?", (_t.time() - 3 * 86400, GUEST))
    assert "acquaintance" in C.closeness_note(g, "") and "stranger" not in C.closeness_note(g, "")
    assert "tell nothing about yourself" not in C.closeness_note(g, "")


def test_group_gets_reactions_and_stickers_not_photos(tmp_path):
    from tests.test_skills import make
    from app.llm.base import ChatResult
    eng, ch = make(tmp_path, [ChatResult("ок", [], "x:y")])
    names = {s["name"] if "name" in s else s["function"]["name"] for s in eng.reg.specs("group")}
    assert {"react_message", "sticker_send", "gif_send"} <= names
    assert not names & {"media_send", "voice_send", "file_read", "reach_out", "block_person"}


def test_meme_hint_needs_real_overlap(tmp_path):
    import time as _t
    from app.engine import Ctx
    from core.chat import memes as M
    from tests.test_skills import OWNER, make, msg
    from app.llm.base import ChatResult
    eng, ch = make(tmp_path, [ChatResult("ок", [], "x:y")])
    f = tmp_path / "m.jpg"
    f.write_bytes(b"x")
    eng.db.conn.execute("INSERT INTO pics(file, ext, size, kind, status, is_meme, nsfw, description, text, joke, tags, caption, added) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (str(f), ".jpg", 1, "photo", "ok", 1, 0, "люди у костра готовят",
                        "more than two people in the kitchen", "третий лишний на кухне", "кухня, готовка, третий", "", _t.time()))
    eng.cfg.data.setdefault("behavior", {})["memes"] = {"hint": 1.0}
    long = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "мне друг кинул фото номера там третий в кресле сидит кухня")])
    assert M.meme_hint(long, "x" * 50) is None                  # пара случайных слов из длинной фразы — не «в тему»
    short = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "третий лишний на кухне")])
    assert "meme on topic" in (M.meme_hint(short, "x" * 50) or "")


async def test_gallery_honest_about_own_photos(tmp_path, monkeypatch):
    from app.engine import Ctx
    from core.chat import gallery as G
    from tests.test_skills import OWNER, make, msg
    from app.llm.base import ChatResult
    eng, ch = make(tmp_path, [ChatResult("ок", [], "x:y")])
    f = tmp_path / "a.jpg"
    f.write_bytes(b"x")
    eng.db.set("gallery", {"items": [
        {"id": "c1", "file": str(f), "ext": ".jpg", "kind": "me", "description": "my ginger cat on laptop at night in bed / кот на ноутбуке ночью"},
        {"id": "w1", "file": str(f), "ext": ".jpg", "kind": "me", "flirt": True, "private": True,
         "description": "late-night selfie in bed white tank top / ночное селфи в кровати белая майка"}]})
    monkeypatch.setattr(G.S, "stage", lambda ctx: 1)
    ctx = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "а есть ночное селфи в кровати в белой майке?")])
    out = await G.media_send(ctx, "me", "ночное селфи в кровати белая майка")
    assert "from «флирт»" in out and "NOTHING" in out                       # не подменяет котом
    note = G.own_photos(ctx, "")
    assert "белая майка (флирт" in note and "кот на ноутбуке ночью (everyone)" in note
    monkeypatch.setattr(G.S, "stage", lambda ctx: 3)
    ask = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "скинь своё фото")])
    assert G.flirting(ask)


async def test_sdk_look_asks_vision_with_images_and_is_silent_on_error(tmp_path):
    from app import sdk
    from app.llm.base import ChatResult, LLMError
    eng, _ = make(tmp_path)
    ctx = Ctx(eng, OWNER, "owner", OWNER, [])
    seen = []

    class V:
        async def chat(self, req, role="chat", prefer=None):
            seen.append((role, req.messages[0]["content"]))
            if len(seen) > 1:
                raise LLMError("refused")
            return ChatResult('{"ok": true}', [], "x:y")
    eng.llm = V()
    assert await sdk.look(ctx, [b"\x89PNG....", b"\xff\xd8jpg"], "ок?") == '{"ok": true}'
    role, content = seen[0]
    assert role == "vision" and content[0]["text"] == "ок?"
    assert content[1]["image_url"]["url"].startswith("data:image/png") and content[2]["image_url"]["url"].startswith("data:image/jpeg")
    assert await sdk.look(ctx, [b"x"], "ок?") == ""                    # ошибка/отказ — пусто, не исключение
    seen.clear()
    eng.cfg.data.setdefault("models", {})["photocheck"] = None
    await sdk.look(ctx, [b"x"], "?", role="photocheck")                  # своей модели нет — обычное зрение
    eng.cfg.data["models"]["photocheck"] = "openrouter:some/sharper"
    await sdk.look(ctx, [b"x"], "?", role="photocheck")                  # есть models.photocheck — роль персоны
    assert [r for r, _ in seen] == ["vision", "photocheck"]


def test_reaction_alias_setting_finds_emoji_with_variation_selector(tmp_path):
    """Замены — только настройкой telegram.reactionAliases; ключ без VS16 находит эмодзи с VS16; без настройки
    эмодзи уходит как есть."""
    import asyncio
    from app.engine import Ctx
    from core.core import react as R
    from tests.test_skills import OWNER, make, msg
    from app.llm.base import ChatResult
    eng, ch = make(tmp_path, [ChatResult("ок", [], "x:y")])
    got = []

    async def react(chat_id, msg_id, emoji):
        got.append(emoji)
        return True
    ch.react = react
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "ахах", mid=7)])
    eng.cfg.data.setdefault("behavior", {})["reactions"] = {"gapMin": 0, "repeatH": 0}
    assert not hasattr(R, "DEFAULT_ALIASES")
    assert asyncio.run(R.react_message(c, "😏", 7)).startswith("Reaction set")
    assert got == ["😏"]
    eng.cfg.data.setdefault("telegram", {})["reactionAliases"] = {"☺": "😎"}
    asyncio.run(R.react_message(c, "☺\ufe0f", 7))
    asyncio.run(R.react_message(c, "☺", 7))
    assert got[1:] == ["😎", "😎"]
