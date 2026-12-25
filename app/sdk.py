"""SDK для плагинов: единственный модуль движка, который плагинам разрешено импортировать.

    from app.sdk import state as S, hook, tool, every, daily, Gate, active, plugin_cfg, thoughts, examples, quoted, persona_file
    from app.sdk import button, personas, home_persona, peek_config, request_restart     # пульт и смена персоны
    from app.sdk import pause_chat, ask                                                   # пауза чата, вызов модели
    from app.sdk import signal, module_on, facts                                          # ход v2: сигналы, наборы, факты хода
    from app.sdk import people_note                                                       # записная книжка персоны о людях
    from app.sdk import gallery_dir, gallery_photo, gallery_add, gallery_send             # фото персоны: найти, добавить, отправить
    from app.sdk import stay_online                                                       # «в сети», пока идёт долгая работа

Файлы персоны: читать — ctx.persona.doc(rel) / ctx.persona.text(rel) (слоями), писать — только persona_file(ctx, rel).

Плагины не лезут в core.* напрямую — только сюда; так внутренности движка можно менять, не ломая плагины.
"""
from core.chat import facts  # noqa: F401 — для плагинов: что персона отправила, обещания, повторы
from core.core.examples import examples, quoted
from core.debug import thoughts
from core.life import state

from .engine import Gate
from .lifecycle import request_restart
from .persona import persona_file
from .plugins import active, plugin_cfg
from .skills import daily, every, hook, tool


def stay_online(ctx):
    """async with stay_online(ctx): … — пока идёт долгая работа (генерация фото…), персона «в сети», как человек с
    телефоном в руках; после — как обычно гаснет сама. Канал без статуса «в сети» — ничего не делает."""
    import asyncio
    import contextlib

    @contextlib.asynccontextmanager
    async def cm():
        async def loop():
            while hasattr(ctx.channel, "online"):
                try:
                    await ctx.channel.online()
                except Exception:
                    pass
                await asyncio.sleep(30)
        t = asyncio.create_task(loop())
        try:
            yield
        finally:
            t.cancel()
    return cm()


def gallery_dir(ctx):
    """Папка галереи персоны (подпапки «всем», «только мне», «флирт») — читать её фото, например как образцы."""
    from core.chat.gallery_inbox import ensure
    return ensure(ctx)


def gallery_photo(ctx, id: str) -> tuple[str, str] | None:
    """Собственное фото персоны из папок галереи по id → (путь, описание); фото владельца, мемы, присланное людьми — None."""
    from pathlib import Path
    from core.chat.gallery import gal
    from core.chat.gallery_inbox import FOLDERS, ensure
    r = ensure(ctx).resolve()
    for i in gal(ctx)["items"]:
        p = Path(i.get("file", "")).resolve()
        if i.get("id") == id and i.get("kind") == "me" and p.parent.parent == r and p.parent.name in FOLDERS and p.is_file():
            return str(p), i.get("description", "")
    return None


def gallery_add(ctx, data: bytes, folder: str, name: str, description: str) -> str:
    """Новое фото персоны в галерею сразу (не ждать минутной сверки): folder — «всем» / «только мне» / «флирт» (кому
    можно), name — имя файла без расширения, description — что на фото (как в заметках галереи). Возвращает id."""
    from core.chat.gallery_inbox import add_now
    return add_now(ctx, data, folder, name, description)


def flirt_open(ctx) -> bool:
    """Можно ли сейчас отправить фото из «флирт»: во флирте, или в личке владельца всегда, если включено
    behavior.flirtPhotosAnytime. Чужим и в группах — никогда."""
    from core.chat.gallery import flirt_open as f
    return f(ctx)


async def gallery_send(ctx, id: str, caption: str = "") -> str:
    """Отправить СВОЙ ТОЛЬКО ЧТО СНЯТЫЙ кадр по id (так зовёт photogen) тем же путём, что media_send: доступ тот же
    (чужим и в группе — только «всем»), но в личке владельца «флирт» заново не проверяется (кадр снят по этому
    разговору минуту назад) и уходит сразу, не в очередь хода. Старые фото из галереи — media_send / gallery_send_like.
    Возвращает итог для модели."""
    from core.chat.gallery import send_media
    return await send_media(ctx, kind="me", id=id, caption=caption, fresh=True)


async def gallery_send_like(ctx, query: str, caption: str = "") -> str:
    """Отправить из галереи фото персоны, больше всего похожее на query (описание кадра), тем же путём и с теми же
    проверками, что media_send. Нечего — ничего не уйдёт (ответ начнётся не с «Sent»)."""
    from core.chat.gallery import media_send
    return await media_send(ctx, kind="me", query=query, caption=caption)


def people_note(ctx, about: int, text: str, name: str = "", chat: int | None = None) -> str:
    """Дописать в записную книжку персоны про человека/группу (memory/друзья.md, memory/группы.md), с датой.
    chat — из какого чата это узнано (по умолчанию чат хода): в чужом чате видны только строки, записанные из него."""
    from core.people.notes import append_note
    return append_note(ctx, about, text, name, chat=chat)


def button(text: str, data: str, style: str | None = None) -> dict:
    """Кнопка пульта (для хуков menu / panel). style — цвет кнопки в Telegram: primary (синяя), success (зелёная),
    danger (красная); старые клиенты покажут обычную."""
    return {"text": text, "callback_data": data, **({"style": style} if style else {})}


def personas(ctx) -> list[str]:
    """id всех найденных персон (data/personas/ и personas/)."""
    from .config import available_personas, persona_roots
    return available_personas(persona_roots(ctx.cfg))


def home_persona(ctx) -> str | None:
    """Персона, с которой процесс стартует без --persona: env PERSONA, иначе settings.json → persona."""
    import json
    import os
    if os.environ.get("PERSONA"):
        return os.environ["PERSONA"]
    p = getattr(ctx.cfg, "path", None)
    try:
        sel = json.loads(p.read_text(encoding="utf-8")).get("persona") if p and p.exists() else None
    except (OSError, ValueError):
        sel = None
    return sel if isinstance(sel, str) and sel else None


def peek_config(ctx, persona: str):
    """Конфиг, с которым запустилась бы персона (только чтение, ничего не создаёт). Нет такой — ValueError."""
    from .config import Config
    try:
        return Config.load(str(ctx.cfg.path) if getattr(ctx.cfg, "path", None) else None, persona=persona)
    except SystemExit as e:
        raise ValueError(str(e)) from None


__all__ = ["stay_online", "gallery_dir", "gallery_photo", "gallery_add", "gallery_send", "people_note", "state", "thoughts", "examples", "quoted", "tool", "hook", "every", "daily", "Gate", "active", "plugin_cfg", "persona_file",
           "button", "personas", "home_persona", "peek_config", "request_restart"]


def pause_chat(ctx, chat_id: int, on: bool) -> None:
    """Поставить чат на паузу: персона в нём не пишет первой и фоновые задачи не встревают (ctx.engine.busy → True).
    Входящие при этом идут как обычно — забрать их можно хуком incoming (вернуть "drop")."""
    if on:
        ctx.db.set(f"pause:{chat_id}", True)
    else:
        ctx.db.delete(f"pause:{chat_id}")


async def look(ctx, images: list[bytes], question: str, max_tokens: int = 1500, role: str = "vision") -> str:
    """Спросить модель-зрение (models.vision) про картинки (jpeg/png байты): например, проверить готовый кадр.
    role — своя модель под задачу, если в настройках есть models.<role> (иначе models.vision): проверке кадров нужна
    модель зорче, чем для описания присланных фото. Ошибка или отказ — пустая строка (решай сам, что это значит)."""
    import base64
    from .llm.base import ChatRequest, LLMError
    content = [{"type": "text", "text": question}]
    for b in images:
        mime = "image/png" if b[:4] == b"\x89PNG" else "image/jpeg"
        content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(b).decode()}"}})
    try:
        r = await ctx.engine.llm.chat(ChatRequest(system="", messages=[{"role": "user", "content": content}],
                                                  max_tokens=max_tokens),
                                      role=role if role != "vision" and ctx.cfg.get(f"models.{role}") else "vision")
        return r.text or ""
    except LLMError:
        return ""


async def ask(ctx, system: str, user: str, max_tokens: int = 600, role: str = "service",
              history: list[dict] | None = None) -> str:
    """Один вызов модели без инструментов и без рассуждения (для плагинов: тренажёр, сводки…). Ошибка — пустая строка.
    history — переписка до user по ролям ({"role": "user"|"assistant", "content": …}); user пустой — не добавляется.
    role без своей модели в models.<role> берёт модель chat. Тексты плагина пишутся без рода персоны и владельца:
    движок их не переписывает."""
    from .llm.base import ChatRequest, LLMError
    msgs = list(history or []) + ([{"role": "user", "content": user}] if user else [])
    try:
        r = await ctx.engine.llm.chat(ChatRequest(system=system, messages=msgs,
                                                  max_tokens=max_tokens, reasoning="none"), role=role)
        return r.text or ""
    except LLMError:
        return ""


def module_on(ctx, module: str) -> bool:
    """Модуль ядра работает (его набор-плагин не выключен)? module — «life.sleep», «chat.gallery»…"""
    return ctx.engine.reg.is_on(module if module.startswith("core.") else f"core.{module}")


def signal(_f=None, *, order: int = 100, guest: bool = False):
    """Сигнал к ходу v2 (то же, что @hook("signals")): вернуть строку-факт, список строк или None. Только «что
    случилось», без «ты должна» — как реагировать, решает реакции.md персоны."""
    def wrap(f):
        return hook("signals", order=order, guest=guest)(f)
    return wrap(_f) if _f else wrap
