"""Голос: голосовые персоны (TTS-сервер, например ypeg-tts на XTTS) и расшифровка голосовых/кружков собеседника
(faster-whisper).

Как персона говорит вслух — её правила с when: voice (например, правила/голос.md): движок подкладывает их,
когда выпало голосовое (кубик хода, «пишет первой»), и по словам темы, если там ещё keys.

Конфиг: "voice": {"ttsUrl": "http://ypeg-tts:8090/tts", "realtime": true (держать «записывает» не меньше длины), "speakerWav": "голос.wav" | "speaker": "имя встроенного",
                 "stt": true, "sttModel": "small", "models": "/data/models"}
speakerWav — образец натренированного голоса в папке voices TTS-сервера (варианты <имя>__<настроение>.wav он подберёт сам).
STT необязателен: без пакета faster-whisper голосовые приходят как «[голосовое]».
"""
from __future__ import annotations

import asyncio
import gc
import logging
import re
import threading
import time
from typing import Annotated, Literal

import aiohttp

from app.skills import every, hook, tool

log = logging.getLogger("voice")
MOODS = Literal["нейтрально", "весело", "возбуждённо", "раздражённо", "устало", "сонно", "грустно", "нежно"]
EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿]")
_stt = {"m": None, "t": 0.0}
_lock = threading.Lock()


@tool(access="guest")
async def voice_send(ctx, text: Annotated[str, "what to say — as spoken aloud, with punctuation"], mood: MOODS = "нейтрально") -> str:
    """Record a voice message in your voice. Sometimes instead of text — when too lazy to type, half-asleep, emotional.
    Not often. Write text as you say it aloud, WITH punctuation: commas and periods (pauses), «…» (drawling/thinking),
    «!», «?»; fillers are fine. Do NOT write laughter (haha) — it sounds bad. No emojis or links, numbers in words, no
    dashes. Tired/sleepy/sad — very short, with «…» pauses. Add nothing after the voice message — NO_REPLY.
    mood values are voice style ids of the TTS server."""
    url = ctx.cfg.get("voice.ttsUrl")
    clean = EMOJI.sub("", text or "").strip()
    if not url:
        return "Voice messages do not work now — answer in text, do not mention it."
    if not clean:
        return "Empty text — answer with a normal message."
    row = ctx.db.conn.execute("SELECT text FROM messages WHERE chat_id=? AND direction='in' ORDER BY ts DESC, id DESC "
                              "LIMIT 1", (ctx.chat_id,)).fetchone()
    if (his := script(row[0] if row else "")) and script(clean) not in (None, his):   # собеседник по-английски — голос по-русски
        return ("Voice message NOT recorded: it is not in the language the other person writes in. Say it in their "
                "language (voice_send again) or answer in text.")
    # «записывает голосовое…» — пока синтез идёт и пока не пройдёт длина самого аудио (человек говорит в реальном времени)
    t0 = time.time()
    rec = asyncio.get_running_loop().create_task(ctx.act("record_voice", 240))
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=240)) as s:
            body = {"text": clean, "mood": mood}
            if ctx.cfg.get("voice.speakerWav"):
                body["speaker_wav"] = ctx.cfg.get("voice.speakerWav")
            elif ctx.cfg.get("voice.speaker"):
                body["speaker"] = ctx.cfg.get("voice.speaker")
            async with s.post(url, json=body) as r:
                if r.status != 200:
                    raise RuntimeError(f"HTTP {r.status}")
                ogg = await r.read()
        rec.cancel()
        dur = ogg_seconds(ogg) or len(clean) / 13       # ~13 симв/с — обычная речь
        if (left := hold_seconds(ctx.cfg, dur, time.time() - t0)) > 0:
            await ctx.act("record_voice", left)
        mid = await ctx.channel.send_voice(ctx.chat_id, ogg)
        ctx.engine.status("sent_voice", ctx.chat_id, sec=round(dur, 1))
    except Exception as e:
        log.warning("голосовое: %s", e)
        return "The voice message failed — just answer in text, do not mention it."
    finally:
        rec.cancel()
    ctx.db.add_message(ctx.chat_id, "out", f"[голосовое] {clean}", tg_id=mid, relay=ctx.relay)
    return "The voice message was sent (this is your answer; then NO_REPLY)."


def script(text: str) -> str | None:
    """Какой азбукой написано: «cyr», «lat» или None (букв почти нет — «ммм», «ахах», смайлы)."""
    cyr, lat = len(re.findall(r"[а-яё]", text or "", re.I)), len(re.findall(r"[a-z]", text or "", re.I))
    if cyr + lat < 6:
        return None
    return "cyr" if cyr > 2 * lat else "lat" if lat > 2 * cyr else None


def hold_seconds(cfg, dur: float, elapsed: float) -> float:
    """Сколько ещё держать «записывает голосовое…» после синтеза: человек говорит в реальном времени — не меньше длины
    самого голосового. voice.realtime: false — отправить сразу, как готово."""
    if not cfg.get("voice.realtime", True):
        return 0.0
    return max(0.0, dur + 0.7 - elapsed)


def manner(ctx) -> str:
    """Манера голосовых персоны из её файлов (правила when: voice); пусто, если не описана."""
    return "\n\n".join(ctx.persona.situational("", {"voice"}))


def ogg_seconds(ogg: bytes) -> float | None:
    """Длина Ogg/Opus в секундах: позиция (granule) последней страницы / 48 кГц. None — не Ogg."""
    i = ogg.rfind(b"OggS")
    if i < 0 or len(ogg) < i + 14:
        return None
    sec = int.from_bytes(ogg[i + 6:i + 14], "little") / 48000
    return sec if 0 < sec < 3600 else None


def _transcribe(cfg, path: str) -> str:
    with _lock:
        if _stt["m"] is None:
            from faster_whisper import WhisperModel
            _stt["m"] = WhisperModel(cfg.get("voice.sttModel", "small"), device="cpu", compute_type="int8",
                                     download_root=cfg.get("voice.models", "/data/models"), cpu_threads=2)
        _stt["t"] = time.time()
        segs, _ = _stt["m"].transcribe(path, language="ru", vad_filter=True, beam_size=1)
        return " ".join(s.text.strip() for s in segs).strip()


@hook("incoming", order=5)
async def transcribe_incoming(ctx, msg):
    if not ctx.cfg.get("voice.stt", True):
        return None
    for md in msg.media:
        if md.kind in ("voice", "video_note") and md.path:
            try:
                md.meta["transcript"] = await asyncio.get_running_loop().run_in_executor(None, _transcribe, ctx.cfg, md.path) or "(nothing audible)"
            except ImportError:
                return None
            except Exception as e:
                log.warning("расшифровка: %s", e)
    return None


@every("1m")
async def unload_idle(ctx):
    """Модель расшифровки выгружается после 10 мин простоя — на сервере мало памяти."""
    with _lock:
        if _stt["m"] is not None and time.time() - _stt["t"] > 600:
            _stt["m"] = None
            gc.collect()
