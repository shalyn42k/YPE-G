"""Перезапуск процесса из меню (например, сменить персону): request_restart() → мягкая остановка → main делает exec.

Персона после перезапуска — временная: передаётся аргументом --persona (главнее PERSONA и settings.json), в файлы
ничего не пишется. Перезапуск контейнера/процесса снаружи вернёт «домашнюю» персону.
"""
from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys

log = logging.getLogger("lifecycle")

_UNSET = object()
pending: object = _UNSET          # None — перезапуск без --persona (домашняя персона), str — с этой персоной


def request_restart(persona: str | None = None, delay: float = 1.5) -> None:
    """Попросить перезапуск: через delay секунд процесс мягко останавливается (как по SIGTERM) и запускается заново."""
    global pending
    pending = persona
    log.info("перезапуск через %.1f с, персона: %s", delay, persona or "домашняя")
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    loop.call_later(delay, os.kill, os.getpid(), signal.SIGTERM)


def restart_requested() -> bool:
    return pending is not _UNSET


def argv_for(argv: list[str], persona: str | None) -> list[str]:
    """Аргументы нового запуска: прежние без --persona, плюс --persona <id>, если задана."""
    out, skip = [], False
    for a in argv:
        if skip:
            skip = False
            continue
        if a == "--persona":
            skip = True
            continue
        if a.startswith("--persona="):
            continue
        out.append(a)
    return out + (["--persona", persona] if persona else [])


def exec_restart() -> None:
    """Заменить процесс новым запуском (тот же PID — для docker это тот же контейнер)."""
    args = [sys.executable, "-m", "app.main", *argv_for(sys.argv[1:], pending if isinstance(pending, str) else None)]
    log.info("exec: %s", " ".join(args))
    logging.shutdown()
    os.execv(sys.executable, args)
