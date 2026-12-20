"""Файлы: папка персоны и хранилище Obsidian — с фиксированной раскладкой путей,
чтобы правила персоны (правила/дело.md и др.) ссылались на них единообразно:

  memory/…, факты/…, MEMORY.md  → файлы персоны: читаются слоями (paths.state → папка персоны → persona/ плагинов),
                                   пишутся только в paths.state (папка персоны может быть только для чтения)
  _vault/…                       → корень хранилища (paths.vault); не задан — закрыто
  <A>/…                          → хранилище/<A> для каждого A из paths.vaultAliases (тоже только при paths.vault)
  media/…                        → входящие медиа (<paths.state>/media)

Закрыто всегда: behavior.privatePaths — пути от корня хранилища (по умолчанию пусто: задайте явно; если задан,
но ни один путь не годится — хранилище закрыто целиком). Служебное (база, сессия, бэкапы, медиа, галерея, скрытое) в
корне любого слоя и сами файлы paths.db, telegram.session, settings.json — где бы ни лежали. Корни (папка персоны,
слои, хранилище, псевдонимы, media/) и папки, внутри которых лежит служебное, нельзя удалить, переместить или
перезаписать. Перемещение и удаление — с бэкапом в <paths.state>/backups; больше 10 файлов за раз — только с
confirm=true (сначала план владельцу). Только для владельца.
"""
from __future__ import annotations

import datetime as dt
import errno
import fnmatch
import os
import re
import shutil
from pathlib import Path
from typing import Annotated

import logging

from app.persona import RUNTIME, runtime_dir, state_dir
from app.skills import tool

PRIVATE_DEFAULT: list[str] = []      # своих приватных папок движок не знает — behavior.privatePaths задаётся явно
TEXT_EXT = {".md", ".txt", ".json", ".canvas", ".csv", ".yaml", ".yml"}


log = logging.getLogger("files")
_warned: set[str] = set()


class Denied(Exception):
    pass


VAULT_RO = ("the vault is read-only for you: the owner's notes are handled by the system, not by you. "
            "Do not say you wrote or changed anything; if the owner wants something noted, "
            "ask them to say it as a task for the system.")
_RO_WRITE = "Not allowed: read-only here ({}). Nothing was written — do not say it was."
_RO_ERRNO = {errno.EROFS: "EROFS", errno.EACCES: "EACCES", errno.EPERM: "EPERM"}


def _ro(e: OSError) -> str | None:
    """Имя errno, если запись не вышла из-за ro-монтирования или прав; другие OSError — None (летят как раньше)."""
    return _RO_ERRNO.get(e.errno)


def _vault_ro(ctx) -> bool:
    """paths.vaultReadOnly — только настоящий true; любое другое не-false значение — предупреждение и режим выключен."""
    v = ctx.cfg.get("paths.vaultReadOnly")
    if v is True:
        return True
    if v is not None and v is not False:
        _warn_once("vaultReadOnly", "paths.vaultReadOnly: «%r» — нужен true/false (булево), режим выключен", v)
    return False


PERSONA_TOP = {"memory", "факты", "правила"}       # папки персоны — псевдоним хранилища не может их перекрыть


def _warn_once(key: str, msg: str, *args) -> None:
    if key not in _warned:
        _warned.add(key)
        log.warning(msg, *args)


def norm_private(entries) -> list[str]:
    """behavior.privatePaths → пути от корня хранилища: без / и ./ по краям; с «..» — отбрасываются (с предупреждением)."""
    out = []
    for e in entries or []:
        x = str(e).strip()
        while True:
            y = x.strip("/")
            y = y[2:] if y.startswith("./") else y
            if y == x:
                break
            x = y
        if x in ("", "."):
            continue
        if ".." in x.split("/"):
            _warn_once("priv:" + x, "behavior.privatePaths: «%s» с «..» — пропущен", e)
            continue
        out.append(x)
    return out


def _aliases(ctx) -> list[str]:
    """paths.vaultAliases: верхние папки хранилища, доступные без префикса _vault/ (одно имя, без / и служебных).
    Имя, совпадающее с собственной папкой/файлом персоны верхнего уровня (memory, факты, …), отбрасывается."""
    out = []
    for a in ctx.cfg.get("paths.vaultAliases") or []:
        a = str(a).strip().strip("/")
        if not a or "/" in a or a in ("..", "media") or a.startswith(("_", ".")):
            _warn_once("alias:" + a, "paths.vaultAliases: «%s» — недопустимое имя, пропущен", a)
            continue
        if a in PERSONA_TOP or any((layer / a).exists() for layer in _layers(ctx)):
            _warn_once("alias:" + a, "paths.vaultAliases: «%s» совпадает с файлом персоны — пропущен", a)
            continue
        out.append(a)
    return out


def _private(ctx) -> list[str] | None:
    """behavior.privatePaths после нормализации; None — задан, но ни один путь не годится (хранилище закрыто целиком)."""
    raw = ctx.cfg.get("behavior.privatePaths") or []
    priv = norm_private(raw)
    if raw and not priv:
        _warn_once("priv:all", "behavior.privatePaths задан, но ни один путь не годится — хранилище закрыто целиком")
        return None
    return priv


def _roots(ctx) -> dict[str, Path]:
    """Корень "" — куда пишутся файлы персоны (paths.state); читаются они слоями (_layers)."""
    v = ctx.cfg.get("paths.vault")
    vault = Path(v).resolve() if v else None          # хранилище не подключено — _vault/ и псевдонимы закрыты
    if vault and _private(ctx) == []:
        _warn_once(str(vault), "paths.vault задан, а behavior.privatePaths пуст — в хранилище нет закрытых папок")
    roots: dict[str, Path | None] = {a: (vault / a if vault else None) for a in _aliases(ctx)}
    roots.update({"_vault": vault,
                  "media": runtime_dir(ctx.cfg) / "media", "": state_dir(ctx.cfg).resolve()})
    return roots


def _layers(ctx) -> list[Path]:
    """Слои файлов персоны сверху вниз: state → папка персоны → persona/ включённых плагинов."""
    out = [state_dir(ctx.cfg).resolve()]
    for layer in ctx.persona.layers():
        r = Path(layer).resolve()
        if r not in out:
            out.append(r)
    return out


def _own(ctx, rel: str) -> bool:
    """Путь — про файлы персоны (без префикса _vault/, media/ и псевдонимов хранилища)."""
    head = str(rel or "").strip().lstrip("/").split("/", 1)[0]
    return not (head and head in _roots(ctx))


def _inside(p: Path, root: Path) -> bool:
    return p == root or root in p.parents


def _secrets(ctx) -> list[Path]:
    """Файлы движка, которые закрыты, где бы ни лежали: база (с -wal/-shm/-journal), сессия Telegram, settings.json."""
    out = []
    db = ctx.cfg.get("paths.db")
    if db:
        out += [Path(str(db) + sfx).resolve() for sfx in ("", "-wal", "-shm", "-journal")]
    if sess := ctx.cfg.get("telegram.session"):
        out.append(Path(sess).resolve())
    if sp := getattr(ctx.cfg, "path", None):
        out.append(Path(sp).resolve())
    return out


def _runtime(ctx, p: Path) -> bool:
    """Служебный файл/папка в корне любого слоя (state, папка персоны, persona/ плагинов) или внутри такой папки;
    либо сам файл базы/сессии/настроек."""
    if p in _secrets(ctx):
        return True
    for layer in _layers(ctx):
        if p != layer and _inside(p, layer):
            top = p.relative_to(layer).parts[0]
            if any(fnmatch.fnmatch(top, pat) for pat in RUNTIME):
                return True
    return False


def _guarded(ctx) -> list[Path]:
    """Что нельзя удалить/переместить/перезаписать ни само, ни вместе с папкой, где оно лежит: корни, служебные папки,
    файлы базы/сессии/настроек."""
    rd = runtime_dir(ctx.cfg).resolve()
    out = [v.resolve() for v in _roots(ctx).values() if v] + _layers(ctx) + _secrets(ctx)
    out += [rd, rd / "backups", rd / "media", Path(ctx.cfg.get("paths.data") or "./data").resolve()]
    if g := ctx.cfg.get("paths.gallery"):
        out.append(Path(g).resolve())
    return out


def _check_guarded(ctx, p: Path) -> None:
    for g in _guarded(ctx):
        if _inside(g, p):                      # сам корень или папка, внутри которой он лежит
            raise Denied("this is a root or service folder — it cannot be deleted, moved or overwritten")


def _hidden(ctx, path: str, c: Path) -> bool:
    """Не показывать в списке/поиске: служебное в paths.state (кроме обхода через media/…)."""
    return str(path or "").strip().lstrip("/").split("/", 1)[0] != "media" and _runtime(ctx, c.resolve())


def resolve(ctx, rel: str, write: bool = False, into: bool = False) -> Path:
    """Путь по раскладке. Файлы персоны: write=True — только paths.state; иначе — верхний слой, где он есть (нет нигде —
    state). Папка персоны и persona/ плагинов — только для чтения. Путь не выходит из своего корня (../ запрещён).
    write=True: корень и папку, где лежит служебное, менять нельзя (into=True — это папка назначения: в корень можно)."""
    rel = str(rel or "").strip().lstrip("/")
    if ".." in Path(rel).parts:
        raise Denied("outside the allowed folders")
    roots = {k: (v.resolve() if v else None) for k, v in _roots(ctx).items()}
    head = rel.split("/", 1)[0]
    base = roots.get(head) if head in roots and head else None
    if head and head in roots and base is None:
        raise Denied("the vault is not connected (paths.vault)")
    if write and base and head != "media" and _vault_ro(ctx):
        raise Denied(VAULT_RO)
    if base and head != "media" and _private(ctx) is None:
        raise Denied("the vault is closed: behavior.privatePaths has no valid path")
    if base:
        p = (base / rel.split("/", 1)[1] if "/" in rel else base).resolve()
        if not _inside(p, base):
            raise Denied("outside the allowed folders")
    else:
        st = roots[""]
        p = (st / rel).resolve()
        if not _inside(p, st):
            raise Denied("outside the allowed folders")
        if not write:                        # чтение — верхний слой, где файл есть
            for layer in _layers(ctx):
                q = (layer / rel).resolve()
                if _inside(q, layer) and q.exists():
                    p = q
                    break
    if head != "media" and _runtime(ctx, p):
        raise Denied("these are the engine's service files")
    if write and not into:
        _check_guarded(ctx, p)
    vault = roots["_vault"]
    for priv in (_private(ctx) or PRIVATE_DEFAULT) if vault else ():
        pp = (vault / priv).resolve()
        if p == pp or pp in p.parents:
            raise Denied("this is a private folder — only at the owner's direct request, and not through you")
    return p


def _backup(ctx, paths: list[Path], tag: str) -> Path:
    stamp = dt.datetime.now().strftime("%Y-%m-%d-%H%M%S")
    bdir = (runtime_dir(ctx.cfg) / "backups").resolve()
    for p in paths:
        if _inside(bdir, Path(p).resolve()):             # бэкап папки, внутри которой лежат бэкапы, — копия в себя
            raise Denied("this folder holds backups — it cannot be touched as a whole")
    dst = bdir / f"{stamp}-{tag}"
    for p in paths:
        if p.exists():
            target = dst / p.name
            target.parent.mkdir(parents=True, exist_ok=True)
            (shutil.copytree if p.is_dir() else shutil.copy2)(p, target)
    return dst


def _rel(ctx, p: Path) -> str:
    roots = _roots(ctx)
    vault, media = roots["_vault"], roots["media"].resolve()
    vault = vault.resolve() if vault else None
    if _inside(p, media):
        return "media/" + str(p.relative_to(media)) if p != media else "media"
    for layer in _layers(ctx):
        try:
            return str(p.relative_to(layer))
        except ValueError:
            continue
    return "_vault/" + str(p.relative_to(vault)) if vault and vault in p.parents else str(p)


def _dirs(ctx, path: str) -> list[Path]:
    """Папка по пути; для файлов персоны — эта папка во всех слоях, где она есть (верхний первым)."""
    if not _own(ctx, path):
        return [resolve(ctx, path)]
    resolve(ctx, path)                      # проверка доступа
    rel = str(path or "").strip().lstrip("/")
    return [d for layer in _layers(ctx) if (d := (layer / rel).resolve()).is_dir() and (d == layer or layer in d.parents)]


@tool(access="owner")
async def file_read(ctx, path: Annotated[str, "path (memory/…, факты/…, _vault/… or a vault alias)"],
                    offset: Annotated[int, "from which line"] = 0, limit: Annotated[int, "how many lines, up to 400"] = 200) -> str:
    """Read a file from your folder or the owner's Obsidian vault."""
    try:
        p = resolve(ctx, path)
    except Denied as e:
        return f"Not allowed: {e}"
    if not p.is_file():
        return "No such file."
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    part = lines[max(0, offset): max(0, offset) + max(1, min(limit, 400))]
    more = f"\n… {len(lines) - offset - len(part)} more lines" if offset + len(part) < len(lines) else ""
    return "\n".join(part) + more


@tool(access="owner")
async def file_list(ctx, path: Annotated[str, "folder"] = "", pattern: Annotated[str, "mask, e.g. *.md"] = "*") -> str:
    """List files and folders."""
    try:
        dirs = _dirs(ctx, path)
    except Denied as e:
        return f"Not allowed: {e}"
    if not dirs or not dirs[0].is_dir():
        return "No such folder."
    seen: dict[str, Path] = {}
    for d in dirs:
        for c in d.iterdir():
            seen.setdefault(c.name, c)
    out = []
    for name in sorted(seen):
        c = seen[name]
        if _hidden(ctx, path, c):
            continue
        try:
            resolve(ctx, _rel(ctx, c))
        except Denied:
            continue
        if fnmatch.fnmatch(c.name, pattern) or c.is_dir():
            out.append(c.name + ("/" if c.is_dir() else ""))
    return "\n".join(out[:300]) or "(empty)"


@tool(access="owner")
async def file_search(ctx, query: Annotated[str, "what to search (text or file name)"],
                      path: Annotated[str, "where to search"] = "_vault") -> str:
    """Find files by name or by text inside (up to 30 matches)."""
    try:
        roots = _dirs(ctx, path)
    except Denied as e:
        return f"Not allowed: {e}"
    q, hits, seen = query.lower(), [], set()
    for dp, dns, fns in (w for root in roots for w in os.walk(root)):
        dns[:] = [d for d in dns if not d.startswith(".") and not _hidden(ctx, path, Path(dp) / d)]
        for fn in fns:
            f = Path(dp) / fn
            if _hidden(ctx, path, f):
                continue
            if _rel(ctx, f) in seen:                     # тот же файл в нижнем слое перекрыт верхним
                continue
            seen.add(_rel(ctx, f))
            try:
                resolve(ctx, _rel(ctx, f))
            except Denied:
                continue
            if q in fn.lower():
                hits.append(_rel(ctx, f))
            elif f.suffix in TEXT_EXT and f.stat().st_size < 2_000_000:
                txt = f.read_text(encoding="utf-8", errors="ignore")
                i = txt.lower().find(q)
                if i >= 0:
                    hits.append(f"{_rel(ctx, f)}: …{' '.join(txt[max(0, i - 60): i + 80].split())}…")
            if len(hits) >= 30:
                return "\n".join(hits)
    return "\n".join(hits) or "Nothing found."


@tool(access="owner")
async def file_write(ctx, path: Annotated[str, "path"], text: Annotated[str, "text"],
                     mode: Annotated[str, "append — add to the end, replace — replace the whole file, create — new file only"] = "append") -> str:
    """Write to a file (append, replace or create). A backup is made before replacing."""
    try:
        src, p = resolve(ctx, path), resolve(ctx, path, write=True)    # файлы персоны: текущий — из слоёв, запись — в state
    except Denied as e:
        return f"Not allowed: {e}"
    if p.is_dir() or src.is_dir():
        return "Not allowed: this is a folder, not a file."
    if mode == "create" and src.exists():
        return "This file already exists — choose append or replace."
    if mode == "replace" and src.exists():
        try:
            _backup(ctx, [src], "replace")
        except Denied as e:
            return f"Not allowed: {e}"
    if mode == "append" and src.is_file():
        cur = src.read_text(encoding="utf-8")
        out = cur + ("" if cur.endswith("\n") or not cur else "\n") + text.rstrip("\n") + "\n"
    else:
        out = text.rstrip("\n") + "\n"
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(out, encoding="utf-8")
    except OSError as e:
        if name := _ro(e):
            return _RO_WRITE.format(name)
        raise
    ctx.db.event("file", op=mode, path=_rel(ctx, p))
    return "Written."


@tool(access="owner")
async def file_edit(ctx, path: Annotated[str, "path"], old: Annotated[str, "the exact piece to replace (must occur once)"],
                    new: Annotated[str, "what to replace it with"]) -> str:
    """Edit a file in place: replace a piece of text (a backup is made)."""
    try:
        src, p = resolve(ctx, path), resolve(ctx, path, write=True)
    except Denied as e:
        return f"Not allowed: {e}"
    if not src.is_file():
        return "No such file."
    cur = src.read_text(encoding="utf-8")
    n = cur.count(old)
    if n != 1:
        return f"The piece occurs {n} times — exactly one is needed, take more context."
    try:
        _backup(ctx, [src], "edit")
    except Denied as e:
        return f"Not allowed: {e}"
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(cur.replace(old, new, 1), encoding="utf-8")
    except OSError as e:
        if name := _ro(e):
            return _RO_WRITE.format(name)
        raise
    ctx.db.event("file", op="edit", path=_rel(ctx, p))
    return "Edited."


@tool(access="owner")
async def file_move(ctx, sources: Annotated[list[str], "what to move (files/folders)"], target: Annotated[str, "where to (folder)"],
                    confirm: Annotated[bool, "true — the owner already approved the plan (needed for more than 10 files)"] = False) -> str:
    """Move files/folders (with a backup). More than 10 — first show the owner the plan and ask."""
    if len(sources) > 10 and not confirm:
        return f"That is {len(sources)} files — first briefly describe the plan to the owner and ask, then repeat with confirm=true."
    try:
        src = [resolve(ctx, s, write=True) for s in sources]      # файлы персоны — только рабочие копии (state)
        dst = resolve(ctx, target, write=True, into=True)
        missing = [s for s, p in zip(sources, src) if not p.exists()]
        if missing:
            return "Not found: " + ", ".join(missing[:10]) + " — nothing was moved."
        if any(_inside(dst, p) for p in src):
            raise Denied("a folder cannot be moved into itself")
        seen: set[str] = set()
        for p in src:                                # куда ляжет каждый: не служебное и ничего не перезаписывает
            final = (dst / p.name).resolve()
            if _runtime(ctx, final):
                raise Denied("these are the engine's service files")
            _check_guarded(ctx, final)
            if final.exists() or final.is_symlink() or p.name in seen:
                raise Denied(f"there is already a file {p.name} there")
            seen.add(p.name)
        bk = _backup(ctx, src, "move")
    except Denied as e:
        return f"Not allowed: {e}"
    try:
        dst.mkdir(parents=True, exist_ok=True)
        for p in src:
            shutil.move(str(p), str(dst / p.name))
    except OSError as e:
        if _ro(e):
            return ("Not allowed: read-only here — some files may already be copied or moved: "
                    "check what is in the target before trying again")
        raise
    ctx.db.event("file", op="move", n=len(src), to=_rel(ctx, dst), backup=str(bk))
    return f"Moved {len(src)} → {_rel(ctx, dst)}. Backup: {bk.name}. Check links to them (canvas, notes), if any."


@tool(access="owner")
async def file_delete(ctx, path: Annotated[str, "what to delete"], confirm: Annotated[bool, "true — the owner directly asked to delete it"] = False) -> str:
    """Delete a file or folder (it goes to a backup trash, not forever). Only at the owner's direct request."""
    try:
        p = resolve(ctx, path, write=True)            # отказ (в т.ч. хранилище только на чтение) — раньше просьбы о confirm
    except Denied as e:
        return f"Not allowed: {e}"
    if not confirm:
        return "Deleting only at the owner's direct request — ask them, then repeat with confirm=true."
    try:
        if not p.exists():
            return "No such thing."
        bk = _backup(ctx, [p], "trash")
    except Denied as e:
        return f"Not allowed: {e}"
    try:
        (shutil.rmtree if p.is_dir() else os.remove)(p)
    except OSError as e:
        if name := _ro(e):
            if p.is_dir():
                return (f"Not allowed: read-only here ({name}) — some files may already be deleted (a backup was made): "
                        "check what is left before trying again")
            return f"Not allowed: read-only here ({name}). Nothing was deleted — do not say it was."
        raise
    ctx.db.event("file", op="delete", path=_rel(ctx, p), backup=str(bk))
    return f"Deleted (a copy is in backup {bk.name})."


@tool(access="owner")
async def file_links_check(ctx, path: Annotated[str, "where to check (folder or file)"] = "_vault") -> str:
    """Check that links in canvases (.canvas) and notes (![[…]], [[…]]) point to existing files — after a move."""
    import json as _json
    try:
        root = resolve(ctx, path)
    except Denied as e:
        return f"Not allowed: {e}"
    vault = _roots(ctx)["_vault"] or root
    names = {f.name for f in vault.rglob("*") if f.is_file()} | {f.stem for f in vault.rglob("*.md")}
    files = [root] if root.is_file() else [f for f in root.rglob("*") if f.suffix in (".md", ".canvas")]
    broken = []
    for f in files:
        try:
            resolve(ctx, _rel(ctx, f))
        except Denied:
            continue
        txt = f.read_text(encoding="utf-8", errors="ignore")
        if f.suffix == ".canvas":
            try:
                nodes = _json.loads(txt).get("nodes", [])
            except ValueError:
                broken.append(f"{_rel(ctx, f)}: not readable as JSON")
                continue
            for n in nodes:
                if n.get("type") == "file" and not (vault / n["file"]).exists():
                    broken.append(f"{_rel(ctx, f)} → {n['file']}")
        else:
            for m in re.finditer(r"!?\[\[([^\]|#]+)", txt):
                target = m.group(1).strip()
                if Path(target).name not in names and not (vault / target).exists() and not (vault / (target + ".md")).exists():
                    broken.append(f"{_rel(ctx, f)} → {target}")
    return ("Broken links:\n" + "\n".join(broken[:50])) if broken else f"All good: checked {len(files)} files."
