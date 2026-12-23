"""Все настройки движка в одном месте.

Источники, позднее главнее:  DEFAULTS движка < defaults плагинов (plugin.json) < persona.json персоны < settings.json инстанса.
  - секреты (ключи API, api_id/hash Telegram) — в `.env` (путь: YPEG_ENV) / переменных окружения;
  - settings.json (путь: YPEG_SETTINGS, по умолчанию ./settings.json) — инстанс: какая персона, владелец, люди,
    Telegram, модели, пути, плагины;
  - <папка персоны>/persona.json — характер: имя, часовой пояс, стиль, поведение, контент для плагинов.
Персона: аргумент Config.load(persona=…) → env PERSONA → settings.persona. Папка ищется по id:
<paths.data>/personas/<id> (приватные) → ./personas/<id> (или personas.paths в settings).
Внутри движка всё — одно дерево с прежними ключами (persona.name, behavior.sleep…).
"""
from __future__ import annotations

import json
import logging
import os
from copy import deepcopy
from pathlib import Path
from typing import Any

log = logging.getLogger("config")

DEFAULTS: dict[str, Any] = {
    "persona": {
        "name": "Persona",
        "tz": "Europe/Moscow",
        "loreBudget": 1800,           # сколько символов фактов по теме подмешивать в ход
    },
    "behavior": {"voice": {"extraMessages": 1}},   # запас реплик сверх «length» мысли, 0…3
    "owner": {"name": "Owner", "id": 0, "tz": "Europe/Berlin"},
    # уровни доступа: owner > trusted > guest; group — отдельные чаты
    "people": {"trusted": {}, "guests": {}, "groups": {}},
    "providers": {
        "openrouter": {"type": "openai", "base_url": "https://openrouter.ai/api/v1",
                       "api_key_env": "OPENROUTER_API_KEY"},
    },
    "models": {
        "chat": "openrouter:deepseek/deepseek-v4.1-flash",
        "service": None,     # фоновые задачи (дневник, решения в группах, заметки, ночная память) — по умолчанию = chat
        "vision": None,      # описание картинок/стикеров — по умолчанию = chat
        "media": None,       # только чистые задачи без чужой переписки: описать фото персоны, стикеры, гифки, мемы из
                             # мем-чатов — по умолчанию = vision. Сюда можно дешёвый/бесплатный провайдер.
        "fallback": [],      # список запасных моделей, если основная упала
    },
    "chat": {"timeline": {"gapMin": 30}},   # пауза в переписке, минут: с неё ставится метка паузы и считается «кто начал»
    "llm": {"maxTokens": 1500, "temperature": None, "maxToolRounds": 8, "timeoutSec": 90},
    "telegram": {"mode": "userbot"},
    # как о персоне говорят в третьем лице (crosschat, attitude) — целые слова; только без рода: местоимения
    # зависят от персоны и её языка, их персона добавляет в свой persona.json
    "account": {"thirdPerson": ["бот", "bot", "нейронка", "нейронку", "нейронке", "нейронкой", "ии", "ai"]},
    "paths": {"data": "./data"},      # state/db/gallery и telegram.session выводятся из persona.id при загрузке
    "debug": {"thoughtsChat": None, "thinkInputDb": True, "thinkInputDays": 7},   # thinkInput*: the input of a thought (event think_input) — kept N days
}


def _merge(base: dict, over: dict) -> dict:
    out = deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def overrides(data: dict, base: dict) -> dict:
    """То, чем data отличается от base (листья, которых нет в base или они другие)."""
    out: dict = {}
    for k, v in (data or {}).items():
        b = (base or {}).get(k, _MISSING) if isinstance(base, dict) else _MISSING
        if isinstance(v, dict) and isinstance(b, dict):
            if sub := overrides(v, b):
                out[k] = sub
        elif b is _MISSING or b != v:
            out[k] = deepcopy(v)
    return out


_MISSING = object()


def load_env(path: str | Path = ".env") -> None:
    """Простой .env: KEY=VALUE, # комментарии. Не перезаписывает уже заданные переменные."""
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


# persona.json: какие ключи верхнего уровня ложатся в persona.* (остальные — как есть: style, behavior, voice)
PERSONA_KEYS = ("id", "name", "age", "tz", "city", "vibe", "language", "files", "loreBudget")
PERSONA_META = ("title", "description", "engine", "version")


# persona.json is character data, possibly written by someone else (a downloaded persona): it may not open the bot to
# people, move files, raise limits or send data to an address of its choosing. Allowed top level and keys dropped
# at any depth; what it drops is logged. Instance settings belong in settings.json.
PERSONA_SECTIONS = ("style", "behavior", "voice", "memory", "account")
PERSONA_DENY = {"privatePaths", "limits", "join", "flirtPhotosAnytime", "maxUnanswered", "ttsUrl", "url", "backends",
                "who", "base_url", "api_key_env", "open", "paths", "formerNames"}


def _strip_denied(v: Any, path: str, dropped: list[str]) -> Any:
    if not isinstance(v, dict):
        return v
    out = {}
    for k, x in v.items():
        if k in PERSONA_DENY:
            dropped.append(f"{path}.{k}")
        else:
            out[k] = _strip_denied(x, f"{path}.{k}", dropped)
    return out


def persona_layer(pj: dict) -> dict:
    """persona.json → кусок общего дерева конфига (только ключи персоны, без настроек доступа и адресов)."""
    out: dict[str, Any] = {}
    persona: dict[str, Any] = {}
    dropped: list[str] = []
    for k, v in (pj or {}).items():
        if k in PERSONA_KEYS:
            persona[k] = v
        elif k in PERSONA_META:
            persona.setdefault("meta", {})[k] = v
        elif k == "plugins":
            v = _strip_denied(v, "plugins", dropped)
            if isinstance(v, dict) and "enabled" in v:     # the allow-list of plugins is the instance's choice
                v = {x: y for x, y in v.items() if x != "enabled"}
                dropped.append("plugins.enabled")
            persona["plugins"] = v
        elif k in PERSONA_SECTIONS:
            out[k] = _strip_denied(v, k, dropped)
        elif k != "gender":                 # old key, ignored without a warning
            dropped.append(k)
    xm = (out.get("behavior") or {}).get("voice") if isinstance(out.get("behavior"), dict) else None
    xm = xm if isinstance(xm, dict) else {}
    if "extraMessages" in xm and (type(xm["extraMessages"]) is not int or not 0 <= xm["extraMessages"] <= 3):
        log.warning("persona.json: behavior.voice.extraMessages должен быть целым 0…3, получено %r — действует 1",
                    xm.pop("extraMessages"))
    for k in ("lengthAfterHooks", "actionsInLength"):         # срез длины последним шагом (core/chat/length.py): нужен bool
        if k in xm and type(xm[k]) is not bool:
            log.warning("persona.json: behavior.voice.%s должен быть true или false, получено %r — как без ключа", k, xm.pop(k))
    if "actionsMax" in xm and (type(xm["actionsMax"]) is not int or not 0 <= xm["actionsMax"] <= 3):
        log.warning("persona.json: behavior.voice.actionsMax должен быть целым 0…3, получено %r — как без ключа",
                    xm.pop("actionsMax"))
    if dropped:
        log.warning("persona.json: игнорирую ключи, которые задаёт только settings.json: %s", ", ".join(dropped))
    if persona:
        out["persona"] = persona
    return out


def persona_roots(cfg) -> list[Path]:
    """Где искать папки персон: personas.paths или [<paths.data>/personas, ./personas] (приватные первыми)."""
    paths = cfg.get("personas.paths")
    if paths:
        return [Path(p) for p in paths]
    return [Path(cfg.get("paths.data") or "./data") / "personas", Path("personas")]


def available_personas(roots: list[Path]) -> list[str]:
    return sorted({d.name for r in roots if Path(r).is_dir() for d in Path(r).iterdir()
                   if d.is_dir() and not d.name.startswith(".")})


def find_persona(pid: str, roots: list[Path]) -> Path:
    """Первая существующая <root>/<pid>; иначе выход со списком доступных id."""
    for r in roots:
        d = Path(r) / pid
        if d.is_dir():
            log.info("персона %s: %s", pid, d)
            return d
    have = available_personas(roots)
    raise SystemExit(f"персона «{pid}» не найдена в {', '.join(map(str, roots))}; "
                     f"есть: {', '.join(have) or '—'}")


class Config:
    def __init__(self, data: dict[str, Any]):
        self.given = deepcopy(data or {})     # что задано явно (persona.json + settings.json) — главнее defaults плагинов
        self.data = _merge(DEFAULTS, data)
        self.names: dict[str, str] = {}   # выученные имена из Telegram (id → имя), движок держит в базе

    @classmethod
    def load(cls, path: str | None = None, persona: str | None = None, need_persona: bool = True) -> "Config":
        """settings.json + persona.json выбранной персоны (см. docstring модуля).
        need_persona=False — для инструментов, которым нужны только модели/ключи: без персоны — один settings."""
        load_env(os.environ.get("YPEG_ENV", ".env"))
        p = Path(path or os.environ.get("YPEG_SETTINGS") or "settings.json")
        if p.is_dir():          # docker на месте несуществующего файла создаёт пустую папку
            raise SystemExit(f"settings.json не найден: {p} — папка, а не файл; удали её и скопируй "
                             f"settings.example.json в {p.name}")
        settings = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        sel = settings.pop("persona", None)
        if isinstance(sel, dict):
            raise SystemExit(f"{p}: «persona» — объект, это старый формат (tuning.json). Сейчас там id персоны строкой, "
                             f"например \"persona\": \"mai\"")
        pid = persona or os.environ.get("PERSONA") or (sel if isinstance(sel, str) else None)
        base = cls(settings)                    # только чтобы знать paths.data / personas.paths
        roots = persona_roots(base)
        if not pid and not need_persona:
            base.path = p
            return base
        if not pid:
            raise SystemExit(f"не выбрана персона: settings.json → \"persona\" или PERSONA=<id>; "
                             f"есть: {', '.join(available_personas(roots)) or '—'}")
        pdir = find_persona(str(pid), roots)
        pf = pdir / "persona.json"
        pj = json.loads(pf.read_text(encoding="utf-8")) if pf.exists() else {}
        data = _merge(persona_layer(pj), settings)
        data = _merge(data, {"persona": {"id": str(pid)}})
        c = cls(data)
        c._derive(pdir)
        c.path = p
        return c

    def _derive(self, pdir: Path) -> None:
        """Пути по умолчанию из id персоны — только те, что не заданы в settings."""
        d = self.data
        pid = self.get("persona.id")
        d["persona"].setdefault("dir", str(pdir))
        paths = d.setdefault("paths", {})
        paths.setdefault("state", str(Path(paths.get("data") or "./data") / pid))
        st = Path(paths["state"])
        paths.setdefault("db", str(st / "ypeg.db"))
        paths.setdefault("gallery", str(st / "gallery"))
        d.setdefault("telegram", {}).setdefault("session", str(st / "telegram.session"))

    def set(self, dotted: str, value: Any, save: bool = True) -> None:
        """Поменять настройку (из меню) — в памяти и в settings.json, без перезапуска. persona.json не трогает."""
        def put(d: dict, parts: list[str]) -> None:
            for k in parts[:-1]:
                if not isinstance(d.get(k), dict):
                    d[k] = {}
                d = d[k]
            d[parts[-1]] = value
        put(self.data, dotted.split("."))
        p = getattr(self, "path", None)
        if save and p and p.exists():
            if dotted.split(".")[0] == "persona":       # в settings.json "persona" — это id; характер правят в persona.json
                log.info("%s поменян только в памяти (persona.json не пишем)", dotted)
                return
            raw = json.loads(p.read_text(encoding="utf-8"))
            put(raw, dotted.split("."))
            p.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")   # на месте: файл примонтирован

    def get(self, dotted: str, default: Any = None) -> Any:
        cur: Any = self.data
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    # --- люди и доступ -------------------------------------------------
    @property
    def owner_id(self) -> int:
        return int(self.get("owner.id") or 0)

    def tier(self, user_id: int, chat_id: int | None = None) -> str | None:
        """owner / trusted / guest / group / None (игнорируем).

        people.open = false (по умолчанию): вайтлист — отвечает только тем, кто в конфиге.
        people.open = true: пишут все; незнакомые и любые группы — уровень guest (разговорные инструменты,
        без файлов и данных владельца). Конфиг тогда — только имена/пометки и доверенные."""
        open_ = bool(self.get("people.open", False))
        if chat_id is not None and chat_id < 0:
            g = self.get("people.groups", {}).get(str(chat_id))
            if g is None:
                return "guest" if open_ else None
            # доверенная группа: инструменты как у доверенного, но всё равно групповой чат
            if isinstance(g, dict) and g.get("trusted"):
                return "trusted"
            return "guest" if open_ else "group"
        if user_id == self.owner_id:
            return "owner"
        if str(user_id) in self.get("people.trusted", {}):
            return "trusted"
        if str(user_id) in self.get("people.guests", {}) or open_:
            return "guest"
        return None

    def learn_name(self, user_id: int, name: str) -> bool:
        """Запомнить имя из Telegram (True — новое или изменилось)."""
        name = (name or "").strip()
        if not name or self.names.get(str(user_id)) == name:
            return False
        self.names[str(user_id)] = name
        return True

    def person(self, user_id: int) -> dict:
        """Запись о человеке из конфига: name, who (кто этот человек для персоны), note."""
        if user_id == self.owner_id:
            return {"name": self.get("owner.name"), **(self.get("owner") or {})}
        for group in ("trusted", "guests", "groups"):
            info = self.get(f"people.{group}", {}).get(str(user_id))
            if info is not None:
                return info if isinstance(info, dict) else {"name": str(info)}
        return {"name": self.names[str(user_id)]} if str(user_id) in self.names else {}

    def who(self, user_id: int) -> str:
        """Как персонаж называет человека (из конфига)."""
        if user_id == self.owner_id:
            return self.get("owner.name")
        for group in ("trusted", "guests", "groups"):
            info = self.get(f"people.{group}", {}).get(str(user_id))
            if info:
                return info.get("name", str(user_id)) if isinstance(info, dict) else str(info)
        return self.names.get(str(user_id), str(user_id))
