"""Запуск:  python -m app.main [--console] [--config settings.json] [--persona <id>]"""
from __future__ import annotations

import argparse
import asyncio
import logging
import signal
from pathlib import Path

from .config import Config
from .db import DB
from .engine import Engine
from .llm.router import LLM
from .persona import DEFAULT_FILES, Persona
from .scheduler import Scheduler
from .skills import discover


def open_db(path) -> DB:
    """База персоны. Нет прав на папку данных — понятная остановка вместо трейсбека."""
    try:
        return DB(path)
    except PermissionError as e:
        raise SystemExit(f"нет прав на запись в {e.filename}: папку данных создал кто-то другой (обычно Docker от root). "
                         "Создай ./data до запуска (mkdir data) или верни её себе: sudo chown -R $(id -u):$(id -g) data; "
                         "если твой id -u не 1000 — впиши UID и GID в .env")


def check_keys(cfg: Config, llm: LLM) -> None:
    """Ключи моделей для разговора: нет ни у одной — стоп с подсказкой; нет у запасной — предупреждение."""
    log = logging.getLogger("main")
    chain = llm.refs("chat")
    missing = {ref: llm.missing_key(ref) for ref in chain}
    if chain and all(missing.values()):
        raise SystemExit(f"нет ключа модели: положи {missing[chain[0]]}=<ключ> в .env (models.chat = {chain[0]})")
    for ref, env in missing.items():
        if env:
            log.warning("у модели %s нет ключа (%s в .env) — она будет пропускаться", ref, env)


def check_state(cfg: Config) -> None:
    """Warn when paths.state is the persona folder itself: everything the bot writes (memory, media, backups) lands among
    the persona's own files, and that folder stops being read-only (docs/architecture.md §14). A warning, not a stop:
    a live persona set up this way must still start until it is moved."""
    state, root = cfg.get("paths.state"), cfg.get("persona.dir")
    if state and root and Path(state).resolve() == Path(root).resolve():
        logging.getLogger("main").warning(
            "paths.state = папка персоны (%s): запись бота идёт в её файлы. Задай paths.state отдельной папкой", root)


def build(cfg: Config, channel=None, registry=None) -> Engine:
    db = open_db(cfg.get("paths.db"))
    llm = LLM(cfg.get("providers"), cfg.get("models"))
    llm.on_event = db.event
    persona = Persona(Path(cfg.get("persona.dir")), state=Path(cfg.get("paths.state")) if cfg.get("paths.state") else None,
                      files=cfg.get("persona.files") or list(DEFAULT_FILES),
                      lore_budget=int(cfg.get("persona.loreBudget", 1800)))
    reg = registry
    if reg is None:
        from .plugins import install
        reg = discover("core", disabled=cfg.get("core.disabled", []))
        install(cfg, reg)
    from .plugins import persona_dirs
    persona.extra = lambda: persona_dirs(cfg, reg)
    if channel is None:
        if cfg.get("telegram.mode") == "userbot":
            from .channels.telegram import TelethonChannel
            channel = TelethonChannel(cfg, state=db)
        elif cfg.get("telegram.mode") == "bot":
            from .channels.bot import BotChannel
            channel = BotChannel(cfg, state=db)
        else:
            raise SystemExit(f"неизвестный telegram.mode: {cfg.get('telegram.mode')}")
    return Engine(cfg, db, llm, persona, reg, channel)


async def run(cfg: Config, console: bool) -> None:
    channel = None
    if console:
        from .channels.console import ConsoleChannel
        channel = ConsoleChannel(cfg.owner_id)
    log = logging.getLogger("main")
    check_keys(cfg, LLM(cfg.get("providers"), cfg.get("models")))
    check_state(cfg)
    if not console and not cfg.owner_id:
        log.warning("owner.id не задан (settings.json → owner.id): персона никому не ответит и меню не будет. "
                    "Напиши ей — в логе появится твой id")
    engine = build(cfg, channel)
    log.info("инструменты: %s", ", ".join(sorted(engine.reg.tools)) or "—")
    log.info("модели: chat=%s", engine.llm.refs("chat"))
    await engine.channel.start(engine.on_message)
    try:
        if not console:
            engine.recover_unanswered()
    except Exception:
        log.exception("recover_unanswered")
    sched = Scheduler(engine, engine.reg.jobs, set(cfg.get("core.disabledJobs", [])))
    if not console or cfg.get("debug.jobsInConsole"):
        sched.start()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass
    await stop.wait()
    await sched.stop()
    await engine.channel.stop()
    engine.db.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--console", action="store_true", help="chat in the terminal instead of Telegram")
    ap.add_argument("--config", default=None, help="settings.json (default: YPEG_SETTINGS or ./settings.json)")
    ap.add_argument("--persona", default=None, help="persona id (overrides PERSONA and settings.persona)")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname).1s %(name)s: %(message)s")
    for noisy in ("httpx", "telethon", "openai", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    cfg = Config.load(a.config, persona=a.persona)
    try:
        asyncio.run(run(cfg, a.console))
    except RuntimeError as e:   # консоль: /quit останавливает цикл
        if "Event loop stopped" not in str(e):
            raise
    from . import lifecycle
    if lifecycle.restart_requested():   # из меню: сменить персону и т.п.
        lifecycle.exec_restart()


if __name__ == "__main__":
    main()
