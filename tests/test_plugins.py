"""Плагины: поиск, совместимость, вкл/выкл на ходу, настройки по умолчанию, пульт."""
import json

from app.config import Config
from app.plugins import compatible, enabled, enabled_names, install, plugin_cfg, scan, toggle
from app.skills import discover
from tests.test_skills import OWNER, make, msg, octx


def test_compatible():
    assert compatible("", "0.2.0") and compatible(">=0.2", "0.2.0") and compatible(">=0.2,<1", "0.9.1")
    assert not compatible(">=0.3", "0.2.0") and not compatible("<0.2", "0.2.0") and not compatible("кривое", "0.2.0")
    assert compatible("0.2", "0.2.5") and not compatible("0.2", "0.3.0")


def test_builtin_plugins_found():
    names = {p.name for p in scan(["plugins"])}
    assert {"yandere", "relationship", "eggs"} <= names


async def test_toggle_on_the_fly(tmp_path):
    eng, ch = make(tmp_path)
    reg = eng.reg
    assert "yandere_set" in [t["name"] for t in reg.specs("owner")]
    assert any(h.module.endswith("yandere.yandere") for h in reg.hooks_for("flags"))
    toggle(eng.cfg, "yandere")                                   # выкл
    assert "yandere_set" not in [t["name"] for t in reg.specs("owner")]
    assert not any("yandere" in h.module for h in reg.hooks_for("flags"))
    from app.llm.base import ToolCall
    assert "No such tool" in await eng.run_tool(octx(eng), ToolCall("1", "yandere_set", {"on": True}))
    toggle(eng.cfg, "yandere")                                   # снова вкл
    assert enabled(eng.cfg, reg, "yandere")


async def test_relationship_plugin_in_prompt(tmp_path):
    from app.llm.base import ChatResult
    eng, ch = make(tmp_path, [ChatResult("ага", [], "x:y"), ChatResult("ага", [], "x:y")])
    p = eng.persona.root / "memory" / "relationship.md"
    p.write_text("---\nstage: 2\nstage_name: доверие\nstage_since: 2026-11-01\npoints: 40\n---\nжурнал")
    await eng.reply([msg(OWNER, "привет")])
    assert "stage 2" in eng.llm.reqs[-1].system
    toggle(eng.cfg, "relationship")
    await eng.reply([msg(OWNER, "ещё раз", mid=2)])
    assert "стадия 2" not in eng.llm.reqs[-1].system
    from core.life.proactive import stage
    assert stage(octx(eng)) == 1                                 # без плагина — как на первой стадии


def test_community_plugin_defaults_and_errors(tmp_path):
    root = tmp_path / "data" / "plugins"
    good, bad, dup = root / "hello", root / "future", root / "кривое имя"
    for d in (good, bad, dup):
        d.mkdir(parents=True)
    (good / "plugin.json").write_text(json.dumps({"name": "hello", "title": "Привет", "version": "0.1.0", "engine": ">=0.2",
                                                  "defaults": {"behavior": {"hello": {"word": "ку", "n": 1}}}}))
    (good / "main.py").write_text("from app.skills import tool\n\n@tool(access='guest')\nasync def hello_say(ctx) -> str:\n"
                                  "    \"\"\"Сказать привет.\"\"\"\n    from . import helper\n    return helper.WORD\n")
    (good / "helper.py").write_text("WORD = 'ку'\n")
    (bad / "plugin.json").write_text(json.dumps({"name": "future", "engine": ">=9"}))
    (bad / "main.py").write_text("raise SystemExit('не должен импортироваться')\n")
    (dup / "plugin.json").write_text(json.dumps({"name": "Кривое"}))
    cfg = Config({"paths": {"data": str(tmp_path / "data")}, "behavior": {"hello": {"n": 5}}})
    reg = discover("core", [])
    install(cfg, reg)
    assert "hello_say" in reg.tools and reg.tools["hello_say"].module == "ypeg_plugins.hello.main"
    assert cfg.get("behavior.hello.word") == "ку" and cfg.get("behavior.hello.n") == 5   # settings.json главнее
    assert reg.plugins["future"].error and not enabled(cfg, reg, "future")
    assert "Кривое" not in reg.plugins


async def test_panel_plugins_screen(tmp_path):
    eng, ch = make(tmp_path)
    from core.debug import panel as P
    text, kb = P.scr_plugins(octx(eng))
    assert any(b["callback_data"] == "pc:yandere" and "✅ 🔪 Yandere" in b["text"] for row in kb for b in row)
    (text, kb), _ = P.act(octx(eng), "pc:yandere")                           # карточка: описание и выключатель
    assert "Yandere" in text and "password" in text                         # summary из plugin.json, по-английски
    off = [b for row in kb for b in row if b["callback_data"] == "p:yandere"][0]
    assert off["text"] == "⛔ Turn off" and off["style"] == "danger"
    (text, kb), note = P.act(octx(eng), "p:yandere")
    assert "off" in note and "yandere" not in eng.cfg.get("plugins.enabled")
    assert [b for row in kb for b in row if b["callback_data"] == "p:yandere"][0]["style"] == "success"


def test_plugins_use_only_sdk():
    import re, pathlib
    pat = re.compile(r"^\s*(?:from|import)\s+(app(?:\.\w+)*|core|skills)\b(?:\s+import\s+(\w+))?", re.M)
    bad = []
    for p in pathlib.Path("plugins").rglob("*.py"):
        for m in pat.finditer(p.read_text(encoding="utf-8")):
            mod = m.group(1)
            if mod == "app.sdk":
                continue
            bad.append(f"{p}: {m.group(0).strip()}")
    assert bad == []


def test_enabled_whitelist(tmp_path):
    eng, ch = make(tmp_path)
    cfg = Config({"persona": {"plugins": {"recommended": ["eggs"]}}})
    assert enabled_names(cfg) == {"eggs"}                        # ключа нет → рекомендованные
    assert enabled_names(Config({})) == set()
    cfg = Config({"plugins": {"enabled": []}, "persona": {"plugins": {"recommended": ["eggs"]}}})
    assert enabled_names(cfg) == set()                           # [] — явно пусто
    assert toggle(cfg, "yandere") is True and enabled_names(cfg) == {"yandere"}
    assert toggle(cfg, "yandere") is False and enabled_names(cfg) == set()
    cfg = Config({"persona": {"plugins": {"recommended": ["eggs"]}}})
    assert toggle(cfg, "yandere") is True and enabled_names(cfg) == {"eggs", "yandere"}   # материализовали


async def test_eggs_from_persona_cfg(tmp_path):
    eng, ch = make(tmp_path, extra={"plugins": {"eggs": {"items": []}}})
    eng.cfg.set("persona.plugins.eggs", {"items": [{"match": "банан", "replies": ["ням"]}]})
    eng.cfg.set("plugins.eggs", {})
    await eng.reply([msg(OWNER, "дай банан")])
    assert [t for _, t in ch.sent] == ["ням"] and eng.llm.reqs == []
    assert plugin_cfg(octx(eng), "eggs")["items"][0]["match"] == "банан"


async def test_disabled_plugin_rules_not_in_prompt(tmp_path):
    from app.llm.base import ChatResult
    from app.plugins import persona_dirs
    eng, ch = make(tmp_path, [ChatResult("ок", [], "x:y")])
    eng.persona.extra = lambda: persona_dirs(eng.cfg, eng.reg)
    assert any("яндере-настроение" in d.body for d in eng.persona.folder("правила"))
    assert eng.persona.doc("memory/relationship.md").meta["stage"] == "1"
    eng.cfg.set("plugins.enabled", [])                           # выключен — правило не видно, даже с флагом
    assert not any("яндере-настроение" in d.body for d in eng.persona.folder("правила"))
    assert eng.persona.situational("привет", {"yandere"}) == []
    assert eng.persona.doc("правила/яндере.md") is None


def test_persona_layers(tmp_path):
    from app.persona import Persona
    a, b = tmp_path / "a", tmp_path / "b"
    (a / "правила").mkdir(parents=True); (b / "правила").mkdir(parents=True)
    (b / "правила" / "x.md").write_text("---\nwhen: always\n---\nиз плагина")
    (b / "правила" / "y.md").write_text("игрек")
    (a / "правила" / "y.md").write_text("корень")
    extra = [b]
    pr = Persona(a, extra=lambda: extra)
    assert pr.doc("правила/x.md").body == "из плагина"
    assert {d.name: d.body for d in pr.folder("правила")} == {"x.md": "из плагина", "y.md": "корень"}
    (b / "правила" / "x.md").write_text("---\nwhen: always\n---\nновое")
    import os; os.utime(b / "правила" / "x.md", (1, 2_000_000_000))
    assert pr.doc("правила/x.md").body == "новое"
    extra.clear()
    assert pr.doc("правила/x.md") is None


def test_plugin_defaults_override_engine_defaults(tmp_path):
    """DEFAULTS движка < plugin.json defaults < persona.json/settings.json."""
    from app.plugins import Plugin, apply_defaults
    p = Plugin(name="tok", path=tmp_path, defaults={"llm": {"maxTokens": 777, "x": 1}})
    cfg = Config({})
    apply_defaults(cfg, [p])
    assert cfg.get("llm.maxTokens") == 777 and cfg.get("llm.x") == 1 and cfg.get("llm.timeoutSec") == 90
    cfg = Config({"llm": {"maxTokens": 900}})
    apply_defaults(cfg, [p])
    assert cfg.get("llm.maxTokens") == 900
    cfg = Config({"llm": {"maxTokens": 1500}})               # задано явно, пусть и равно DEFAULTS
    apply_defaults(cfg, [p])
    assert cfg.get("llm.maxTokens") == 1500
    cfg = Config({})
    cfg.set("llm.maxTokens", 333, save=False)                # поменяли на ходу до установки
    apply_defaults(cfg, [p])
    assert cfg.get("llm.maxTokens") == 333


async def test_minor_persona_is_friends_only(tmp_path):
    """Персонажу меньше 18: в промпте — только дружба, стадия для «пишет первой» — 1, яндере не включается ни паролем, ни самой персоной."""
    from app.llm.base import ChatResult, ToolCall
    from core.life import state as S
    from core.life.proactive import stage
    eng, ch = make(tmp_path, [ChatResult("ага", [], "x:y")] * 3,
                   extra={"persona": {"age": 17}, "plugins": {"yandere": {"on": "вишенка", "off": "косточка"}}})
    (eng.persona.root / "memory" / "relationship.md").write_text(
        "---\nstage: 4\nstage_name: почти пара\nstage_since: 2026-11-01\npoints: 90\n---\nжурнал")
    await eng.reply([msg(OWNER, "привет вишенка")])
    req = eng.llm.reqs[-1]
    assert "under 18" in req.system and "stage 4" not in req.system
    assert not S.yandere_on(octx(eng)) and "yandere" not in str(req.messages[-1]["content"]).lower().replace("yandere_set", "")
    await eng.run_tool(octx(eng), ToolCall("1", "yandere_set", {"on": True}))
    assert not S.yandere_on(octx(eng))
    assert stage(octx(eng)) == 1
    eng.cfg.data["persona"]["age"] = 18                                # исполнилось — ограничения снимаются
    S.set_yandere(octx(eng), True, "test")
    assert S.yandere_on(octx(eng)) and stage(octx(eng)) == 4


def test_minor_age_from_persona_json():
    from app.config import persona_layer
    assert persona_layer({"age": 17})["persona"]["age"] == 17


def test_yandere_needs_password_and_takes_manner_from_persona(tmp_path):
    """Без пароля режима нет: ни инструмент, ни заметка. С паролем — как персона ведёт себя в нём, из «## яндере» реакции.md."""
    import asyncio
    import sys

    from app.plugins import persona_dirs
    eng, ch = make(tmp_path)
    y = sys.modules[[h.module for h in eng.reg.hooks_for("flags") if h.module.endswith("yandere.yandere")][0]]
    from app.engine import Ctx
    c = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "привет")])
    assert asyncio.run(y.yandere_set(c, True)) == "you do not have this mode" and not y.active(c)
    eng.cfg.set("plugins.yandere", {"on": "алыча", "off": "слива"})
    eng.persona.extra = lambda: persona_dirs(eng.cfg, eng.reg)
    asyncio.run(y.yandere_set(c, True))
    note = y.mode_note(c, "")
    assert y.active(c) and "алыча" in note and "одержимая влюблённость" in note              # шаблон плагина
    (eng.persona.root / "реакции.md").write_text("## яндере\nтихо слежу за ним и ревную по-своему\n", encoding="utf-8")
    note = y.mode_note(c, "")
    assert "тихо слежу" in note and "одержимо" not in note                              # раздел персоны главнее


def test_grudge_settings_live_in_attitude(tmp_path):
    """Обида за игнор — часть «Обид»: настройки plugins.attitude.ignore."""
    from core.life import grudge
    eng, ch = make(tmp_path, extra={"plugins": {"enabled": ["attitude"]}})
    assert eng.reg.core_owner["core.life.grudge"] == "attitude"
    assert grudge.cfg(octx(eng))["groupChance"] == 0.25
    eng.cfg.set("plugins.attitude", {"ignore": {"groupChance": 0.9}})
    c = grudge.cfg(octx(eng))
    assert c["groupChance"] == 0.9 and c["minH"] == 3.0


async def test_panel_board_shows_her_now_from_plugins(tmp_path):
    """Главный экран: блок «как персона сейчас» собирают плагины (хук status); сборка персонажа — в «Персонаж»."""
    import time
    from core.debug import panel as P
    eng, ch = make(tmp_path, extra={"plugins": {"enabled": ["life", "attitude", "promises"]}})
    eng.db.set("proactive", {"mood": "так себе", "why": "поругалась"})
    eng.db.set("promises", {"items": [{"what": "фото", "due": time.time() + 3600, "status": "open"}]})
    eng.db.event("turn", cost=0.25, prompt=11000, cached=10000, completion=500)   # 0,1 + 0,2 + 0,5 = 0,8 мл
    text, kb = P.scr_main(octx(eng))
    assert "<pre>" in text and "so-so — поругалась" in text and "фото · by" in text and "$0.25 · 1 turns" in text
    assert "water" in text and "≈ 1 ml" in text
    labels = [b["text"] for row in kb for b in row]
    assert "🎭 Persona ›" in labels and not any("Build" in x for x in labels)
    new = [b for row in kb for b in row if b["callback_data"] == "new?"][0]           # сначала подтверждение
    assert "Start chat over" in new["text"]
    (text, kb), _ = P.act(octx(eng), "new?")
    assert [b for row in kb for b in row if b["callback_data"] == "new"][0]["style"] == "danger"
