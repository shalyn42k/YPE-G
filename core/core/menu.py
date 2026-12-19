"""/new в чате персоны (только от владельца): начать сессию заново. Персона этого не видит — команда перехватывается
до записи в базу. Короткая история разговора сбрасывается; долгая память, дневник и заметки остаются.
/restart — «проснулась с чистой головой»: как /new, но во всех чатах, и обнуляет память персоны — файлы из memory/
уезжают в backups/restart-<время>/ (не удаляются), сбрасываются сводки, дневник дня, план, занятость, настроение.
Остаются: MEMORY.md (что персона знает о владельце), факты, стадия отношений, юмор и мнение о себе (memory/relationship.md, юмор.md, о себе.md), переписка в базе.
Меню с кнопками — в боте «мозг» (core/debug/panel.py), а у персоны-чат-бота — прямо в чате с ней.
"""
from __future__ import annotations

from app.skills import hook


def new_session(ctx, chat_id: int) -> None:
    ctx.db.new_session(chat_id)
    ctx.db.event("session_reset", chat=chat_id, by="/new")


@hook("incoming", order=0)
async def new_cmd(ctx, msg):
    bot = getattr(ctx.channel, "name", "") == "bot"   # у чат-бота /new может любой собеседник — для себя
    if not (ctx.is_owner or bot) or msg.is_group or not (msg.text or "").strip().lower().startswith("/new"):
        return None
    new_session(ctx, ctx.chat_id)
    await ctx.engine.channel.send_text(ctx.chat_id, "🔄 New session: the short conversation history was reset.\n"
                                                    "Long-term memory, the day journal and the notebook are kept.")
    return "drop"


KEEP = {"relationship.md", "юмор.md", "о себе.md"}   # стадия отношений, юмор, мнение персоны о себе — характер, а не воспоминания
STATE_KEYS = ("journal", "dayplan", "dayplan:tried", "busy", "busy:inbound", "busy:lastUrgent",
              "proactive", "mood:checked")


def restart_memory(ctx) -> str:
    """Обнулить память: memory/*.md → backups/restart-<ts>/, сессии всех чатов, сводки и дневник в базе. Вернуть путь копии."""
    import shutil
    import time
    from app.persona import runtime_dir, state_dir
    mem = state_dir(ctx.cfg) / "memory"
    dst = runtime_dir(ctx.cfg) / "backups" / f"restart-{time.strftime('%Y%m%d-%H%M%S')}"
    if mem.is_dir():
        for f in sorted(mem.glob("*.md")):
            if f.name in KEEP:
                continue
            dst.mkdir(parents=True, exist_ok=True)
            shutil.move(str(f), dst / f.name)
    db = ctx.db
    chats = [r[0] for r in db.conn.execute("SELECT chat_id FROM sessions")]
    db.conn.execute("DELETE FROM history")
    db.conn.execute("DELETE FROM summaries")
    for chat in chats:
        db.new_session(chat)
    db.conn.execute(f"DELETE FROM state WHERE key IN ({','.join('?' * len(STATE_KEYS))}) OR key LIKE 'unsaid:%'", STATE_KEYS)
    now = time.time()                                # дневник — с этого момента, а не пересказ уже стёртого дня
    db.set("journal:cursor", {str(r[0]): now for r in db.conn.execute("SELECT DISTINCT chat_id FROM messages")})
    db.conn.commit()
    db.event("memory_reset", by="/restart", backup=str(dst))
    return str(dst)


@hook("incoming", order=0)
async def restart_cmd(ctx, msg):
    if not ctx.is_owner or msg.is_group or not (msg.text or "").strip().lower().startswith("/restart"):
        return None
    where = restart_memory(ctx)
    await ctx.engine.channel.send_text(ctx.chat_id, "🌅 Restart: memory cleared — journal, notes about people and groups, "
                                                    "history of all chats. Kept: MEMORY.md, facts, humour and relationship stage.\n"
                                                    f"Old memory is in {where}")
    return "drop"


FIRST_HELLO = ("[A person opened a chat with you in Telegram for the first time (pressed Start) — you have not talked "
               "yet. Write first: briefly, your own way, as you would answer a stranger who wrote to you. No \"how can I help\".]")


@hook("incoming", order=0)
async def bot_start(ctx, msg):
    """Чат-бот: /start от не-владельца — не показывать персоне команду, а дать ей поздороваться самой.
    Владельцу /start открывает меню (это забирает пульт раньше, сюда не доходит)."""
    if getattr(ctx.channel, "name", "") != "bot" or msg.is_group or not (msg.text or "").strip().lower().startswith("/start"):
        return None
    if not ctx.db.recent_messages(ctx.chat_id, 1):
        import asyncio
        asyncio.get_running_loop().create_task(ctx.say(FIRST_HELLO, chat_id=ctx.chat_id, role="chat", label="первое сообщение"))
    return "drop"
