import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import asyncio  # noqa: E402

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def instant_status(monkeypatch):
    """Статус «печатает…» / «отправляет фото…» в тестах показывается мгновенно: Engine.act честно спит, пока статус
    висит (до 18 с на тест) — без этого 552 теста шли 5 минут вместо минуты. Событие status в журнал пишется как было."""
    from app import engine as E
    real = asyncio.sleep

    async def sleep(d, *a, **k):
        f = sys._getframe(1)
        if f.f_code is E.Engine.act.__code__:
            d = 0
        return await real(d, *a, **k)
    monkeypatch.setattr(E.asyncio, "sleep", sleep)


@pytest.fixture(autouse=True)
def day_time(monkeypatch):
    """Quiet hours do not depend on the clock the tests run at (the persona's tz can be at 5 a.m. right now): a test that
    needs them sets core.life.state.quiet_now itself."""
    from core.life import state as S
    monkeypatch.setattr(S, "quiet_now", lambda ctx: False)
