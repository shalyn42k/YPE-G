"""Docs claims test (docs/architecture.md §17): what the docs say and the code can count is checked against the code.

A number that this test checks stands in the text with a dagger: `12†`. A mismatch fails the test with the claim, the
place in the document and what the code says. Measurements on the live install are not checked here: they carry a
date and a source."""
import ast
import re
from pathlib import Path

from tests.test_architecture import ROOT, imports_of

TOP = ("app", "core", "plugins", "tools")
LIMIT = 500          # §17: files ≤ ~500 lines
TOLERANCE = 0.10     # for "~N"
DOC = "docs/architecture.md"
SIX = {"relationship", "attitude", "learning", "yandere", "persona_switch", "photogen"}


def section2(root: Path) -> str:
    text = (root / DOC).read_text(encoding="utf-8")
    m = re.search(r"^## 2\. Layers and dependencies\n(.*?)^## 3\. ", text, re.S | re.M)
    assert m, f"{DOC}: section 2 not found"
    return m.group(1)


def _bullet(sec: str, start: str) -> str:
    m = re.search(rf"^- {re.escape(start)}.*?(?=^- |^\n|\Z)", sec, re.S | re.M)
    assert m, f"{DOC} §2: the item '{start}…' is missing"
    return m.group(0)


def py_files(root: Path, tops=TOP):
    return sorted(p for t in tops for p in (root / t).rglob("*.py"))


def rel(root: Path, p: Path) -> str:
    return p.relative_to(root).as_posix()


# ---- the claims; each returns a list of messages, empty when the doc is right

def claim_six_by_name(root: Path) -> list[str]:
    sec = section2(root)
    m = re.search(r"knows six†\s+by name\s+\((.*?)\)\. ", sec, re.S)
    if not m:
        return [f"{DOC} §2: 'knows six† by name (…)' is missing"]
    inside = m.group(1)
    named = set(re.findall(r"`([a-z_]+)`", inside.split(":")[0]))
    files = re.findall(r"`((?:app|core)/[a-z0-9_/]+\.py)`", inside)
    msgs = []
    if named != SIX:
        msgs.append(f"{DOC} §2: the plugins core knows by name are {sorted(named)}, the test expects {sorted(SIX)}")
    strings: dict[str, set[str]] = {}
    for p in py_files(root, ("core",)):
        for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(n, ast.Constant) and n.value in SIX:
                strings.setdefault(rel(root, p), set()).add(n.value)
    # strict reading of the text: the files listed are exactly the core files that hold one of the names as a string,
    # and every name is held by at least one listed file
    for f in files:
        if f not in strings:
            msgs.append(f"{DOC} §2: {f} has none of the names {sorted(named)} as a string — remove it from the list")
    for f in sorted(set(strings) - set(files)):
        msgs.append(f"{DOC} §2: {f} knows {sorted(strings[f])} by name and is not in the list of files")
    for name in sorted(named):
        if not any(name in strings.get(f, ()) for f in files):
            msgs.append(f"{DOC} §2: no listed file holds '{name}' as a string — core does not know it by name any "
                        "more, or the file list is wrong")
    return msgs


def claim_chat_life(root: Path) -> list[str]:
    sec = section2(root)
    m = re.search(r"\(\s*(\d+)† imports each way\)", sec)
    if not m:
        return [f"{DOC} §2: '(N† imports each way)' is missing"]
    n = {"chat->life": 0, "life->chat": 0}
    for p in py_files(root, ("core",)):
        r = rel(root, p)
        for _, mod in imports_of(r, ast.parse(p.read_text(encoding="utf-8"))):
            if r.startswith("core/chat/") and (mod == "core.life" or mod.startswith("core.life.")):
                n["chat->life"] += 1
            if r.startswith("core/life/") and (mod == "core.chat" or mod.startswith("core.chat.")):
                n["life->chat"] += 1
    return [f"{DOC} §2 says {m.group(1)} imports {k} each way, the code has {v}"
            for k, v in n.items() if v != int(m.group(1))]


def claim_sizes(root: Path) -> list[str]:
    item = _bullet(section2(root), "Files over the size limit")
    listed = {}
    for f, num in re.findall(r"`([a-z0-9_/]+\.py)` \((~?\d+)†?(?: lines)?\)", item):
        listed[f] = num
    msgs = []
    over = {}
    for p in py_files(root):
        n = len(p.read_text(encoding="utf-8").splitlines())
        if n > LIMIT:
            over[rel(root, p)] = n
    for f, num in listed.items():
        path = root / f
        if not path.exists():
            msgs.append(f"{DOC} §2: {f} is in the size list, but the file is gone")
            continue
        real = len(path.read_text(encoding="utf-8").splitlines())
        want = int(num.lstrip("~"))
        if real <= LIMIT:
            msgs.append(f"{DOC} §2: {f} has {real} lines, under the limit of {LIMIT} — remove it from the size list")
        elif num.startswith("~") and abs(real - want) > want * TOLERANCE:
            msgs.append(f"{DOC} §2: {f} is written as ~{want} lines, the code has {real} (more than 10% apart)")
        elif not num.startswith("~") and real != want:
            msgs.append(f"{DOC} §2: {f} is written as {want} lines, the code has {real}")
    for f, n in over.items():
        if f not in listed:
            msgs.append(f"{DOC} §2: {f} has {n} lines, over the limit of {LIMIT}, and is not in the size list")
    return msgs


MUTABLE = (ast.Dict, ast.List, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp)
MAKERS = {"dict", "list", "set", "defaultdict", "OrderedDict", "deque", "Counter", "bytearray"}


def stateful_modules(root: Path) -> set[str]:
    """Modules that rebind a name with `global`, or hold a mutable container under a lowercase name at module level."""
    out = set()
    for p in py_files(root, ("app", "core", "plugins")):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        if any(isinstance(n, ast.Global) for n in ast.walk(tree)):
            out.add(rel(root, p))
        for n in tree.body:
            if isinstance(n, ast.Assign):
                names, val = n.targets, n.value
            elif isinstance(n, ast.AnnAssign) and n.value is not None:
                names, val = [n.target], n.value
            else:
                continue
            ids = [t.id for t in names if isinstance(t, ast.Name)]
            call = isinstance(val, ast.Call) and getattr(val.func, "id", getattr(val.func, "attr", "")) in MAKERS
            if ids and (isinstance(val, MUTABLE) or call) and not all(i.isupper() or i == "__all__" for i in ids):
                out.add(rel(root, p))
    return out


def claim_mutable_state(root: Path) -> list[str]:
    item = _bullet(section2(root), "Module-level mutable state")
    listed = set(re.findall(r"`([a-z0-9_/]+\.py)`", item))
    real = stateful_modules(root)
    msgs = [f"{DOC} §2: {f} has mutable module-level state and is not in the list" for f in sorted(real - listed)]
    msgs += [f"{DOC} §2: {f} is in the mutable-state list, the code has none there" for f in sorted(listed - real)]
    return msgs


def claim_version_marks(root: Path) -> list[str]:
    ver = re.search(r'VERSION = "([\d.]+)"', (root / "app" / "__init__.py").read_text(encoding="utf-8")).group(1)

    def key(v):
        return tuple(int(x) for x in v.split("."))

    msgs = []
    docs = sorted((root / "docs").glob("*.md"))
    if not docs:
        return ["docs/ has no .md files"]
    for d in docs:
        head = "\n".join(d.read_text(encoding="utf-8").splitlines()[:12])
        m = re.search(r"\*(?:Checked against version|Сверено с версией) ([\d.]+)\.\*", head)
        if not m:
            msgs.append(f"docs/{d.name}: no mark '*Checked against version X.*' (§17)")
        elif key(m.group(1)) < key(ver):
            msgs.append(f"docs/{d.name}: checked against {m.group(1)}, the project is {ver} (§17)")
    return msgs


def hook_counts(root: Path) -> dict[str, int]:
    """How many functions the tree decorates with @hook("<point>") — in app, core, plugins, tools."""
    n: dict[str, int] = {}
    for p in py_files(root):
        for f in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            for d in getattr(f, "decorator_list", []):
                if (isinstance(d, ast.Call) and getattr(d.func, "id", getattr(d.func, "attr", "")) == "hook" and d.args
                        and isinstance(d.args[0], ast.Constant)):
                    n[d.args[0].value] = n.get(d.args[0].value, 0) + 1
    return n


def signal_counts(root: Path) -> tuple[int, int]:
    """Signal hooks: `@hook("signals")` and the sdk's `@signal` — (in core, in plugins)."""
    core = plug = 0
    for p in py_files(root):
        top = p.relative_to(root).parts[0]
        for f in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            for d in getattr(f, "decorator_list", []):
                c = d.func if isinstance(d, ast.Call) else d
                name = getattr(c, "id", getattr(c, "attr", ""))
                is_sig = name == "signal" or (name == "hook" and isinstance(d, ast.Call) and d.args
                                              and isinstance(d.args[0], ast.Constant) and d.args[0].value == "signals")
                if is_sig and top == "core":
                    core += 1
                elif is_sig and top == "plugins":
                    plug += 1
    return core, plug


def claim_hook_counts(root: Path) -> list[str]:
    text = (root / DOC).read_text(encoding="utf-8")
    real = hook_counts(root)
    msgs = []
    for pat, point, what in ((r"(\d+)† output filters", "outgoing", "output filters"),
                             (r"(\d+)† notes hooks", "notes", "notes hooks")):
        found = re.findall(pat, text)
        if not found:
            msgs.append(f"{DOC}: '<N>† {what}' is missing")
        msgs += [f"{DOC} says {m} {what}, the code has {real.get(point, 0)}" for m in found if int(m) != real.get(point, 0)]
    for pat, n, what in ((r"about (\d+)† filters", real.get("outgoing", 0), "filters"),):
        found = re.findall(pat, text)
        msgs += [f"{DOC}: '<N>† {what}' is missing"] if not found else []
        msgs += [f"{DOC} says about {m} {what}, the code has {n}" for m in found if int(m) != n]
    sig = signal_counts(root)
    m = re.search(r"(\d+)† signals hooks \((\d+)† in core, (\d+)† in plugins\)", text)
    if not m:
        msgs.append(f"{DOC}: 'N† signals hooks (N† in core, N† in plugins)' is missing")
    elif (int(m[1]), int(m[2]), int(m[3])) != (sig[0] + sig[1], sig[0], sig[1]):
        msgs.append(f"{DOC} says {m.groups()} signals hooks, the code has {(sig[0] + sig[1], sig[0], sig[1])}")
    m = re.search(r"There are (\d+)† `notes`/`system` hooks \((\d+)† and (\d+)†\)", text)
    want = (real.get("notes", 0) + real.get("system", 0), real.get("notes", 0), real.get("system", 0))
    if not m:
        msgs.append(f"{DOC}: 'There are N† `notes`/`system` hooks (N† and N†)' is missing")
    elif tuple(map(int, m.groups())) != want:
        msgs.append(f"{DOC} says {m.groups()} notes/system hooks, the code has {want}")
    return msgs


def claim_thought_fields(root: Path) -> list[str]:
    """§4: the number of thought fields is the length of `THOUGHT_KEYS` in app/turn2.py."""
    text = (root / DOC).read_text(encoding="utf-8")
    keys = None
    for n in ast.parse((root / "app" / "turn2.py").read_text(encoding="utf-8")).body:
        if isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "THOUGHT_KEYS" for t in n.targets):
            keys = len(n.value.elts)
    found = re.findall(r"returns (\d+)† fields \(`THOUGHT_KEYS`\)", text)
    if not found:
        return [f"{DOC}: 'returns N† fields (`THOUGHT_KEYS`)' is missing"]
    return [f"{DOC} says {m} thought fields, THOUGHT_KEYS has {keys}" for m in found if int(m) != keys]


def test_thought_field_count_matches_the_code():
    assert claim_thought_fields(ROOT) == []


def test_planted_thought_field_count_is_caught(tmp_path):
    tree = _tree_with_doc(tmp_path, lambda t: re.sub(r"returns \d+† fields", "returns 981† fields", t, 1))
    msgs = claim_thought_fields(tree)
    assert len(msgs) == 1 and "981" in msgs[0], msgs


def test_hook_counts_match_the_code():
    assert claim_hook_counts(ROOT) == []


def test_planted_signal_count_is_caught(tmp_path):
    tree = _tree_with_doc(tmp_path, lambda t: re.sub(r"\d+† signals hooks", "981† signals hooks", t, 1))
    msgs = claim_hook_counts(tree)
    assert len(msgs) == 1 and "981" in msgs[0], msgs


def test_planted_hook_count_is_caught(tmp_path):
    tree = _tree_with_doc(tmp_path, lambda t: re.sub(r"\d+† output filters", "981† output filters", t, 1))
    msgs = claim_hook_counts(tree)
    assert len(msgs) == 1 and "981" in msgs[0], msgs


def test_core_knows_six_plugins_by_name():
    assert claim_six_by_name(ROOT) == []


def test_chat_and_life_import_each_other_as_written():
    assert claim_chat_life(ROOT) == []


def test_size_list_matches_the_files():
    assert claim_sizes(ROOT) == []


def test_mutable_state_list_matches_the_modules():
    assert claim_mutable_state(ROOT) == []


def test_every_doc_has_a_current_version_mark():
    assert claim_version_marks(ROOT) == []


def test_daggers_stand_where_the_test_checks():
    sec = section2(ROOT)
    for needle in ("knows six†", "imports each way)", "Layer exceptions: ", "Loaders by name: ",
                   "Code run from a string or a file: "):
        assert needle in sec, needle
    assert "checked by `tests/test_docs.py`" in sec


def _tree_with_doc(tmp_path: Path, edit) -> Path:
    (tmp_path / "docs").mkdir()
    for top in TOP:
        for p in (ROOT / top).rglob("*.py"):
            dst = tmp_path / p.relative_to(ROOT)
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(p.read_text(encoding="utf-8"), encoding="utf-8")
    text = (ROOT / DOC).read_text(encoding="utf-8")
    new = edit(text)
    assert new != text, "the plant did not change the document"
    (tmp_path / DOC).write_text(new, encoding="utf-8")
    return tmp_path


def test_planted_number_mismatch_is_caught(tmp_path):
    tree = _tree_with_doc(tmp_path, lambda t: re.sub(r"\(\s*12† imports each way\)", "(981† imports each way)", t))
    msgs = claim_chat_life(tree)
    assert len(msgs) == 2 and "981" in msgs[0] and "§2" in msgs[0], msgs


def _strip_name(text: str) -> str:
    return text.replace('"yandere"', '"yandere_gone"').replace("'yandere'", "'yandere_gone'")


def test_planted_missing_name_in_a_listed_file_is_caught(tmp_path):
    tree = _tree_with_doc(tmp_path, lambda t: t + "\n")
    for rel_ in ("core/life/state.py", "core/chat/notes.py"):
        f = tree / rel_
        f.write_text(_strip_name(f.read_text(encoding="utf-8")), encoding="utf-8")
    msgs = claim_six_by_name(tree)
    assert any("yandere" in m for m in msgs) and any("core/chat/notes.py" in m for m in msgs), msgs


def test_planted_file_that_knows_a_name_but_is_not_listed_is_caught(tmp_path):
    tree = _tree_with_doc(tmp_path, lambda t: t + "\n")
    f = tree / "core" / "life" / "busy.py"
    f.write_text('X = "photogen"\n' + f.read_text(encoding="utf-8"), encoding="utf-8")
    msgs = claim_six_by_name(tree)
    assert len(msgs) == 1 and "core/life/busy.py" in msgs[0], msgs


def test_planted_size_mismatch_is_caught(tmp_path):
    tree = _tree_with_doc(tmp_path, lambda t: re.sub(r"`app/engine.py` \(\d+†", "`app/engine.py` (981†", t))
    msgs = claim_sizes(tree)
    assert len(msgs) == 1 and "app/engine.py" in msgs[0] and "981" in msgs[0], msgs


def test_planted_old_version_mark_is_caught(tmp_path):
    tree = _tree_with_doc(tmp_path, lambda t: re.sub(r"(Checked against version )[\d.]+\.\*", r"\g<1>0.0.1.*", t, 1))
    msgs = claim_version_marks(tree)
    assert len(msgs) == 1 and "architecture.md" in msgs[0] and "0.0.1" in msgs[0], msgs


def test_llm_reasoning_setting_is_gone():
    """`llm.reasoning` never reached the router (main.py built it without defaults): the key is removed, not described."""
    src = (ROOT / "app/llm/router.py").read_text(encoding="utf-8")
    assert 'defaults.get("reasoning")' not in src and "self.defaults" not in src, "router reads the reasoning setting"
    assert "llm.reasoning" not in src
    for f in [*(ROOT / "docs").glob("*.md"), ROOT / "settings.example.json", ROOT / "README.md"]:
        if f.exists():
            assert "llm.reasoning" not in f.read_text(encoding="utf-8"), f"{f.name} describes llm.reasoning"
    assert "reasoning" not in __import__("app.config", fromlist=["DEFAULTS"]).DEFAULTS["llm"]
