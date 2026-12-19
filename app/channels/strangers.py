"""Незнакомцы в личке: одна строка в лог на человека, чтобы было видно, кому персона молчит и почему.

Только id — ни текста, ни имени. Доступ не меняет: чужих канал по-прежнему отбрасывает.
Если владелец не задан (owner.id = 0), подсказывает, что это может быть сам владелец — так id узнаётся прямо из лога.
"""
from __future__ import annotations

import logging

log = logging.getLogger("channel")


def note_stranger(cfg, seen: set[int], sender: int) -> None:
    if not sender or sender in seen:
        return
    seen.add(sender)
    if not cfg.owner_id:
        log.warning("молчу: написал %s, а owner.id не задан. Если это ты — впиши %s в settings.json → owner.id",
                    sender, sender)
    else:
        log.info("молчу: написал %s — его нет в people (settings.json → people)", sender)
