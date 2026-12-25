"""Персона из папки (Obsidian): SOUL/STYLE/… + правила/ (по ситуации) + факты/ (по теме).

Формат:
  правила/*.md:  ---\\nwhen: always | every | keys | <флаг>\\nkeys: [слово, …]\\nlang: ru (необязательно)\\n---
                 always — в системный промпт (кешируется); every — каждый ход в пометки, в самый конец (памятка);
                 lang — только в чате на этом языке.
  факты/*.md:    ---\\nkeys: [слово, …]\\n---   (keys: auto — по совпадению слов темы со строками: архив памяти)
Флаги (night_or_asleep, yandere, group, voice — когда персона пишет голосовое, lang_<язык>; ситуация — flirt, dirty,
sad, photo_ask, question, batch, short, scene, scene_rp, scene_sexting, scene_peak, scene_after; …) движок передаёт
сам — можно заводить свои.
Файлы перечитываются, только если изменились (mtime).

Слои (кто раньше, тот главнее): state (paths.state — рабочая папка, сюда пишет бот) → папка персоны →
persona/ включённых плагинов. Пишет бот только в state: persona_file(ctx, rel).
words.md — слова, которые код узнаёт в сообщениях (флирт, сцена, откровенные просьбы): words(key). Здесь слои
складываются, а не заменяют друг друга — см. Persona.words.

Чужой чат (не личка владельца) читает гостевой вид — Persona.guest(): только папки guest/ внутри тех же слоёв.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Callable
from functools import lru_cache
from dataclasses import dataclass, field
from pathlib import Path

FM = re.compile(r"^---\n(.*?)\n---\n?(.*)$", re.S)
log = logging.getLogger("persona")

DEFAULT_FILES = ["IDENTITY.md", "SOUL.md", "USER.md", "MEMORY.md", "STYLE.md"]
GUEST = "guest"                                  # the folder inside every layer that a foreign chat reads
SHARED = ("реплики.md", "scenarios.md")          # read from the ordinary layers: core/chat/replicas.py drops private topics

# служебное в корне любого слоя персоны — не файлы персоны: база, сессия Telegram (ключ входа), бэкапы, медиа, галерея,
# скрытые файлы. memory/ и MEMORY.md сюда не входят: это заготовки памяти — часть персонажа.
RUNTIME = ("*.db", "*.db-*", "*.session*", "backups", "media", "gallery", ".*")


# keys фактов и правил ищутся с начала слова, а не подстрокой: «обед» не ловит «победил», «семь» — «восемь».
# Ключу от 4 букв можно стоять после русской приставки: «фотк» ловит «сфоткаться», «нравится» — «понравится».
PREFIXES = "(?:с|со|по|раз|рас|при|пере|за|на|вы|у|про|до|от|об|под)?"


@lru_cache(maxsize=4096)
def _key_re(key: str) -> re.Pattern:
    return re.compile(r"(?<!\w)" + (PREFIXES if len(key) >= 4 else "") + re.escape(key))


def key_in(key: str, text: str) -> bool:
    """Есть ли ключ в тексте (оба — в нижнем регистре) с начала слова."""
    return bool(_key_re(key).search(text))


@dataclass
class Doc:
    name: str
    meta: dict
    keys: list[str]
    body: str


def parse_fm(text: str, name: str = "") -> Doc:
    m = FM.match(text.replace("\r\n", "\n"))
    if not m:
        return Doc(name, {}, [], text.strip())
    meta = {}
    for line in m.group(1).splitlines():
        mm = re.match(r"^(\w+):\s*(.*)$", line)
        if mm:
            meta[mm.group(1)] = mm.group(2).strip()
    keys = [k.strip().lower() for k in meta.get("keys", "").strip("[]").split(",") if k.strip()]
    return Doc(name, meta, keys, m.group(2).strip())


def state_dir(cfg) -> Path:
    """Куда бот пишет файлы персоны: paths.state, без него (старые конфиги, тесты) — сама папка персоны."""
    return Path(cfg.get("paths.state") or cfg.get("persona.dir") or ".")


def runtime_dir(cfg) -> Path:
    """Рабочие файлы персоны (media, backups): paths.state, без него — paths.data."""
    return Path(cfg.get("paths.state") or cfg.get("paths.data") or "./data")


def persona_file(ctx, rel: str) -> Path:
    """Единственный путь записи файла персоны: <paths.state>/<rel> (папки создаются). Читать — ctx.persona.doc()/text()."""
    p = state_dir(ctx.cfg) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


@dataclass
class Persona:
    """Файлы персоны слоями: state (рабочая папка) → корень (папка персонажа) → persona/ включённых плагинов (extra)."""
    root: Path
    state: Path | None = None
    files: list[str] = field(default_factory=lambda: list(DEFAULT_FILES))
    lore_budget: int = 1800
    extra: Callable[[], list[Path]] | None = None
    _cache: dict[Path, tuple[float, Doc]] = field(default_factory=dict, repr=False)
    _guest: "Persona | None" = field(default=None, repr=False)

    def guest(self, intro: str = "") -> "Persona":
        """What a chat that is not the owner's private one reads: guest/ of every layer and nothing else from the ordinary
        files (except SHARED and words()). intro stands for a missing guest/SOUL.md — the ordinary one is never taken."""
        if self._guest is None:
            files = list(self.files) if "SOUL.md" in self.files else [*self.files, "SOUL.md"]
            self._guest = GuestPersona(self.root, self.state, files, self.lore_budget, full=self, intro=intro)
        return self._guest

    def layers(self) -> list[Path]:
        """Слои сверху вниз: кто раньше, тот главнее."""
        top = [self.state] if self.state and Path(self.state).resolve() != Path(self.root).resolve() else []
        return [*map(Path, top), Path(self.root), *(Path(p) for p in (self.extra() if self.extra else []))]

    def find(self, rel: str) -> Path | None:
        """Путь файла в самом верхнем слое, где он есть; только внутри слоя (как doc/folder: ../.env не читается)."""
        for layer in self.layers():
            if (p := self._inside(layer, rel)) and p.is_file():
                return p
        return None

    def text(self, rel: str, default: str = "") -> str:
        """Сырой текст файла (с frontmatter) из верхнего слоя, где он есть."""
        p = self.find(rel)
        return p.read_text(encoding="utf-8") if p else default

    def _read(self, p: Path) -> Doc | None:
        try:
            mt = p.stat().st_mtime
        except FileNotFoundError:
            self._cache.pop(p, None)
            return None
        hit = self._cache.get(p)
        if hit and hit[0] == mt:
            return hit[1]
        d = parse_fm(p.read_text(encoding="utf-8"), p.name)
        self._cache[p] = (mt, d)
        return d

    def words(self, key: str) -> re.Pattern | None:
        """Раздел «## key» файла words.md — одним регэкспом без учёта регистра; None — раздела нет ни в одном слое.
        Строка раздела — «- шаблон» (можно в `обратных кавычках`), строки склеиваются через «|».
        Слои складываются: персона добавляет слова к шаблонам плагинов, но убрать слово шаблона не может — так запись
        в файл персоны (её файловые инструменты пишут в state) не выключит, например, фильтр откровенных стикеров.
        Кривой шаблон пропускается с предупреждением в лог — ход не падает."""
        parts: list[str] = []
        head = re.compile(rf"^##\s*{re.escape(key)}\s*$(.*?)(?=^##\s|\Z)", re.M | re.S | re.I)
        for layer in self.layers():
            d = self._read(layer / "words.md")
            m = head.search(d.body) if d else None
            for line in (m.group(1).splitlines() if m else []):
                item = line.strip()
                if not item.startswith("- "):
                    continue
                item = item[2:].strip()
                if len(item) > 1 and item[0] == item[-1] == "`":
                    item = item[1:-1]
                try:
                    re.compile(item)
                except re.error as e:
                    log.warning("words.md (%s), раздел %s: шаблон «%s» пропущен — %s", layer, key, item, e)
                    continue
                if item and item not in parts:
                    parts.append(item)
        return re.compile("|".join(f"(?:{p})" for p in parts), re.I) if parts else None

    @staticmethod
    def _inside(layer: Path, rel: str) -> Path | None:
        """layer/rel if it stays inside the layer: persona.json `files` and callers must not read ../.env or /etc."""
        p = layer / rel
        try:
            p.resolve().relative_to(layer.resolve())
        except (ValueError, OSError):
            return None
        return p

    def doc(self, rel: str) -> Doc | None:
        for layer in self.layers():
            if (p := self._inside(layer, rel)) and (d := self._read(p)):
                return d
        return None

    def folder(self, rel: str) -> list[Doc]:
        names: dict[str, Path] = {}
        for layer in self.layers():
            d = self._inside(layer, rel)
            if d and d.is_dir():
                for p in d.glob("*.md"):
                    names.setdefault(p.name, layer)
        return [x for n in sorted(names) if (x := self._read(names[n] / rel / n))]

    def stable(self) -> str:
        """Постоянная часть системного промпта (кешируется): основные файлы + правила when: always."""
        parts = [d.body for f in self.files if (d := self.doc(f)) and d.body]
        parts += [r.body for r in self.folder("правила") if r.meta.get("when") == "always"]
        return "\n\n".join(parts)

    def situational(self, topic: str, flags: set[str]) -> list[str]:
        """Правила по ситуации: when: keys — по словам темы, when: <флаг> — если флаг включён, when: every — каждый ход.
        lang: <язык> — только если чат на этом языке (флаг lang_<язык>). Памятки (every) — последними: ближе к ответу."""
        topic = topic.lower()
        out, last = [], []
        for r in self.folder("правила"):
            w = r.meta.get("when", "")
            if w == "always":
                continue
            if (lang := r.meta.get("lang", "").strip()) and f"lang_{lang}" not in flags:
                continue
            ws = {x.strip() for x in str(w).replace("|", ",").split(",") if x.strip()}   # «group, keys» — любое из
            if "every" in ws:
                last.append(r.body)
            elif ("keys" in ws and any(key_in(k, topic) for k in r.keys)) or (ws & flags):
                out.append(r.body)
        return out + last

    def lore(self, topic: str) -> str:
        """Факты о себе по теме (lorebook), не больше lore_budget символов, самые подходящие первыми."""
        topic = topic.lower()
        stems = {w[:5] for w in re.findall(r"\w{5,}", topic)}
        auto = lambda f: [l for l in f.body.splitlines() if l.strip() and stems & {w[:5] for w in re.findall(r"\w{5,}", l.lower())}]
        scored = sorted((((len(auto(f)) if f.keys == ["auto"] else sum(key_in(k, topic) for k in f.keys)), f) for f in self.folder("факты")),
                        key=lambda x: -x[0])
        budget, picked = self.lore_budget, []
        for hits, f in scored:
            if hits == 0 or budget < 200:
                continue
            if f.keys == ["auto"]:                    # архив: только строки, где есть слова темы, свежие (нижние) первыми
                lines, n = [], 0
                for l in reversed(auto(f)):
                    if n + len(l) + 1 <= budget:
                        lines.insert(0, l)
                        n += len(l) + 1
                body = "\n".join(lines)
            else:
                body = f.body if len(f.body) <= budget else self._fit(f, topic, budget)
            if not body:
                continue
            budget -= len(body)
            picked.append(f"### {f.name.removesuffix('.md')}\n{body}")
        return "\n".join(picked)

    @staticmethod
    def _fit(f: Doc, topic: str, budget: int) -> str:
        """Файл больше бюджета: сначала пункты, где есть слова темы, потом остальные по порядку — сколько влезет."""
        lines = [l for l in f.body.splitlines() if l.strip()]
        hot = [l for l in lines if any(key_in(k, topic) and key_in(k, l.lower()) for k in f.keys)]
        out, n = [], 0
        for l in hot + [l for l in lines if l not in hot]:
            if n + len(l) + 1 > budget:
                continue
            out.append(l)
            n += len(l) + 1
        return "\n".join(l for l in lines if l in out)


@dataclass
class GuestPersona(Persona):
    """The guest view of a persona (Persona.guest). Read-only: files are written by persona_file from the full view."""
    full: Persona | None = None
    intro: str = ""
    _warned: bool = field(default=False, repr=False)

    def layers(self) -> list[Path]:
        return [layer / GUEST for layer in self.full.layers()]

    def words(self, key: str) -> re.Pattern | None:
        return self.full.words(key)                  # recognition only, it never reaches a prompt

    def _no_soul(self) -> str:
        if not self._warned:
            self._warned = True
            log.warning("no guest/SOUL.md: foreign chats get only name, age, city and vibe from the persona's settings")
        return self.intro

    def find(self, rel: str) -> Path | None:
        return self.full.find(rel) if rel in SHARED else super().find(rel)

    def text(self, rel: str, default: str = "") -> str:
        if rel == "SOUL.md" and not self.find(rel):
            return self._no_soul()
        return super().text(rel, default)

    def doc(self, rel: str) -> Doc | None:
        if rel in SHARED:
            return self.full.doc(rel)
        d = super().doc(rel)
        return Doc(rel, {}, [], self._no_soul()) if d is None and rel == "SOUL.md" else d
