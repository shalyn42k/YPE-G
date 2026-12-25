"""Примеры-персоны (personas/mai, personas/max) на одном движке: полный набор файлов, чужая персона не протекает."""
import json
import re
import shutil
import time
from pathlib import Path

import pytest

from app.channels.console import ConsoleChannel
from app.config import Config
from app.db import DB
from app.engine import Engine
from app.llm.base import ChatResult
from app.persona import Persona
from app.plugins import install
from app.skills import discover
from tests.test_engine import ScriptLLM

OWNER = 100
PERSONAS = Path(__file__).resolve().parents[1] / "personas"
MAX = PERSONAS / "max"
ANYA_RX = re.compile(r"anya|\bань?я\b|\bани\b|\bаню\b", re.I)
FILE_SET = {
    "persona.json", "IDENTITY.md", "SOUL.md", "STYLE.md", "USER.md", "MEMORY.md", "примеры.md",
    *(f"правила/{n}.md" for n in ("группа", "дело", "медиа", "отношения", "сон")),
    *(f"факты/{n}.md" for n in ("аниме-игры", "еда", "внешность", "комната", "люди", "магазин", "мнения", "музыка", "мы",
                               "принципы", "путешествия", "распорядок", "тиктоки", "учёба", "хочу-в-себе")),
    *(f"memory/{n}.md" for n in ("юмор", "mood", "life-log")),
    *(f"guest/{n}.md" for n in ("IDENTITY", "SOUL", "STYLE", "примеры", "реплики")),
    *(f"guest/правила/{n}.md" for n in ("владелец", "группа", "медиа", "сон")),
    *(f"guest/факты/{n}.md" for n in ("аниме-игры", "еда", "внешность", "комната", "люди", "магазин", "мнения", "музыка",
                                     "принципы", "путешествия", "распорядок", "тиктоки", "учёба", "хочу-в-себе")),
}
FOREIGN = re.compile(r"яндере", re.I)                 # плагин не включён — его правила не протекают


def make_max(tmp_path, script):
    persona = tmp_path / "personas" / "max"
    shutil.copytree(MAX, persona)
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"persona": "max", "owner": {"id": OWNER, "name": "Друг", "tz": "Europe/Moscow"},
                                    "personas": {"paths": [str(tmp_path / "personas")]},
                                    "paths": {"data": str(tmp_path / "data")},
                                    "plugins": {"enabled": []},
                                    "chat": {"debounceSec": 0, "humanDelay": False}}), encoding="utf-8")
    cfg = Config.load(str(settings), persona="max")
    assert cfg.get("persona.dir") == str(persona)
    reg = discover("core", [])
    install(cfg, reg)
    eng = Engine(cfg, DB(tmp_path / "e.db"), ScriptLLM(script), Persona(persona), reg, ConsoleChannel(OWNER, out=open("/dev/null", "w")))
    return eng


@pytest.mark.parametrize("pid,name", [("max", "Макс")])
def test_persona_folder_is_valid(pid, name):
    from tools.builder.check import check
    assert check(str(PERSONAS / pid)) == []
    meta = json.loads((PERSONAS / pid / "persona.json").read_text(encoding="utf-8"))
    assert meta["id"] == pid and meta["name"] == name and "gender" not in meta


@pytest.mark.parametrize("pid", ["max"])
def test_personas_same_file_set(pid):
    root = PERSONAS / pid
    got = {f.relative_to(root).as_posix() for f in root.rglob("*") if f.is_file() and "__pycache__" not in f.parts}
    assert got == FILE_SET


async def test_groggy_from_examples(tmp_path):
    from app.channels.base import Incoming
    from core.core.examples import canned, examples
    eng = make_max(tmp_path, [])
    own = examples(type("C", (), {"persona": eng.persona})(), "сонная")
    assert own                                                          # раздел есть у Макса
    eng.db.set("sleep", {"asleep": True, "since": time.time(), "wakeAt": time.time() + 3600})
    for i in range(3):
        await eng.reply([Incoming(chat_id=OWNER, sender_id=OWNER, text="чё делаешь", msg_id=i + 1)])
    sent = eng.channel.sent
    assert sent and not eng.llm.reqs                                    # одна заготовка («a / b» уходит двумя сообщениями)
    norm = lambda x: re.sub(r"[^\w]+", " ", x.lower()).strip()
    assert norm(" ".join(t for _, t in sent)) in {norm(x) for x in own}
    ctx = type("C", (), {"persona": eng.persona, "cfg": eng.cfg})()
    assert canned(ctx, "поторопить", "behavior.tease", ["x"]) == examples(ctx, "поторопить")
    bare = type("C", (), {"persona": None, "cfg": type("F", (), {"get": staticmethod(lambda k, d=None: ["из конфига"])})()})()
    assert canned(bare, "сонная", "behavior.sleep.groggy", ["нейтр"]) == ["из конфига"]
    none = type("C", (), {"persona": None, "cfg": type("F", (), {"get": staticmethod(lambda k, d=None: None)})()})()
    assert canned(none, "сонная", "behavior.sleep.groggy", ["нейтр"]) == ["нейтр"]


async def test_max_turn_has_no_other_persona(tmp_path):
    from app.channels.base import Incoming
    eng = make_max(tmp_path, [ChatResult("о, живой", [], "x:y")])
    sent = await eng.reply([Incoming(chat_id=OWNER, sender_id=OWNER, text="привет, как там велик после зимы?", msg_id=1)])
    assert sent and "живой" in sent[0]                                  # фильтры стиля могли убрать запятую
    req = eng.llm.reqs[0]
    turn = req.messages[-1]["content"]
    turn = turn if isinstance(turn, str) else " ".join(p.get("text", "") for p in turn)
    assert "Макс" in req.system and "Спица" in turn                     # характер в системе, факты про велик — по теме
    assert not FOREIGN.search(req.system) and not FOREIGN.search(turn)
    assert not ANYA_RX.search(req.system) and not ANYA_RX.search(turn)  # чужая персона не протекает
    assert "yandere_set" not in [t["name"] for t in req.tools]
    busy = next(t for t in req.tools if t["name"] == "busy_set")
    assert "занят" not in busy["description"]                          # описания без рода: движок их не переписывает


def test_example_settings_load(tmp_path, monkeypatch):
    """settings.example.json + personas/mai (по умолчанию) и personas/max (PERSONA) — рабочие пары из коробки."""
    root = MAX.parents[1]
    monkeypatch.chdir(root)
    monkeypatch.delenv("PERSONA", raising=False)
    monkeypatch.setenv("YPEG_ENV", str(tmp_path / "none.env"))
    cfg = Config.load(str(root / "settings.example.json"))
    assert cfg.get("persona.id") == "mai" and cfg.get("persona.language") == "en"
    assert cfg.get("plugins.enabled") == ["eggs"]
    assert cfg.get("paths.db") == str(Path("/data") / "mai" / "ypeg.db")            # пример — под контейнер (paths.data = /data)
    monkeypatch.setenv("PERSONA", "max")
    cfg = Config.load(str(root / "settings.example.json"))
    assert cfg.get("persona.id") == "max" and cfg.get("persona.name") == "Макс"
    assert cfg.get("persona.plugins.recommended") == []


def test_check_required_and_warnings(tmp_path):
    from tools.builder.check import check
    out = check(str(tmp_path))
    assert {x for x in out if x.startswith("❌")} == {f"❌ No {f} — required" for f in ("persona.json", "SOUL.md", "STYLE.md")}
    shutil.copy(MAX / "persona.json", tmp_path)
    shutil.copy(MAX / "SOUL.md", tmp_path)
    shutil.copy(MAX / "STYLE.md", tmp_path)
    out = check(str(tmp_path))
    assert out and not any(x.startswith("❌") for x in out)             # только предупреждения
    for f in ("IDENTITY.md", "USER.md", "примеры.md", "правила/", "факты/"):
        assert any(f in x and x.startswith("⚠️") for x in out), f


NEUTRAL = ["привет как дела", "какой смысл", "что за мысли", "насчёт завтра", "это намного лучше", "давай другой вариант",
           "каждый день одно и то же", "у меня урок", "постараюсь успеть", "скинь программу",
           "смена настроения", "окно возможностей", "руки не доходят", "я был в магазине"]


@pytest.mark.parametrize("pid", ["max"])
@pytest.mark.parametrize("text", NEUTRAL)
def test_neutral_messages_pull_no_facts(pid, text):
    assert Persona(PERSONAS / pid).lore(text) == ""


def test_check_warns_short_keys(tmp_path):
    from tools.builder.check import check
    for f in ("persona.json", "SOUL.md", "STYLE.md", "IDENTITY.md", "USER.md", "примеры.md"):
        shutil.copy(MAX / f, tmp_path)
    (tmp_path / "факты").mkdir()
    (tmp_path / "правила").mkdir()
    (tmp_path / "факты" / "еда.md").write_text("---\nkeys: [ел, голодн]\n---\n- ест\n", encoding="utf-8")
    (tmp_path / "правила" / "дело.md").write_text("---\nwhen: keys\nkeys: [рам, напомни]\n---\n## x\n", encoding="utf-8")
    out = check(str(tmp_path))
    assert any("еда.md" in x and "«ел»" in x and x.startswith("⚠️") for x in out)
    assert any("дело.md" in x and "«рам»" in x for x in out)
    assert not any("голодн" in x or "напомни" in x for x in out)


def test_check_rule_without_when_one_line(tmp_path):
    from tools.builder.check import check
    for f in ("persona.json", "SOUL.md", "STYLE.md", "IDENTITY.md", "USER.md", "примеры.md"):
        shutil.copy(MAX / f, tmp_path)
    (tmp_path / "факты").mkdir()
    (tmp_path / "правила").mkdir()
    (tmp_path / "правила" / "z.md").write_text("## без when\n- что-то\n", encoding="utf-8")
    assert [x for x in check(str(tmp_path)) if "z.md" in x] == ["⚠️ правила/z.md: no when — will never be used"]


# --- mAI (id mai): англоязычная демо-персона ---------------------------------------------------------------
MIA = PERSONAS / "mai"
NEUTRAL_EN = ["hey how are you", "what's the point", "about tomorrow", "that's way better", "let's try another option",
              "same thing every day", "i'll try to make it", "send me the program", "change of plans", "i was at the store"]


def test_mia_folder_is_valid_and_english():
    from tools.builder.check import check
    assert check(str(MIA)) == []
    meta = json.loads((MIA / "persona.json").read_text(encoding="utf-8"))
    assert meta["id"] == "mai" and meta["language"] == "en"
    # Аня — теперь подруга персоны в фактах mAI, не след копии персоны anya


@pytest.mark.parametrize("text", NEUTRAL_EN)
def test_mia_neutral_messages_pull_no_facts(text):
    assert Persona(MIA).lore(text) == ""


def test_mia_facts_by_english_topic():
    assert "ginger" in Persona(MIA).lore("how's your cat doing")
    assert "practice pad" in Persona(MIA).lore("how was your drum lesson")
    assert "Kyiv" in Persona(MIA).lore("how's your design class")


async def test_mia_answers_in_english(tmp_path):
    from app.channels.base import Incoming
    persona = tmp_path / "personas" / "mai"
    shutil.copytree(MIA, persona)
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"persona": "mai", "owner": {"id": OWNER, "name": "Friend", "tz": "Europe/Berlin"},
                                    "personas": {"paths": [str(tmp_path / "personas")]},
                                    "paths": {"data": str(tmp_path / "data")}, "plugins": {"enabled": []},
                                    "chat": {"debounceSec": 0, "humanDelay": False}}), encoding="utf-8")
    cfg = Config.load(str(settings), persona="mai")
    assert cfg.get("persona.language") == "en"
    reg = discover("core", [])
    install(cfg, reg)
    eng = Engine(cfg, DB(tmp_path / "e.db"), ScriptLLM([ChatResult("heyy", [], "x:y")]), Persona(persona), reg,
                 ConsoleChannel(OWNER, out=open("/dev/null", "w")))
    await eng.reply([Incoming(chat_id=OWNER, sender_id=OWNER, text="yo", msg_id=1)])
    req = eng.llm.reqs[0]
    turn = req.messages[-1]["content"]
    turn = turn if isinstance(turn, str) else " ".join(p.get("text", "") for p in turn)
    assert "mAI" in req.system and "Reply ONLY in English" in turn


def test_keys_match_from_word_start_with_prefixes():
    from app.persona import key_in
    assert not key_in("обед", "я победил") and not key_in("семь", "в восемь") and not key_in("hair", "the chair")
    assert key_in("обед", "что на обед") and key_in("фотк", "дай сфоткаться") and key_in("нравится", "тебе понравится")
    assert not key_in("мы", "в чём смысл")                 # короткий ключ — без приставок
    assert key_in("расскажи историю", "ну расскажи историю")
