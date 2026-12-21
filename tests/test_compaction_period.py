"""The compaction summary records the days it covers, so /forget with a window inside them erases it."""
import json
import time

from app.engine import Ctx
from app.llm.base import ChatResult
from core.core import forget
from core.life import state as S
from tests.test_skills import OPEN, OWNER, make, octx


async def test_compaction_records_period_and_forget_erases_it(tmp_path):
    eng, _ = make(tmp_path, [ChatResult("сжато: договорились о встрече", [], "x:y")], extra=OPEN)
    base = time.time() - 2 * 86400
    for i in range(6):                                          # the conversation of the day before yesterday
        eng.db.conn.execute("INSERT INTO history(chat_id, session, msg, ts) VALUES (?,?,?,?)",
                            (OWNER, eng.db.session(OWNER), json.dumps({"role": "user" if i % 2 == 0 else "assistant",
                                                                        "content": f"реплика {i} " * 5}), base + i * 60))
    eng.history_limit = 10
    await eng._maybe_compact(Ctx(eng, OWNER, "owner", OWNER, []))
    row = eng.db.conn.execute("SELECT id, period FROM summaries WHERE kind='compaction'").fetchone()
    tz = eng.cfg.get("owner.tz")
    from app.timeutil import day_key
    assert row["period"] and row["period"].startswith(day_key(tz, base))
    rep = forget.forget(octx(eng), base + 60, base + 120)         # a window inside the covered day
    assert rep["summaries"] == 1
    assert eng.db.conn.execute("SELECT COUNT(*) FROM summaries WHERE kind='compaction'").fetchone()[0] == 0
    assert S.day(tz) > row["period"][:10]


async def test_period_follows_the_rows_that_went_into_the_summary(tmp_path):
    eng, _ = make(tmp_path, [ChatResult("сжато", [], "x:y")], extra=OPEN)
    old, new = time.time() - 5 * 86400, time.time() - 86400
    sess = eng.db.session(OWNER)
    for i, ts in enumerate([old, old + 60, old + 120, old + 180, new, new + 60, new + 120, new + 180]):     # an old day first, then yesterday
        eng.db.conn.execute("INSERT INTO history(chat_id, session, msg, ts) VALUES (?,?,?,?)",
                            (OWNER, sess, json.dumps({"role": "user" if i % 2 == 0 else "assistant", "content": f"реплика {i} " * 5}), ts))
    eng.history_limit = 10
    await eng._maybe_compact(Ctx(eng, OWNER, "owner", OWNER, []))
    from app.timeutil import day_key
    tz = eng.cfg.get("owner.tz")
    assert eng.db.conn.execute("SELECT period FROM summaries").fetchone()[0] == day_key(tz, old)      # only the old rows were compressed
