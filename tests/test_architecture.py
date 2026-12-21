"""Layer test (docs/architecture.md §2): who may import whom, read from the code with `ast`.

The rules are the table of §2. Every known exception of §2 is one entry of EXCEPTIONS: (importing file, imported
module) -> the line of §2 it belongs to. The test fails in two cases: an import breaks a rule and is not in the list;
an entry of the list is not needed any more (exceptions only shrink)."""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOP = ("app", "core", "plugins", "tools")

# What core may import from app/ (§2 table); app.sdk and below, each of these and anything below them.
CORE_MAY = ("app.sdk", "app.skills", "app.persona", "app.text", "app.render", "app.timeutil",
            "app.llm.base", "app.channels.base")
CONCRETE_CHANNELS = ("app.channels.telegram", "app.channels.botapi", "app.channels.bot")

SDK = "§2: app/sdk.py re-exports helpers from core"
TURN2 = "§2: app/turn2.py imports core.chat.feedback, core.chat.lang, core.core.examples"
GATE = "§2: core/* imports Gate from app.engine"
TOOLS = "§2: core/debug/panel_build.py imports tools.builder"
FOUND = "found by the layer test, 22.12"

# Loaders by name: the module name comes from a variable, so the test cannot read it (§2). The number is in §2.
LOADERS = {
    ("app/plugins.py", "import_module"),    # plugins by the name in plugin.json
    ("app/skills.py", "import_module"),     # skills and tools of a package, found by walking it
}

# (importing file, imported module) -> where it is written. The number of entries is the "layer exceptions" number
# of §15 and is written in §2; it may only go down.
EXCEPTIONS = {
    ("app/turn2.py", "core.chat.feedback"): TURN2,
    ("app/turn2.py", "core.chat.lang"): TURN2,
    ("app/turn2.py", "core.core.examples"): TURN2,
    ("app/sdk.py", "core.chat"): SDK,
    ("app/sdk.py", "core.chat.gallery"): SDK,
    ("app/sdk.py", "core.chat.gallery_inbox"): SDK,
    ("app/sdk.py", "core.core.examples"): SDK,
    ("app/sdk.py", "core.debug"): SDK,
    ("app/sdk.py", "core.life"): SDK,
    ("app/sdk.py", "core.people.notes"): SDK,
    ("core/life/busy.py", "app.engine"): GATE,
    ("core/life/sleep.py", "app.engine"): GATE,
    ("core/people/boundaries.py", "app.engine"): GATE,
    ("core/people/guests.py", "app.engine"): GATE + " (and Ctx)",
    ("core/debug/panel_build.py", "tools.builder"): TOOLS,
    ("core/debug/panel.py", "tools.builder"): FOUND + ": the control panel runs tools.builder",
    ("core/chat/feedback.py", "app.plugins"): FOUND + ": core reads plugin settings",
    ("core/chat/flirt.py", "app.plugins"): FOUND + ": core reads plugin settings",
    ("core/life/nightly.py", "app.plugins"): FOUND + ": core asks active()",
    ("core/life/state.py", "app.plugins"): FOUND + ": core asks active()",
    ("core/debug/panel.py", "app.plugins"): FOUND + ": the control panel toggles plugins",
    ("app/channels/telegram.py", "app.config"): FOUND + ": adapter imports the engine config",
    ("app/channels/telegram.py", "app.persona"): FOUND + ": adapter imports the engine persona",
    ("app/channels/bot.py", "app.config"): FOUND + ": adapter imports the engine config",
    ("app/channels/bot.py", "app.persona"): FOUND + ": adapter imports the engine persona",
}


def _package(rel: str) -> list[str]:
    parts = rel[:-3].split("/")
    return parts if parts[-1] == "__init__" else parts[:-1]


def imports_of(rel: str, tree: ast.AST) -> list[tuple[int, str]]:
    """(line, absolute module) of every import in the file, also the ones inside functions."""
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            out += [(n.lineno, a.name) for a in n.names]
        elif isinstance(n, ast.ImportFrom):
            if n.level:
                base = _package(rel)[:len(_package(rel)) - (n.level - 1)]
                mod = ".".join(base + ([n.module] if n.module else []))
            else:
                mod = n.module or ""
            if mod in TOP:    # `from app import timeutil` is the module app.timeutil
                out += [(n.lineno, f"{mod}.{a.name}") for a in n.names]
            else:
                out.append((n.lineno, mod))
    return out


LOADER_CALLS = ("import_module", "__import__")


def _loader_calls(tree: ast.AST):
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            name = getattr(n.func, "id", getattr(n.func, "attr", ""))
            if name in LOADER_CALLS and n.args:
                yield n, name


def string_imports_of(tree: ast.AST) -> list[tuple[int, str]]:
    """Modules named by a string literal in importlib.import_module("x") / __import__("x")."""
    return [(n.lineno, n.args[0].value) for n, _ in _loader_calls(tree)
            if isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)
            and n.args[0].value.split(".")[0] in TOP]


def dynamic_loaders_of(rel: str, tree: ast.AST) -> set[tuple[str, str]]:
    """(file, call) where the module name is not a literal: the test cannot see what is loaded."""
    return {(rel, name) for n, name in _loader_calls(tree) if not isinstance(n.args[0], ast.Constant)}


def _under(mod: str, prefixes) -> bool:
    return any(mod == p or mod.startswith(p + ".") for p in prefixes)


def broken_rule(rel: str, mod: str) -> str | None:
    """The rule of the §2 table that the import breaks, or None."""
    if mod.split(".")[0] not in TOP:
        return None
    parts = rel.split("/")
    if parts[0] == "plugins":
        own = ".".join(parts[:2])
        if _under(mod, ["app.sdk", own]):
            return None
        return "plugin imports only app.sdk and itself"
    if parts[0] == "core":
        if _under(mod, ("plugins",)):
            return "core does not import plugins"
        if _under(mod, CONCRETE_CHANNELS) and not rel.startswith("core/debug/"):
            return "core does not import concrete channels"
        if _under(mod, ("tools",)):
            return "core does not import tools"
        if mod.startswith("app") and not _under(mod, CORE_MAY) and not _under(mod, CONCRETE_CHANNELS):
            return "core imports from app/ only what the §2 table lists"
        return None
    if parts[0] == "app" and len(parts) > 1 and parts[1] in ("channels", "llm"):
        if _under(mod, ("app." + parts[1], "app.text")):
            return None
        return "adapters import only their own package and app.text"
    if parts[0] == "app":
        if _under(mod, ("core", "plugins", "tools")):
            return "the engine does not import core, plugins or tools"
    return None


def all_imports(root: Path):
    """{(file, module): [lines]} for every .py in app, core, plugins, tools."""
    found: dict[tuple[str, str], list[int]] = {}
    for top in TOP:
        for p in sorted((root / top).rglob("*.py")):
            rel = p.relative_to(root).as_posix()
            tree = ast.parse(p.read_text(encoding="utf-8"))
            for line, mod in imports_of(rel, tree) + string_imports_of(tree):
                if mod.startswith("tools."):    # one entry per package: tools.builder, not each of its modules
                    mod = ".".join(mod.split(".")[:2])
                found.setdefault((rel, mod), []).append(line)
    return found


def loaders(root: Path) -> set[tuple[str, str]]:
    out = set()
    for top in TOP:
        for p in sorted((root / top).rglob("*.py")):
            out |= dynamic_loaders_of(p.relative_to(root).as_posix(), ast.parse(p.read_text(encoding="utf-8")))
    return out


def violations(root: Path) -> dict[tuple[str, str], str]:
    return {k: r for k in all_imports(root) if (r := broken_rule(*k))}


def check(root: Path, exceptions=EXCEPTIONS, known_loaders=LOADERS) -> list[str]:
    """Messages: imports that break a rule outside the list, and list entries that are not needed any more."""
    found = violations(root)
    msgs = [f"{f}: imports {m} — {r}; not in EXCEPTIONS (docs/architecture.md §2)"
            for (f, m), r in found.items() if (f, m) not in exceptions]
    msgs += [f"{f}: EXCEPTIONS entry for {m} is not needed any more — delete it and lower the number in §2"
             for (f, m) in exceptions if (f, m) not in found]
    real = loaders(root)
    msgs += [f"{f}: {c}() with a name that is not a literal; not in LOADERS (docs/architecture.md §2)"
             for f, c in sorted(real - known_loaders)]
    msgs += [f"{f}: LOADERS entry for {c} is not needed any more — delete it and lower the number in §2"
             for f, c in sorted(known_loaders - real)]
    return msgs


def test_layers_hold_on_the_real_tree():
    assert check(ROOT) == []


def test_exceptions_count_matches_section_2():
    text = (ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
    m = re.search(r"\*\*Layer exceptions: (\d+)\b", text)
    assert m, "docs/architecture.md §2: the line '**Layer exceptions: N**' is missing"
    assert int(m.group(1)) == len(EXCEPTIONS), (
        f"docs/architecture.md §2 says {m.group(1)} layer exceptions, tests/test_architecture.py has {len(EXCEPTIONS)}")


def test_loaders_count_matches_section_2():
    text = (ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
    m = re.search(r"\*\*Loaders by name: (\d+)\b", text)
    assert m, "docs/architecture.md §2: the line '**Loaders by name: N**' is missing"
    assert int(m.group(1)) == len(LOADERS), (
        f"docs/architecture.md §2 says {m.group(1)} loaders by name, tests/test_architecture.py has {len(LOADERS)}")


def _copy_tree(tmp_path: Path) -> Path:
    for top in TOP:
        for p in (ROOT / top).rglob("*.py"):
            dst = tmp_path / p.relative_to(ROOT)
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(p.read_text(encoding="utf-8"), encoding="utf-8")
    return tmp_path


def test_planted_import_in_a_plugin_is_caught(tmp_path):
    tree = _copy_tree(tmp_path)
    assert check(tree) == []
    target = tree / "plugins" / "eggs" / "eggs.py"
    target.write_text("from core.chat import facts\n" + target.read_text(encoding="utf-8"), encoding="utf-8")
    msgs = check(tree)
    assert len(msgs) == 1 and "plugins/eggs/eggs.py" in msgs[0] and "core.chat" in msgs[0], msgs


def test_planted_string_import_in_a_plugin_is_caught(tmp_path):
    tree = _copy_tree(tmp_path)
    target = tree / "plugins" / "eggs" / "eggs.py"
    target.write_text('import importlib\nimportlib.import_module("core.chat")\n' + target.read_text(encoding="utf-8"),
                      encoding="utf-8")
    msgs = check(tree)
    assert len(msgs) == 1 and "plugins/eggs/eggs.py" in msgs[0] and "core.chat" in msgs[0], msgs


def test_new_loader_by_name_is_caught(tmp_path):
    tree = _copy_tree(tmp_path)
    target = tree / "core" / "life" / "busy.py"
    target.write_text("import importlib\nimportlib.import_module(NAME)\n" + target.read_text(encoding="utf-8"),
                      encoding="utf-8")
    msgs = check(tree)
    assert len(msgs) == 1 and "core/life/busy.py" in msgs[0] and "LOADERS" in msgs[0], msgs


def test_exception_that_is_not_needed_is_caught(tmp_path):
    tree = _copy_tree(tmp_path)
    extra = dict(EXCEPTIONS) | {("core/life/busy.py", "plugins.life"): "planted"}
    msgs = check(tree, extra)
    assert len(msgs) == 1 and "not needed any more" in msgs[0], msgs


def test_rules_on_small_cases():
    assert broken_rule("plugins/x/a.py", "app.sdk") is None
    assert broken_rule("plugins/x/a.py", "plugins.x.b") is None
    assert broken_rule("plugins/x/a.py", "plugins.y") is not None
    assert broken_rule("plugins/x/a.py", "app.engine") is not None
    assert broken_rule("core/a/b.py", "app.text") is None
    assert broken_rule("core/a/b.py", "plugins.life") is not None
    assert broken_rule("core/a/b.py", "app.channels.telegram") is not None
    assert broken_rule("core/debug/p.py", "app.channels.botapi") is None
    assert broken_rule("app/engine.py", "core.chat") is not None
    assert broken_rule("app/engine.py", "app.config") is None
    assert broken_rule("app/channels/x.py", "app.engine") is not None
    assert broken_rule("app/llm/x.py", "app.llm.base") is None
    assert string_imports_of(ast.parse('importlib.import_module("plugins.x")\n__import__("os")\nf(a)')) == [(1, "plugins.x")]
