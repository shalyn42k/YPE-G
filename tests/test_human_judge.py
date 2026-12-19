"""Судья «живой ли человек»: читает настоящие чаты персоны, имена прячет, карточку не видит."""
import sqlite3
import time

from app.llm.base import ChatResult
from tools.builder import human


def _db(path, rows):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE messages (chat_id INT, direction TEXT, sender_id INT, text TEXT, ts REAL)")
    con.executemany("INSERT INTO messages VALUES (?,?,?,?,?)", rows)
    con.commit()
    con.close()


def test_chats_anonymized_and_numbered(tmp_path):
    now = time.time()
    rows = [(5, "in", 5, "привет", now - 60)] + [(5, "out", 0, f"ответ {i}", now - 50 + i) for i in range(6)]
    rows += [(-9, "in", 77, "Петя тут", now - 40), (-9, "in", 5, "я тоже", now - 30)] + \
            [(-9, "out", 0, f"гр {i}", now - 20 + i) for i in range(6)]
    rows += [(8, "out", 0, "мало", now - 10), (5, "out", 0, "старое", now - 90000)]
    db = str(tmp_path / "b.db")
    _db(db, rows)
    cs = {c["kind"]: c for c in human.chats(db, owner=5, hours=24)}
    assert set(cs) == {"личка с ним", "группа"}                     # чат с одной репликой персоны — мимо
    dm, gr = cs["личка с ним"], cs["группа"]
    assert dm["lines"][0] == "он: привет" and dm["lines"][1] == "[1] она: ответ 0" and dm["n"] == 6
    assert "старое" not in " ".join(dm["lines"])
    assert gr["lines"][0] == "A: Петя тут" and gr["lines"][1].startswith("он (её парень")


async def test_judge_report(tmp_path):
    class L:
        async def chat(self, req, role=""):
            assert role == "judge" and "карточк" not in req.system.lower().replace("не знаешь её правил", "")
            return ChatResult('{"human":3,"sense":2,"funny":2,"warmth":4,"variety":2,"overall":3,'
                              '"bot":[{"n":1,"why":"отбивает его же словами"}],"patterns":["wow what"],"good":"флирт"}', [], "x:y")
    c = {"chat": 5, "kind": "личка с ним", "lines": ["он: wow", "[1] она: wow what"], "n": 1}
    j = await human.judge(L(), c)
    md = human.report({"name": "она", "hours": 24, "judge_model": "x", "avg": {a: j.get(a) for a in human.AXES},
                       "chats": [{**c, "judge": j}], "cost": 0})
    assert "«wow what» — отбивает его же словами" in md and "шаблоны:** wow what" in md


def test_sim_convo_lines():
    assert human.lines([("он", "прив"), ("она", "о живой"), ("она", "как ты")]) == ["он: прив", "[1] она: о живой", "[2] она: как ты"]
