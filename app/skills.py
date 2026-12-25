"""Навыки: инструменты для модели и фоновые задачи — обычные Python-файлы в папке core/.

    from app.skills import tool, every, daily

    @tool(access="owner")
    async def note_append(ctx, path: Annotated[str, "путь от корня хранилища"], text: str) -> str:
        \"\"\"Дописать текст в заметку Obsidian.\"\"\"

    @every("15m")
    async def proactive(ctx): ...

    @daily("04:30")
    async def nightly(ctx): ...

Описание функции = описание инструмента; типы и Annotated = JSON Schema для модели.
Доступ проверяется в коде: owner > trusted > guest > group.
"""
from __future__ import annotations

import importlib
import inspect
import logging
import pkgutil
import re
import types
import typing
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Iterable, Literal, get_args, get_origin

log = logging.getLogger("skills")

LEVELS = {"group": 0, "guest": 1, "trusted": 2, "owner": 3}


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    func: Callable[..., Awaitable[Any]]
    access: str = "owner"
    module: str = ""
    wants_ctx: bool = True

    def spec(self) -> dict:
        return {"name": self.name, "description": self.description, "parameters": self.parameters}

    def allowed(self, tier: str | None) -> bool:
        return tier is not None and LEVELS.get(tier, -1) >= LEVELS[self.access]


@dataclass
class Job:
    name: str
    func: Callable[..., Awaitable[Any]]
    every: float | None = None       # секунды
    at: str | None = None            # "HH:MM" раз в день
    tz: str | None = None            # для at; по умолчанию — часовой пояс владельца
    module: str = ""


# точки встраивания поведения (вызываются движком по порядку order):
#   incoming(ctx, msg)          — каждое входящее (счётчики, автодобавление паков…); вернуть "drop" — забыть сообщение
#   gate(ctx, batch)            — перед ответом: вернуть Gate, чтобы промолчать/ответить заготовкой
#   flags(ctx)                  — множество флагов ситуации для правил персоны (night_or_asleep, yandere…)
#   notes(ctx, topic)           — скрытые пометки к ходу (строка или None) — ход v1
#   signals(ctx)                — факты к ходу v2 для шага «подумать»: строка, список строк или None. Только «что
#                                 случилось / что выпало», без «ты должна» — как реагировать, решает реакции.md персоны
#   system(ctx)                 — добавка к стабильной части промпта (кешируется; меняться должна редко)
#   outgoing(ctx, text)         — фильтр текста ответа перед разбиением на пузыри
#   turn_done(ctx, report)      — после хода (лог мыслей, статистика)
#   joined(ctx, info)           — персону добавили в чат / зашла по ссылке
#   control(ctx, update)        — служебное от канала (кнопки меню, команды и файлы владельца): вернуть True — забрано
#   menu(ctx)                   — кнопки плагина в главном меню пульта: [{"text", "callback_data"}, …] (одна строка)
#   menu_persona(ctx)           — то же, но на экране «Персонаж» (сборка, проверка, смена персоны)
#   status(ctx)                 — строка в блоке «как персона сейчас» главного экрана: ("что", "значение") или None
#   panel(ctx, data)            — нажатие в пульте, которое не узнало ядро: вернуть ((текст, кнопки), всплывашка) или None
HOOK_POINTS = {"status", "menu_persona", "incoming", "gate", "flags", "notes", "signals", "system", "outgoing", "turn_done", "joined", "control",
               "menu", "panel", "reach_weight", "initiate_block"}


@dataclass
class Hook:
    point: str
    func: Callable[..., Any]
    order: int = 100
    module: str = ""
    safety: bool = False       # хук безопасности (только gate/outgoing): при ошибке ход / ответ останавливается
    guest: bool = False        # notes/signals/system: may speak in a chat that is not the owner's private one

    @property
    def name(self) -> str:
        """«module:function» — two hooks of different modules may share a function name."""
        return f"{self.module}:{self.func.__name__}"


GUEST_POINTS = ("notes", "signals", "system")   # they put text into the prompt: closed to foreign chats unless guest=True


@dataclass
class Registry:
    tools: dict[str, Tool] = field(default_factory=dict)
    jobs: dict[str, Job] = field(default_factory=dict)
    hooks: dict[str, list[Hook]] = field(default_factory=dict)
    core_owner: dict[str, str] = field(default_factory=dict)       # модуль ядра → набор-плагин, которому он отдан
    plugins: dict[str, Any] = field(default_factory=dict)          # имя → app.plugins.Plugin
    is_on: Callable[[str], bool] = lambda module: True              # включён ли модуль сейчас (плагины — на ходу)

    def hooks_for(self, point: str, foreign: bool = False) -> list[Hook]:
        """foreign — the turn is in a chat that is not the owner's private one (Ctx.is_foreign_chat)."""
        closed = foreign and point in GUEST_POINTS
        return [h for h in self.hooks.get(point, []) if self.is_on(h.module) and (h.guest or not closed)]

    def specs(self, tier: str | None, only: set[str] | None = None) -> list[dict]:
        return [t.spec() for t in self.tools.values()
                if t.allowed(tier) and (only is None or t.name in only) and self.is_on(t.module)]


# декораторы складывают метаданные на функцию, а discover() собирает их из модулей
def tool(_f=None, *, access: str = "owner", name: str | None = None, description: str | None = None):
    if access not in LEVELS:
        raise ValueError(f"access должен быть одним из {list(LEVELS)}")

    def deco(f):
        f.__skill_tool__ = {"access": access, "name": name or f.__name__, "description": description}
        return f
    return deco(_f) if _f else deco


def hook(point: str, order: int = 100, safety: bool = False, guest: bool = False):
    if point not in HOOK_POINTS:
        raise ValueError(f"нет такой точки {point!r}; есть {sorted(HOOK_POINTS)}")
    if safety and point not in ("gate", "outgoing"):
        raise ValueError("safety=True имеет смысл только у gate и outgoing")
    if guest and point not in GUEST_POINTS:
        raise ValueError(f"guest=True means something only at {GUEST_POINTS}")

    def deco(f):
        f.__skill_hook__ = ({"point": point, "order": order} | ({"safety": True} if safety else {})
                            | ({"guest": True} if guest else {}))
        return f
    return deco


_INTERVAL = re.compile(r"^(\d+(?:\.\d+)?)\s*(s|m|h|d)$")


def parse_interval(s: str | float | int) -> float:
    if isinstance(s, (int, float)):
        return float(s)
    m = _INTERVAL.match(s.strip())
    if not m:
        raise ValueError(f"интервал вида 30s / 15m / 1h, а не {s!r}")
    return float(m.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]


def every(interval: str | float, name: str | None = None):
    def deco(f):
        f.__skill_job__ = {"every": parse_interval(interval), "name": name or f.__name__}
        return f
    return deco


def daily(at: str, tz: str | None = None, name: str | None = None):
    if not re.match(r"^\d{1,2}:\d{2}$", at):
        raise ValueError("время вида HH:MM")

    def deco(f):
        f.__skill_job__ = {"at": at, "tz": tz, "name": name or f.__name__}
        return f
    return deco


# --- схема из сигнатуры ---------------------------------------------------------
def _schema(tp: Any) -> dict:
    origin = get_origin(tp)
    if origin is typing.Annotated:
        base, *meta = get_args(tp)
        s = _schema(base)
        desc = next((m for m in meta if isinstance(m, str)), None)
        if desc:
            s["description"] = desc
        return s
    if origin in (typing.Union, types.UnionType):
        args = [a for a in get_args(tp) if a is not type(None)]
        return _schema(args[0]) if len(args) == 1 else {"anyOf": [_schema(a) for a in args]}
    if origin is Literal:
        vals = list(get_args(tp))
        return {"type": "string" if all(isinstance(v, str) for v in vals) else "number", "enum": vals}
    if origin in (list, tuple, set):
        args = get_args(tp)
        return {"type": "array", "items": _schema(args[0]) if args else {}}
    if origin is dict or tp is dict:
        return {"type": "object"}
    return {str: {"type": "string"}, int: {"type": "integer"}, float: {"type": "number"},
            bool: {"type": "boolean"}}.get(tp, {"type": "string"})


def build_tool(f: Callable, meta: dict, module: str = "") -> Tool:
    sig = inspect.signature(f)
    hints = typing.get_type_hints(f, include_extras=True)
    props, required = {}, []
    wants_ctx = False
    for pname, p in sig.parameters.items():
        if pname == "ctx":
            wants_ctx = True
            continue
        props[pname] = _schema(hints.get(pname, str))
        if p.default is inspect.Parameter.empty:
            required.append(pname)
    doc = meta.get("description") or inspect.getdoc(f) or meta["name"]
    params = {"type": "object", "properties": props, "required": required, "additionalProperties": False}
    return Tool(name=meta["name"], description=doc.strip(), parameters=params, func=f,
                access=meta["access"], module=module, wants_ctx=wants_ctx)


def collect(module: types.ModuleType, reg: Registry) -> None:
    for _, obj in inspect.getmembers(module, inspect.isfunction):
        if getattr(obj, "__module__", None) != module.__name__:
            continue
        if hasattr(obj, "__skill_hook__"):
            h = obj.__skill_hook__
            reg.hooks.setdefault(h["point"], []).append(Hook(h["point"], obj, h["order"], module.__name__, safety=h.get("safety", False),
                                                        guest=h.get("guest", False)))
            reg.hooks[h["point"]].sort(key=lambda x: x.order)
        if not inspect.iscoroutinefunction(obj):
            continue
        if hasattr(obj, "__skill_tool__"):
            t = build_tool(obj, obj.__skill_tool__, module.__name__)
            if t.name in reg.tools:
                raise ValueError(f"инструмент {t.name} объявлен дважды ({reg.tools[t.name].module}, {t.module})")
            reg.tools[t.name] = t
        if hasattr(obj, "__skill_job__"):
            m = obj.__skill_job__
            jname = f"{module.__name__.removeprefix('core.')}.{m['name']}"
            reg.jobs[jname] = Job(name=jname, func=obj, every=m.get("every"), at=m.get("at"),
                                  tz=m.get("tz"), module=module.__name__)


def discover(package: str = "core", disabled: Iterable[str] = ()) -> Registry:
    """Импортировать все модули пакета core (рекурсивно) и собрать инструменты/задачи.
    disabled — имена модулей без префикса, например "work.obsidian" или целый "work"."""
    reg = Registry()
    disabled = set(disabled)
    pkg = importlib.import_module(package)
    for info in pkgutil.walk_packages(pkg.__path__, prefix=package + "."):
        short = info.name.removeprefix(package + ".")
        if any(short == d or short.startswith(d + ".") for d in disabled):
            log.info("навык %s выключен в конфиге", short)
            continue
        try:
            mod = importlib.import_module(info.name)
        except Exception:
            log.exception("навык %s не загрузился — пропускаю", short)
            continue
        collect(mod, reg)
    return reg

