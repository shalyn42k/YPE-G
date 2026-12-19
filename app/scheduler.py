"""Фоновые задачи навыков: @every("1m") и @daily("04:30")."""
from __future__ import annotations

import asyncio
import logging
import random
import time

from .skills import Job
from .timeutil import next_at

log = logging.getLogger("scheduler")


class Scheduler:
    def __init__(self, engine, jobs: dict[str, Job], disabled: set[str] | None = None):
        self.engine = engine
        self.jobs = jobs
        self.disabled = disabled or set()
        self.tasks: list[asyncio.Task] = []

    def start(self) -> None:
        for job in self.jobs.values():
            if job.name in self.disabled:
                log.info("задача %s выключена", job.name)
                continue
            self.tasks.append(asyncio.create_task(self._run(job), name=job.name))
        log.info("задач запущено: %d", len(self.tasks))

    async def stop(self) -> None:
        for t in self.tasks:
            t.cancel()

    async def _run(self, job: Job) -> None:
        from .engine import Ctx
        tz = job.tz or self.engine.cfg.get("owner.tz")
        if job.every:   # небольшой случайный сдвиг, чтобы задачи не стартовали разом
            await asyncio.sleep(random.uniform(0, min(job.every, 30)))
        while True:
            if job.at:
                await asyncio.sleep(max(1.0, next_at(job.at, tz) - time.time()))
            ctx = Ctx(self.engine, self.engine.cfg.owner_id, "owner", self.engine.cfg.owner_id)
            t0 = time.time()
            try:
                if self.engine.reg.is_on(job.module):   # выключенный плагин — задача спит
                    await job.func(ctx)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.exception("задача %s упала", job.name)
                self.engine.db.event("job_error", job=job.name, error=str(e))
            if job.every:
                await asyncio.sleep(max(1.0, job.every - (time.time() - t0)))
