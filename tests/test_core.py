from pathlib import Path
from typing import Annotated, Literal, Optional

import pytest

from app.config import Config
from app.db import DB, fts_query
from app.llm.anthropic_native import to_anthropic
from app.llm.base import ChatResult, LLMError, ToolCall
from app.llm.router import LLM, split_ref
from app.persona import Persona, parse_fm
from app.skills import build_tool, discover
from app.text import split_bubbles, is_silent


# --- навыки ---------------------------------------------------------------------
async def _f(ctx, query: Annotated[str, "что искать"], mood: Literal["весело", "грустно"] = "весело",
             n: Optional[int] = None, tags: list[str] | None = None) -> str:
    """Описание инструмента."""
    return "ok"


def test_schema_from_signature():
    t = build_tool(_f, {"access": "guest", "name": "f", "description": None})
    p = t.parameters
    assert t.description == "Описание инструмента."
    assert p["required"] == ["query"]
    assert p["properties"]["query"] == {"type": "string", "description": "что искать"}
    assert p["properties"]["mood"]["enum"] == ["весело", "грустно"]
    assert p["properties"]["n"] == {"type": "integer"}
    assert p["properties"]["tags"]["type"] == "array"
    assert "ctx" not in p["properties"] and t.wants_ctx


def test_access_levels():
    t = build_tool(_f, {"access": "trusted", "name": "f", "description": None})
    assert t.allowed("owner") and t.allowed("trusted")
    assert not t.allowed("guest") and not t.allowed("group") and not t.allowed(None)


def test_discover_core():
    reg = discover("core")
    assert {"memory_search", "react_message"} <= set(reg.tools)
    assert reg.hooks_for("outgoing")


# --- база ------------------------------------------------------------------------
def test_db_messages_search_state(tmp_path):
    db = DB(tmp_path / "t.db")
    db.add_message(1, "in", "Пойдём завтра в боулинг?", sender_id=1)
    db.add_message(1, "out", "ну давай", sender_id=None)
    db.add_message(2, "in", "боулинг с ребятами", sender_id=2)
    assert len(db.search("боулингом")) == 2           # префикс слова, разные формы
    assert len(db.search("боулинг", chat_id=1)) == 1
    assert db.search("a - b") == []                     # операторы FTS из текста не ломают запрос
    db.set("sleep", {"asleep": True})
    assert db.get("sleep") == {"asleep": True}
    db.append_history(1, [{"role": "user", "content": "привет"}])
    assert db.history(1) == [{"role": "user", "content": "привет"}]
    db.new_session(1)
    assert db.history(1) == []
    db.close()
    DB(tmp_path / "t.db").close()                       # повторное открытие: миграции не падают


def test_fts_query_escapes():
    assert '"' not in fts_query('"; DROP') or fts_query('"; DROP').count('"') % 2 == 0


# --- модели ----------------------------------------------------------------------
def test_split_ref():
    assert split_ref("ollama:qwen3:8b") == ("ollama", "qwen3:8b")
    assert split_ref("openrouter:deepseek/deepseek-v4.1-flash") == ("openrouter", "deepseek/deepseek-v4.1-flash")


def test_to_anthropic_tools_roundtrip():
    msgs = [
        {"role": "user", "content": "кинь стикер"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "sticker_send", "arguments": '{"about": "смех"}'}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "Отправлен"},
        {"role": "user", "content": "ахах"},
    ]
    out = to_anthropic(msgs)
    assert [m["role"] for m in out] == ["user", "assistant", "user"]
    assert out[1]["content"][0] == {"type": "tool_use", "id": "c1", "name": "sticker_send", "input": {"about": "смех"}}
    assert out[2]["content"][0]["type"] == "tool_result" and out[2]["content"][1]["text"] == "ахах"


def test_presets_build_providers():
    llm = LLM({}, {"chat": "ollama:qwen3:8b"})
    p = llm.provider("ollama")
    assert "11434" in str(p.client.base_url)
    a = LLM({}, {}).provider("anthropic")
    assert a.name == "anthropic"
    with pytest.raises(LLMError):
        LLM({}, {}).provider("нетакого")


class FakeProvider:
    supports_tools = True
    supports_vision = True

    def __init__(self, name, script):
        self.name, self.script, self.calls = name, list(script), []

    async def chat(self, model, req):
        self.calls.append(req)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


async def test_fallback_and_tool_loop():
    llm = LLM({}, {"chat": "a:m1", "fallback": ["b:m2"]})
    llm._providers["a"] = FakeProvider("a", [LLMError("402")])
    llm._providers["b"] = FakeProvider("b", [
        ChatResult("", [ToolCall("c1", "echo", {"x": 1})], "b:m2"),
        ChatResult("готово", [], "b:m2"),
    ])
    from app.llm.base import ChatRequest
    seen = []

    async def run_tool(call):
        seen.append(call.arguments)
        return "эхо"
    res, added = await llm.run(ChatRequest(system="s", messages=[{"role": "user", "content": "hi"}]), run_tool)
    assert res.text == "готово" and seen == [{"x": 1}]
    assert [m["role"] for m in added] == ["assistant", "tool", "assistant"]


# --- текст -------------------------------------------------------------------------
def test_bubbles():
    b = split_bubbles("привет\n\nкак ты\nчё делаешь / я тут\n\nNO_REPLY")
    assert [x.text for x in b] == ["привет", "как ты", "чё делаешь", "я тут"]
    b = split_bubbles("[[reply_to:42]] ага\n\n<reply_to:7> и вот")
    assert (b[0].text, b[0].reply_to) == ("ага", 42) and b[1].reply_to == 7
    assert split_bubbles("[[reply_to_current]] да")[0].reply_to == -1
    assert len(split_bubbles("- раз\n- два")) == 1     # списки не режем
    assert is_silent("NO_REPLY") and is_silent("  ")


# --- персона -----------------------------------------------------------------------
def test_persona(tmp_path):
    (tmp_path / "правила").mkdir()
    (tmp_path / "факты").mkdir()
    (tmp_path / "SOUL.md").write_text("Ты Аня.")
    (tmp_path / "правила" / "a.md").write_text("---\nwhen: always\n---\nвсегда")
    (tmp_path / "правила" / "b.md").write_text("---\nwhen: keys\nkeys: [фото, стикер]\n---\nпро медиа")
    (tmp_path / "правила" / "c.md").write_text("---\nwhen: yandere\n---\nяндере")
    (tmp_path / "факты" / "кот.md").write_text("---\nkeys: [кот, кошк]\n---\nУ неё кот Барсик.")
    p = Persona(tmp_path)
    assert p.stable() == "Ты Аня.\n\nвсегда"
    assert p.situational("кинь фото", set()) == ["про медиа"]
    assert p.situational("привет", {"yandere"}) == ["яндере"]
    assert "Барсик" in p.lore("у тебя есть кошка?") and p.lore("привет") == ""
    assert parse_fm("без шапки").body == "без шапки"


def test_persona_words_add_up_over_layers_and_skip_broken_lines(tmp_path, caplog):
    """words.md: слова персоны добавляются к шаблону плагина, убрать слово шаблона нельзя; кривой шаблон — пропуск."""
    tpl, own = tmp_path / "tpl", tmp_path / "own"
    tpl.mkdir()
    own.mkdir()
    (tpl / "words.md").write_text("# шаблон\n## flirt\n<!-- комментарий -->\n- `скуча`\n- кот(ик\n## other\n- x\n")
    (own / "words.md").write_text("## Flirt\nне пункт\n- милая\n")
    p = Persona(own, extra=lambda: [tpl])
    rx = p.words("flirt")
    assert rx.search("СКУЧАЮ") and rx.search("милая") and not rx.search("котик") and not rx.search("не пункт")
    assert "кот(ик" in caplog.text and p.words("dirty") is None and not p.words("flirt").search("x")
    (own / "words.md").write_text("## flirt\n")
    assert p.words("flirt").search("скучаю")                     # пустой раздел персоны не выключает шаблон


# --- конфиг: settings.json + persona.json ------------------------------------------
import json as _json


def _setup_instance(tmp_path, monkeypatch, settings=None, persona=None, pid="p", where="personas"):
    monkeypatch.chdir(tmp_path)
    for k in ("PERSONA", "YPEG_SETTINGS", "YPEG_ENV"):
        monkeypatch.delenv(k, raising=False)
    if settings is not None:
        (tmp_path / "settings.json").write_text(_json.dumps(settings, ensure_ascii=False), encoding="utf-8")
    if persona is not None:
        d = tmp_path / where / pid
        d.mkdir(parents=True)
        (d / "persona.json").write_text(_json.dumps(persona, ensure_ascii=False), encoding="utf-8")
        return d


def test_load_settings_and_persona(tmp_path, monkeypatch):
    _setup_instance(tmp_path, monkeypatch,
                    settings={"persona": "p", "owner": {"id": 42, "name": "Друг"},
                              "behavior": {"voice": {"mat": 0.5}}},
                    persona={"id": "p", "name": "Пэ", "tz": "Europe/Moscow", "gender": "m",
                             "style": {"chat": {"splitWords": 7}},
                             "behavior": {"voice": {"mat": 0.01, "tinyReply": 0.2}},
                             "plugins": {"recommended": ["eggs"]}})
    cfg = Config.load()
    assert cfg.get("persona.name") == "Пэ" and cfg.get("persona.tz") == "Europe/Moscow"
    assert cfg.get("persona.gender") is None and cfg.get("persona.id") == "p"     # old key — ignored, not an error
    assert cfg.get("style.chat.splitWords") == 7
    assert cfg.owner_id == 42
    assert cfg.get("behavior.voice.mat") == 0.5 and cfg.get("behavior.voice.tinyReply") == 0.2   # settings главнее
    assert cfg.get("persona.plugins.recommended") == ["eggs"]
    cfg.set("plugins.enabled", ["eggs"])                       # пишет только в settings.json
    raw = _json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert raw["plugins"]["enabled"] == ["eggs"] and raw["persona"] == "p"
    assert "plugins" in _json.loads((tmp_path / "personas/p/persona.json").read_text(encoding="utf-8"))
    assert "enabled" not in _json.loads((tmp_path / "personas/p/persona.json").read_text(encoding="utf-8"))["plugins"]


def test_private_persona_wins(tmp_path, monkeypatch):
    _setup_instance(tmp_path, monkeypatch, settings={"persona": "p"}, persona={"name": "публичная"})
    priv = tmp_path / "data" / "personas" / "p"
    priv.mkdir(parents=True)
    (priv / "persona.json").write_text(_json.dumps({"name": "приватная"}, ensure_ascii=False), encoding="utf-8")
    cfg = Config.load()
    assert Path(cfg.get("persona.dir")).resolve() == priv.resolve()
    assert cfg.get("persona.name") == "приватная"


def test_unknown_persona_exits(tmp_path, monkeypatch):
    _setup_instance(tmp_path, monkeypatch, settings={"persona": "nope"}, persona={"name": "А"}, pid="aa")
    (tmp_path / "personas" / "bb").mkdir()
    with pytest.raises(SystemExit) as e:
        Config.load()
    assert "nope" in str(e.value) and "aa" in str(e.value) and "bb" in str(e.value)
    _setup_instance(tmp_path, monkeypatch, settings={})                         # персона не выбрана вовсе
    with pytest.raises(SystemExit) as e:
        Config.load()
    assert "aa" in str(e.value)


def test_state_paths_default(tmp_path, monkeypatch):
    _setup_instance(tmp_path, monkeypatch, settings={"persona": "p"}, persona={"name": "Пэ"})
    cfg = Config.load()
    assert Path(cfg.get("paths.state")) == Path("data") / "p"
    assert Path(cfg.get("paths.db")) == Path("data") / "p" / "ypeg.db"
    assert Path(cfg.get("paths.gallery")) == Path("data") / "p" / "gallery"
    assert Path(cfg.get("telegram.session")) == Path("data") / "p" / "telegram.session"
    (tmp_path / "settings.json").write_text(_json.dumps({"persona": "p", "paths": {"data": "/srv", "state": "/st"}}),
                                            encoding="utf-8")
    cfg = Config.load()
    assert Path(cfg.get("paths.db")) == Path("/st/ypeg.db")                     # заданное в settings не трогаем


def test_env_persona_overrides(tmp_path, monkeypatch):
    _setup_instance(tmp_path, monkeypatch, settings={"persona": "p"}, persona={"name": "Пэ"})
    q = tmp_path / "personas" / "q"
    q.mkdir()
    (q / "persona.json").write_text(_json.dumps({"name": "Кью"}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("PERSONA", "q")
    assert Config.load().get("persona.name") == "Кью"
    assert Config.load(persona="p").get("persona.name") == "Пэ"                 # аргумент главнее env
    other = tmp_path / "other.json"
    other.write_text(_json.dumps({"persona": "p", "owner": {"id": 7}}), encoding="utf-8")
    monkeypatch.delenv("PERSONA")
    monkeypatch.setenv("YPEG_SETTINGS", str(other))
    assert Config.load().owner_id == 7


def test_find_persona_and_roots(tmp_path):
    from app.config import find_persona, persona_roots
    assert persona_roots(Config({"paths": {"data": "/d"}})) == [Path("/d/personas"), Path("personas")]
    assert persona_roots(Config({"personas": {"paths": ["/x"]}})) == [Path("/x")]
    (tmp_path / "b" / "p").mkdir(parents=True)
    assert find_persona("p", [tmp_path / "a", tmp_path / "b"]) == tmp_path / "b" / "p"


async def test_empty_answer_retried_without_reasoning():
    """Модель «продумала» весь лимит и вернула пустоту — повтор без размышлений (так сломалась ночная память)."""
    from app.llm.base import ChatRequest
    llm = LLM({}, {"chat": "a:m1"}, {"reasoning": {"service": "low"}})
    p = llm._providers["a"] = FakeProvider("a", [ChatResult("", [], "a:m1", reasoning="думаю…"), ChatResult("{}", [], "a:m1")])
    res = await llm.chat(ChatRequest(system="s", messages=[{"role": "user", "content": "x"}], reasoning="low"), role="service")
    assert res.text == "{}" and [c.reasoning for c in p.calls] == ["low", "none"]


def test_old_persona_object_hints_migrate(tmp_path, monkeypatch):
    _setup_instance(tmp_path, monkeypatch, settings={"persona": {"name": "Вика", "dir": "/persona"}})
    with pytest.raises(SystemExit) as e:
        Config.load()
    assert "старый формат" in str(e.value)


def test_settings_path_is_directory(tmp_path, monkeypatch):
    _setup_instance(tmp_path, monkeypatch)
    (tmp_path / "settings.json").mkdir()                     # docker создаёт папку на месте несуществующего файла
    with pytest.raises(SystemExit) as e:
        Config.load()
    assert "settings.example.json" in str(e.value)


def test_media_role_falls_back_to_vision_then_chat():
    from app.llm.router import LLM
    llm = LLM({}, {"chat": "a:chat", "vision": "a:vis", "fallback": ["a:fb"]})
    assert llm.refs("media") == ["a:vis", "a:fb"]
    assert LLM({}, {"chat": "a:chat"}).refs("media") == ["a:chat"]
    only = LLM({}, {"chat": "a:chat", "vision": "a:vis", "media": "free:x"})
    assert only.refs("media") == ["free:x"] and only.refs("vision") == ["a:vis"]


def test_people_photos_never_go_to_media_role():
    """Фото от людей (vision.py) и переписка (service) — не в media: туда может стоять бесплатный провайдер."""
    import pathlib
    import re
    root = pathlib.Path(__file__).resolve().parents[1]
    media = {str(p.relative_to(root)) for p in [*root.glob("core/**/*.py"), *root.glob("plugins/**/*.py")]
             if re.search(r'role="media"', p.read_text(encoding="utf-8"))}
    assert media == {"core/chat/gallery_inbox.py", "core/chat/stickers.py", "core/chat/gifs.py", "core/chat/memes.py"}


def test_rules_every_turn_and_by_language(tmp_path):
    """when: every — каждый ход, последней (памятка у самого ответа); lang: — только в чате на этом языке."""
    from app.persona import Persona
    (tmp_path / "правила").mkdir()
    (tmp_path / "правила" / "a.md").write_text("---\nwhen: every\n---\nпамятка")
    (tmp_path / "правила" / "b.md").write_text("---\nwhen: flirt\nlang: ru\n---\nфлирт по-русски")
    (tmp_path / "правила" / "c.md").write_text("---\nwhen: always\n---\nвсегда")
    p = Persona(tmp_path)
    assert p.situational("привет", set()) == ["памятка"]
    assert p.situational("привет", {"flirt", "lang_ru"}) == ["флирт по-русски", "памятка"]
    assert p.situational("привет", {"flirt", "lang_en"}) == ["памятка"]
    assert "памятка" not in p.stable() and "всегда" in p.stable()



def test_action_split_into_bubbles_keeps_its_asterisks():
    """Модель разбила действие строкой посреди звёздочек — каждый пузырь в своих (2026-12-18, «*сползаю…» / «…вверх*»)."""
    from app.text import split_bubbles
    got = [b.text for b in split_bubbles("ща\n*сползаю губами на ключицу\nтяну зубами футболку вверх*\nне шевелись")]
    assert got == ["ща", "*сползаю губами на ключицу*", "*тяну зубами футболку вверх*", "не шевелись"]
    got = [b.text for b in split_bubbles("*беру глубже / не отпускаю / смотрю снизу*")]
    assert got == ["*беру глубже*", "*не отпускаю*", "*смотрю снизу*"]
    assert [b.text for b in split_bubbles("*целую* / ммм / 5*3 это 15")] == ["*целую*", "ммм", "5*3 это 15"]
