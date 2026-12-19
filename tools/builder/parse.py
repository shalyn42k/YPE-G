"""Разбор экспорта Telegram (Desktop → Export chat history): HTML (messages*.html) или JSON (result.json).

Выход — список Msg в хронологическом порядке. Медиа не скачиваем — только вид (стикер, фото, гифка…) и эмодзи стикера.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Msg:
    id: int
    ts: float
    sender: str
    text: str = ""
    kind: str = "text"          # text | sticker | photo | gif | video | voice | round | file | service
    reply_to: int | None = None
    forwarded: bool = False
    emoji: str = ""             # эмодзи стикера (JSON) — в HTML его нет


def _clean(s: str) -> str:
    s = re.sub(r"<br\s*/?>", "\n", s)
    s = re.sub(r"<[^>]+>", "", s)
    return html.unescape(s).strip()


KINDS = [("sticker_wrap", "sticker"), ("animated_wrap", "gif"), ("photo_wrap", "photo"), ("video_file_wrap", "video"),
         ("media_voice_message", "voice"), ("media_video", "round"), ("round_video", "round"), ("media_file", "file"),
         ("media_photo", "photo")]


def parse_html(folder: Path) -> list[Msg]:
    files = sorted(folder.glob("messages*.html"), key=lambda p: int(re.sub(r"\D", "", p.stem) or 1))
    out: list[Msg] = []
    sender = ""
    for f in files:
        s = f.read_text(encoding="utf-8")
        for block in re.split(r'(?=<div class="message (?:default|service))', s)[1:]:
            mid = re.search(r'id="message(-?\d+)"', block)
            if block.startswith('<div class="message service'):
                sender = ""        # после служебного (дата) — следующий с from_name
                continue
            fwd = 'class="forwarded body"' in block
            main = block.split('class="forwarded body"')[0] if fwd else block
            name = re.search(r'<div class="from_name">\s*(.*?)\s*</div>', main, re.S)
            if name and "joined" not in block[:80]:
                sender = _clean(name.group(1))
            elif name and not sender:
                sender = _clean(name.group(1))
            date = re.search(r'class="pull_right date details" title="([^"]+)"', block)
            if not (mid and date):
                continue
            d = date.group(1)
            ts = dt.datetime.strptime(d[:19], "%d.%m.%Y %H:%M:%S")
            tzm = re.search(r"UTC([+-]\d\d):(\d\d)", d)
            if tzm:
                off = int(tzm.group(1)) * 60 + (1 if tzm.group(1)[0] == "+" else -1) * int(tzm.group(2))
                ts = ts.replace(tzinfo=dt.timezone(dt.timedelta(minutes=off)))
            texts = re.findall(r'<div class="text">(.*?)</div>', block, re.S)
            kind = next((k for cls, k in KINDS if cls in block), "text")
            rep = re.search(r'GoToMessage\((\d+)\)', block)
            out.append(Msg(int(mid.group(1)), ts.timestamp(), sender, _clean(texts[0]) if texts else "", kind,
                           int(rep.group(1)) if rep else None, fwd))
    return out


JKIND = {"sticker": "sticker", "animation": "gif", "video_file": "video", "voice_message": "voice",
         "video_message": "round", "audio_file": "file"}


def _jtext(t) -> str:
    if isinstance(t, str):
        return t
    return "".join(x if isinstance(x, str) else x.get("text", "") for x in t or [])


def parse_json(path: Path) -> list[Msg]:
    data = json.loads(path.read_text(encoding="utf-8"))
    out = []
    for m in data.get("messages", []):
        if m.get("type") != "message":
            continue
        kind = "photo" if m.get("photo") else JKIND.get(m.get("media_type", ""), "file" if m.get("file") else "text")
        out.append(Msg(m["id"], float(m.get("date_unixtime") or 0), m.get("from") or "", _jtext(m.get("text")).strip(), kind,
                       m.get("reply_to_message_id"), bool(m.get("forwarded_from")), m.get("sticker_emoji", "")))
    return out


def load(path: str | Path) -> list[Msg]:
    p = Path(path).expanduser()
    if p.is_file():
        return parse_json(p)
    if (p / "result.json").exists():
        return parse_json(p / "result.json")
    return parse_html(p)


def speakers(msgs: list[Msg]) -> list[tuple[str, int]]:
    c: dict[str, int] = {}
    for m in msgs:
        c[m.sender] = c.get(m.sender, 0) + 1
    return sorted(c.items(), key=lambda kv: -kv[1])
