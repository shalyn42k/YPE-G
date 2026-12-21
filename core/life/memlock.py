"""Общий замок «память пишется»: «забыть период», дневник и ночные задачи памяти не пишут в память одновременно.

Правила:
- asyncio.Lock не повторный: под замком не запускать ход, инструменты и вообще то, что само может взять замок —
  deadlock.
- Замок держать только на чтение-изменение-запись файлов и state. Вызов модели — снаружи: он идёт десятки секунд, и всё
  это время стоял бы чужой ход (например, запись мысли о себе в ideas).
- Пока задача ждала модель, могли стереть период: epoch() растёт при каждом завершённом forget. Задача берёт e0 = epoch()
  до чтения и перед записью под замком сверяет: изменилось — результат модели (он про стёртое) выбрасывается.
Замок свой у каждого event loop."""
from __future__ import annotations

import asyncio
import weakref

_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()
_EPOCH = 0


def lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    if loop not in _LOCKS:
        _LOCKS[loop] = asyncio.Lock()
    return _LOCKS[loop]


def epoch() -> int:
    """Сколько раз уже стирали период (forget) в этом процессе."""
    return _EPOCH


def bump() -> None:
    global _EPOCH
    _EPOCH += 1
