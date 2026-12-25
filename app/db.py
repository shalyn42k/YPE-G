"""SQLite: вся память и состояние в одном файле (WAL). Бэкап — копия файла.

messages   — переписка, как её видят люди (для «а помнишь…», сводок, статистики)
messages_fts — полнотекстовый поиск по ней (FTS5)
history    — стенограмма для модели (включая вызовы инструментов), по сессиям
sessions   — текущая сессия каждого чата (сброс раз в день / после сжатия)
summaries  — резюме дня и сжатые куски разговора
state      — состояние персонажа: сон, занятость, режим, настроение, отношения… (ключ → JSON)
events     — журнал решений и кубиков (для лога мыслей и отладки)
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Iterable

MIGRATIONS: list[str] = [
    # 1 — начальная схема
    """
    CREATE TABLE messages (
        id INTEGER PRIMARY KEY,
        chat_id INTEGER NOT NULL,
        tg_id INTEGER,
        direction TEXT NOT NULL CHECK (direction IN ('in','out')),
        sender_id INTEGER,
        text TEXT NOT NULL DEFAULT '',
        media TEXT,
        reply_to INTEGER,
        ts REAL NOT NULL
    );
    CREATE INDEX messages_chat_ts ON messages(chat_id, ts);
    CREATE INDEX messages_tg ON messages(chat_id, tg_id);
    CREATE VIRTUAL TABLE messages_fts USING fts5(text, content='messages', content_rowid='id',
                                                 tokenize='unicode61 remove_diacritics 2');
    CREATE TRIGGER messages_ai AFTER INSERT ON messages BEGIN
        INSERT INTO messages_fts(rowid, text) VALUES (new.id, new.text);
    END;
    CREATE TRIGGER messages_ad AFTER DELETE ON messages BEGIN
        INSERT INTO messages_fts(messages_fts, rowid, text) VALUES ('delete', old.id, old.text);
    END;
    CREATE TRIGGER messages_au AFTER UPDATE OF text ON messages BEGIN
        INSERT INTO messages_fts(messages_fts, rowid, text) VALUES ('delete', old.id, old.text);
        INSERT INTO messages_fts(rowid, text) VALUES (new.id, new.text);
    END;

    CREATE TABLE sessions (chat_id INTEGER PRIMARY KEY, session TEXT NOT NULL, started REAL NOT NULL);
    CREATE TABLE history (
        id INTEGER PRIMARY KEY,
        chat_id INTEGER NOT NULL,
        session TEXT NOT NULL,
        msg TEXT NOT NULL,
        ts REAL NOT NULL
    );
    CREATE INDEX history_session ON history(chat_id, session, id);

    CREATE TABLE summaries (
        id INTEGER PRIMARY KEY,
        chat_id INTEGER,
        kind TEXT NOT NULL,        -- day | compaction | note
        period TEXT,               -- например 2026-12-02
        text TEXT NOT NULL,
        ts REAL NOT NULL
    );
    CREATE INDEX summaries_kind ON summaries(kind, period);

    CREATE TABLE state (key TEXT PRIMARY KEY, value TEXT NOT NULL, ts REAL NOT NULL);

    CREATE TABLE events (id INTEGER PRIMARY KEY, ts REAL NOT NULL, kind TEXT NOT NULL, data TEXT);
    CREATE INDEX events_kind_ts ON events(kind, ts);
    """,
    # 2 — коллекция картинок и мемов (собирает сама, описывает vision-модель)
    """
    CREATE TABLE pics (
        id INTEGER PRIMARY KEY,
        file TEXT NOT NULL,
        ext TEXT NOT NULL,
        size INTEGER NOT NULL,
        kind TEXT NOT NULL,                 -- photo | video | animation
        thumb TEXT,                         -- кадр для описания (у видео)
        status TEXT NOT NULL DEFAULT 'new', -- new | ok | failed
        is_meme INTEGER,
        nsfw INTEGER DEFAULT 0,
        description TEXT DEFAULT '',
        text TEXT DEFAULT '',               -- надпись на картинке
        joke TEXT DEFAULT '',               -- в чём шутка
        tags TEXT DEFAULT '',
        caption TEXT DEFAULT '',            -- подпись в чате, откуда взяли
        source_chat INTEGER,
        source_msg INTEGER,
        added REAL NOT NULL
    );
    CREATE UNIQUE INDEX pics_size_ext ON pics(size, ext);
    CREATE TABLE pic_sent (pic_id INTEGER NOT NULL, chat_id INTEGER NOT NULL, ts REAL NOT NULL);
    CREATE INDEX pic_sent_chat ON pic_sent(chat_id, pic_id);
    """,
    # 3 — её исходящее, которым она пересказывает чужое (в ядре — только вход в чат; сводка не помечается): в «кто начал» и «сколько прошло» не считается.
    # Только добавление колонки: прежняя сборка на такой базе открывается и пишет (её INSERT называет колонки поимённо)
    "ALTER TABLE messages ADD COLUMN relay INTEGER NOT NULL DEFAULT 0;",
    # 4 — a meme that may go to anyone (vision marks it, core/chat/memes.py). NULL — not marked yet: closed for foreign chats.
    # The «;» is required: _exec_script runs only complete statements
    "ALTER TABLE pics ADD COLUMN foreign_ok INTEGER;",
]


class DB:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.migrate()

    def migrate(self) -> None:
        ver = self.conn.execute("PRAGMA user_version").fetchone()[0]
        for i, sql in enumerate(MIGRATIONS[ver:], start=ver + 1):
            with self.tx():
                self._exec_script(sql)
                self.conn.execute(f"PRAGMA user_version={i}")

    def _exec_script(self, sql: str) -> None:
        # executescript сам делает COMMIT — выполняем по одному оператору внутри транзакции
        buf = ""
        for line in sql.splitlines(keepends=True):
            buf += line
            if sqlite3.complete_statement(buf):
                self.conn.execute(buf)
                buf = ""

    def tx(self):
        conn = self.conn

        class _Tx:
            def __enter__(self_):
                conn.execute("BEGIN")

            def __exit__(self_, exc_type, *_):
                conn.execute("ROLLBACK" if exc_type else "COMMIT")
        return _Tx()

    def close(self) -> None:
        self.conn.close()

    # --- переписка ------------------------------------------------------
    def add_message(self, chat_id: int, direction: str, text: str, *, tg_id: int | None = None,
                    sender_id: int | None = None, media: Any = None, reply_to: int | None = None,
                    ts: float | None = None, relay: bool = False) -> int:
        """relay — её исходящее, пересказ чужого (ctx.relay); для входящего всегда 0."""
        cur = self.conn.execute(
            "INSERT INTO messages(chat_id, tg_id, direction, sender_id, text, media, reply_to, ts, relay) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (chat_id, tg_id, direction, sender_id, text or "",
             json.dumps(media, ensure_ascii=False) if media is not None else None, reply_to, ts or time.time(),
             1 if relay and direction == "out" else 0))
        return cur.lastrowid

    def recent_messages(self, chat_id: int, limit: int = 20, since: float | None = None) -> list[sqlite3.Row]:
        rows = self.conn.execute(
            "SELECT * FROM messages WHERE chat_id=? AND ts>=? ORDER BY ts DESC, id DESC LIMIT ?",
            (chat_id, since or 0, limit)).fetchall()
        return rows[::-1]

    def search(self, query: str, chat_id: int | None = None, limit: int = 10) -> list[sqlite3.Row]:
        q = fts_query(query)
        if not q:
            return []
        sql = ("SELECT m.*, bm25(messages_fts) AS score FROM messages_fts JOIN messages m ON m.id = messages_fts.rowid "
               "WHERE messages_fts MATCH ?")
        args: list[Any] = [q]
        if chat_id is not None:
            sql += " AND m.chat_id=?"
            args.append(chat_id)
        sql += " ORDER BY score LIMIT ?"
        args.append(limit)
        return self.conn.execute(sql, args).fetchall()

    # --- сессии и история для модели ---------------------------------------
    def session(self, chat_id: int) -> str:
        row = self.conn.execute("SELECT session FROM sessions WHERE chat_id=?", (chat_id,)).fetchone()
        return row["session"] if row else self.new_session(chat_id)

    def session_started(self, chat_id: int) -> float:
        row = self.conn.execute("SELECT started FROM sessions WHERE chat_id=?", (chat_id,)).fetchone()
        return row["started"] if row else 0.0

    def new_session(self, chat_id: int) -> str:
        sid = uuid.uuid4().hex[:12]
        self.conn.execute("INSERT INTO sessions(chat_id, session, started) VALUES (?,?,?) "
                          "ON CONFLICT(chat_id) DO UPDATE SET session=excluded.session, started=excluded.started",
                          (chat_id, sid, time.time()))
        return sid

    def history(self, chat_id: int, session: str | None = None, with_ts: bool = False) -> list[dict]:
        """Сообщения сессии. with_ts — в каждом словаре ещё ключ ts (когда записано); только для ставящих метки пауз
        (v2), до отправки модели ключ убирается. По умолчанию выключено: v1 и старые вызовы не затронуты."""
        session = session or self.session(chat_id)
        rows = self.conn.execute("SELECT msg, ts FROM history WHERE chat_id=? AND session=? ORDER BY id",
                                 (chat_id, session)).fetchall()
        if with_ts:
            return [{**json.loads(r["msg"]), "ts": r["ts"]} for r in rows]
        return [json.loads(r["msg"]) for r in rows]

    def append_history(self, chat_id: int, msgs: Iterable[dict], session: str | None = None) -> None:
        session = session or self.session(chat_id)
        now = time.time()
        with self.tx():
            for m in msgs:
                self.conn.execute("INSERT INTO history(chat_id, session, msg, ts) VALUES (?,?,?,?)",
                                  (chat_id, session, json.dumps(m, ensure_ascii=False), now))

    def history_chars(self, chat_id: int) -> int:
        row = self.conn.execute("SELECT COALESCE(SUM(LENGTH(msg)),0) AS n FROM history WHERE chat_id=? AND session=?",
                                (chat_id, self.session(chat_id))).fetchone()
        return int(row["n"])

    # --- резюме -------------------------------------------------------------
    def add_summary(self, kind: str, text: str, *, chat_id: int | None = None, period: str | None = None) -> int:
        return self.conn.execute("INSERT INTO summaries(chat_id, kind, period, text, ts) VALUES (?,?,?,?,?)",
                                 (chat_id, kind, period, text, time.time())).lastrowid

    def summaries(self, kind: str, *, chat_id: int | None = None, limit: int = 3) -> list[sqlite3.Row]:
        sql, args = "SELECT * FROM summaries WHERE kind=?", [kind]
        if chat_id is not None:
            sql += " AND chat_id=?"
            args.append(chat_id)
        sql += " ORDER BY ts DESC LIMIT ?"
        args.append(limit)
        return self.conn.execute(sql, args).fetchall()[::-1]

    # --- состояние ------------------------------------------------------------
    def get(self, key: str, default: Any = None) -> Any:
        row = self.conn.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def set(self, key: str, value: Any) -> None:
        self.conn.execute("INSERT INTO state(key, value, ts) VALUES (?,?,?) "
                          "ON CONFLICT(key) DO UPDATE SET value=excluded.value, ts=excluded.ts",
                          (key, json.dumps(value, ensure_ascii=False), time.time()))

    def delete(self, key: str) -> None:
        self.conn.execute("DELETE FROM state WHERE key=?", (key,))

    # --- журнал ----------------------------------------------------------------
    def event(self, kind: str, **data: Any) -> None:
        self.conn.execute("INSERT INTO events(ts, kind, data) VALUES (?,?,?)",
                          (time.time(), kind, json.dumps(data, ensure_ascii=False, default=str)))

    def events(self, kind: str | None = None, since: float = 0, limit: int = 100) -> list[sqlite3.Row]:
        if kind:
            return self.conn.execute("SELECT * FROM events WHERE kind=? AND ts>=? ORDER BY ts DESC LIMIT ?",
                                     (kind, since, limit)).fetchall()
        return self.conn.execute("SELECT * FROM events WHERE ts>=? ORDER BY ts DESC LIMIT ?", (since, limit)).fetchall()


_WORD = re.compile(r"\w+", re.UNICODE)


def fts_query(text: str) -> str:
    """Безопасный запрос FTS5: только слова, каждое в кавычках с префиксным поиском,
    через OR («-» и прочие операторы FTS5 из текста пользователя не проходят)."""
    words = [w for w in _WORD.findall(text.lower()) if len(w) >= 3][:12]
    return " OR ".join(f'"{w[:max(4, len(w) - 2)]}"*' for w in words)
