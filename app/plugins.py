"""Плагины: фичи персонажей отдельными папками — подключить, выключить на ходу, поделиться с комьюнити.

Плагин — папка с plugin.json и обычными модулями навыков (те же @tool / @hook / @every / @daily, что в core/):

    plugins/яндере-и-не-только/        ← имя папки любое
      plugin.json
      main.py

plugin.json:
    {
      "name": "yandere",                       — латиница, цифры, _ (по нему включают/выключают)
      "title": "Яндере-режим",                 — как показать в меню
      "description": "Режим по паролю: …",
      "version": "1.0.0",
      "engine": ">=0.3",                       — с какой версии движка работает
      "defaults": {"behavior": {"mode": {…}}}, — настройки по умолчанию (settings.json их перекрывает)
      "requires": [],                          — другие плагины, без которых не работает
      "flags": ["yandere"],                    — флаги для правил персонажа (правила/*.md  when: yandere)
      "core": ["life.sleep", "life.busy"],     — НАБОР: модули ядра (core/<…>), которыми плагин владеет —
                                                 выключил плагин → их хуки, инструменты и задачи молчат
      "defaultOn": true                        — включён, пока его явно не выключили (plugins.disabled)
    }

Где ищутся: plugins.paths в settings.json (по умолчанию ./plugins и <paths.data>/plugins — туда ставить чужие).
Включены те, что в белом списке plugins.enabled (нет ключа — persona.plugins.recommended); меняется на ходу, без
перезапуска (меню → 🧩 Плагины). Настройки плагина — plugin_cfg(ctx, name). Файлы персоны плагина — папка persona/ внутри него.
Базовые навыки движка (core/) — есть всегда, кроме тех, что отданы наборам («core» в plugin.json): Жизнь, Галерея,
Стикеры, Мемы, Пишет первой… — их можно выключить так же, на ходу. Зависимость (requires) выключена — плагин тоже молчит.
Пресеты (PRESETS) — готовые наборы: ассистент, подруга, персонаж целиком.
"""
from __future__ import annotations

import importlib
import json
import logging
import re
import sys
import types
from dataclasses import dataclass, field
from pathlib import Path

from . import VERSION
from .skills import Registry, collect

log = logging.getLogger("plugins")
PKG = "ypeg_plugins"


@dataclass
class Plugin:
    name: str
    path: Path
    title: str = ""
    description: str = ""
    version: str = "0.0.0"
    engine: str = ""
    defaults: dict = field(default_factory=dict)
    requires: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    core: list[str] = field(default_factory=list)          # модули ядра набора: «life.sleep» → core.life.sleep
    default_on: bool = False
    modules: list[str] = field(default_factory=list)
    error: str = ""

    @property
    def persona_dir(self) -> Path | None:
        d = self.path / "persona"
        return d if d.is_dir() else None

    @property
    def module_prefix(self) -> str:
        return f"{PKG}.{self.name}"


def _ver(s: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", s)[:3]) or (0,)


def compatible(spec: str, version: str = VERSION) -> bool:
    """«>=0.2», «<1», «>=0.2,<1», «0.2» (= та же минорная). Пусто — подходит любой."""
    for part in [p.strip() for p in (spec or "").split(",") if p.strip()]:
        m = re.match(r"^(>=|<=|>|<|==)?\s*([\d.]+)$", part)
        if not m:
            return False
        op, want = m.group(1) or "~", _ver(m.group(2))
        have = _ver(version)[:len(want)] if op == "~" else _ver(version)
        ok = {">=": have >= want, "<=": have <= want, ">": have > want, "<": have < want,
              "==": have == want, "~": have == want}[op]
        if not ok:
            return False
    return True


def scan(dirs) -> list[Plugin]:
    out: dict[str, Plugin] = {}
    for d in dirs:
        root = Path(d)
        if not root.is_dir():
            continue
        for mf in sorted(root.glob("*/plugin.json")):
            try:
                raw = json.loads(mf.read_text(encoding="utf-8"))
            except ValueError as e:
                log.warning("плагин %s: битый plugin.json (%s)", mf.parent.name, e)
                continue
            name = str(raw.get("name") or "")
            if not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", name):
                log.warning("плагин %s: name должен быть латиницей (a-z, 0-9, _)", mf.parent)
                continue
            if name in out:
                log.warning("плагин %s есть дважды (%s и %s) — беру первый", name, out[name].path, mf.parent)
                continue
            out[name] = Plugin(name=name, path=mf.parent, title=raw.get("title") or name,
                               description=raw.get("description", ""), version=str(raw.get("version", "0.0.0")),
                               engine=raw.get("engine", ""), defaults=raw.get("defaults") or {},
                               requires=list(raw.get("requires") or []), flags=list(raw.get("flags") or []),
                               core=[str(x) for x in raw.get("core") or []], default_on=bool(raw.get("defaultOn")))
    return list(out.values())


def _package(p: Plugin) -> None:
    """Папка плагина → пакет ypeg_plugins.<name> (модули внутри могут импортировать друг друга)."""
    if PKG not in sys.modules:
        root = types.ModuleType(PKG)
        root.__path__ = []
        sys.modules[PKG] = root
    mod = types.ModuleType(p.module_prefix)
    mod.__path__ = [str(p.path)]
    mod.__file__ = str(p.path / "__init__.py")
    sys.modules[p.module_prefix] = mod


def load(reg: Registry, plugins: list[Plugin]) -> None:
    """Импортировать модули плагинов и сложить их инструменты/хуки/задачи в реестр (выключенные тоже —
    включение и выключение работает на ходу через Registry.is_on)."""
    names = {p.name for p in plugins}
    for p in plugins:
        if not compatible(p.engine):
            p.error = f"needs engine {p.engine}, this one is {VERSION}"
        elif missing := [r for r in p.requires if r not in names]:
            p.error = "missing plugins: " + ", ".join(missing)
        if p.error:
            log.warning("плагин %s не загружен: %s", p.name, p.error)
            reg.plugins[p.name] = p
            continue
        _package(p)
        for f in sorted(p.path.glob("*.py")):
            if f.name.startswith("_"):
                continue
            mname = f"{p.module_prefix}.{f.stem}"
            try:
                mod = importlib.import_module(mname)
                collect(mod, reg)
                p.modules.append(mname)
            except Exception as e:
                log.exception("плагин %s: модуль %s не загрузился", p.name, f.name)
                p.error = f"{f.name}: {e}"
        reg.plugins[p.name] = p
        log.info("плагин %s %s%s", p.name, p.version, f" — ошибка: {p.error}" if p.error else "")


def apply_defaults(cfg, plugins: list[Plugin]) -> None:
    """Порядок: DEFAULTS движка < defaults плагинов < persona.json < settings.json (и что поменяли на ходу).
    Явно заданное (cfg.given) и всё, что отличается от DEFAULTS, остаётся главнее defaults плагина."""
    from .config import DEFAULTS, _merge, overrides
    defs = [p.defaults for p in plugins if p.defaults and not p.error]
    if not defs:
        return
    base = DEFAULTS
    for d in defs:
        base = _merge(base, d)
    top = _merge(getattr(cfg, "given", {}) or {}, overrides(cfg.data, DEFAULTS))
    cfg.data = _merge(base, top)


def dirs(cfg) -> list[str]:
    return cfg.get("plugins.paths") or ["plugins", str(Path(cfg.get("paths.data") or "./data") / "plugins")]


def install(cfg, reg: Registry) -> None:
    """Найти, загрузить, подмешать настройки и включить проверку «включён ли» на ходу."""
    found = scan(dirs(cfg))
    load(reg, found)
    apply_defaults(cfg, found)
    reg.is_on = lambda module: enabled(cfg, reg, module)
    reg.core_owner = {f"core.{m}": p.name for p in found for m in p.core}


def plugin_of(module: str, reg: Registry | None = None) -> str | None:
    """Чей модуль: плагина (ypeg_plugins.<name>.…) или набора, которому отдан модуль ядра; иначе None (ядро)."""
    if module.startswith(PKG + "."):
        return module.split(".")[1]
    return (getattr(reg, "core_owner", None) or {}).get(module) if reg is not None else None


def enabled_names(cfg, reg: Registry | None = None) -> set[str]:
    """Включённые: plugins.enabled (нет ключа — persona.plugins.recommended) + наборы defaultOn, кроме plugins.disabled."""
    lst = cfg.get("plugins.enabled")
    if lst is None:
        lst = cfg.get("persona.plugins.recommended")
    off = {str(x) for x in (cfg.get("plugins.disabled") or [])}
    on = {str(x) for x in (lst or [])}
    if reg is not None:
        on |= {p.name for p in reg.plugins.values() if p.default_on}
    return on - off


def enabled(cfg, reg: Registry, module_or_name: str, _seen: frozenset = frozenset()) -> bool:
    """Модуль навыка (или имя плагина) сейчас работает? Ядро — всегда да; плагин — если включён и включены его requires."""
    name = plugin_of(module_or_name, reg) if "." in module_or_name else module_or_name
    if name is None:
        return True
    p = reg.plugins.get(name)
    if not p or p.error or name not in enabled_names(cfg, reg) or name in _seen:
        return False
    return all(enabled(cfg, reg, r, _seen | {name}) for r in p.requires)


def persona_dirs(cfg, reg: Registry) -> list[Path]:
    """Папки persona/ включённых плагинов — нижний слой персоны."""
    return [p.persona_dir for p in reg.plugins.values() if p.persona_dir and enabled(cfg, reg, p.name)]


def plugin_cfg(ctx, name: str) -> dict:
    """Настройки плагина: умолчания плагина ← persona.plugins.<name> ← plugins.<name> (позднее главнее)."""
    from .config import _merge
    p = ctx.engine.reg.plugins.get(name)
    out = dict(((p.defaults if p else {}).get("plugins") or {}).get(name) or {})
    for key in (f"persona.plugins.{name}", f"plugins.{name}"):
        v = ctx.cfg.get(key)
        if isinstance(v, dict):
            out = _merge(out, v)
    return out


def active(ctx, name: str) -> bool:
    """Для навыков: «плагин name сейчас включён?» (например ночная память — вести ли журнал отношений)."""
    return enabled(ctx.cfg, ctx.engine.reg, name)


def toggle(cfg, name: str, reg: Registry | None = None) -> bool:
    """Вкл/выкл плагин (сохраняется в settings.json). Вернёт новое состояние."""
    on = name not in enabled_names(cfg, reg)
    set_enabled(cfg, {name} if on else set(), {name} if not on else set())
    return on


def set_enabled(cfg, turn_on: set[str], turn_off: set[str]) -> None:
    cur = cfg.get("plugins.enabled")
    lst = {str(x) for x in (cur if cur is not None else cfg.get("persona.plugins.recommended")) or []}
    off = {str(x) for x in (cfg.get("plugins.disabled") or [])}
    cfg.set("plugins.enabled", sorted((lst | turn_on) - turn_off))
    cfg.set("plugins.disabled", sorted((off | turn_off) - turn_on))


# пресеты: что включено; остальное — выключить. "*" — всё.
PRESETS = {
    "assistant": ("🧰 Assistant", ["work", "stickers"]),
    "friend": ("🙂 Friend", ["life", "free", "stickers", "memes", "gallery", "proactive", "learning", "work", "attitude",
                            "promises"]),
    "full": ("🎭 Whole persona", ["*"]),
}


def apply_preset(cfg, reg: Registry, key: str) -> list[str]:
    """Включить плагины пресета, выключить остальные. Вернёт, что включено."""
    want = PRESETS[key][1]
    names = {p.name for p in reg.plugins.values() if not p.error}
    keep = {"persona_switch", "learning"} & names                 # служебные — пресет не трогает
    on = names if "*" in want else ({n for n in want if n in names} | (keep & enabled_names(cfg, reg)))
    set_enabled(cfg, on, names - on - keep)
    return sorted(on)
