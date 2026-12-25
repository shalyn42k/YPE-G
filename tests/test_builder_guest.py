"""builder check knows about guest/ — what other people read (docs/setup.md, «guest/»). Persona text is invented."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from app.channels.base import Incoming
from app.llm.base import ChatResult
from tests.test_personas import MAX, make_max
from tools.builder.check import check

GUEST = 200
OWNER_FILES = ("USER.md", "MEMORY.md", "факты/мы.md")
SECRET = "в пятницу мы красили старую лодку вдвоём"


def _w(root: Path, rel: str, text: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _guest_lines(folder) -> list[str]:
    return [x for x in check(str(folder)) if "guest/" in x]


def test_check_warns_without_guest_soul(tmp_path):
    got = _guest_lines(tmp_path)
    assert len(got) == 1 and "guest/SOUL.md" in got[0] and "docs/setup.md" in got[0]
    assert all(w in got[0] for w in ("name", "age", "city", "vibe"))


def test_check_is_silent_on_a_clean_guest(tmp_path):
    _w(tmp_path, "реплики.md", f"- он: ну что → я: {SECRET}\n")
    _w(tmp_path, "guest/SOUL.md", "Ты Аня. Пишешь коротко.\n")
    _w(tmp_path, "guest/реплики.md", "- они: как дела → я: норм\n")
    _w(tmp_path, "guest/правила/a.md", "---\nwhen: always\n---\nв пятницу мы красили забор\n")   # 4 words in a row: allowed
    _w(tmp_path, "guest/факты/a.md", "---\nkeys: [лодка]\n---\nу тебя есть лодка\n")
    assert _guest_lines(tmp_path) == []


def test_check_warns_on_lines_of_the_owners_files_without_quoting(tmp_path):
    for i, src in enumerate(("USER.md", "MEMORY.md", "факты/мы.md", "правила/отношения.md", "реплики.md")):
        _w(tmp_path, src, f"- источник {i} хранит эти самые пять разных слов\n")
    _w(tmp_path, "реплики.md", f"- он: ну что → я: {SECRET.replace('вдвоём', 'вдвоем')}\n")
    _w(tmp_path, "guest/SOUL.md", "Ты Аня.\n")
    _w(tmp_path, "guest/реплики.md", f"- они: а ты → я: {SECRET.upper()}\n- они: и → я: {SECRET}\n- они: ну → я: ага\n")
    for i in range(4):
        _w(tmp_path, f"guest/факты/f{i}.md", f"---\nkeys: [лодка]\n---\nИсточник {i} хранит: эти самые пять\n")
    got = _guest_lines(tmp_path)
    assert any(x.startswith("⚠️ guest/реплики.md: 2 line(s)") and "реплики.md" in x for x in got)
    for i, src in enumerate(("USER.md", "MEMORY.md", "факты/мы.md", "правила/отношения.md")):
        assert any(f"guest/факты/f{i}.md: 1 line(s)" in x and src in x for x in got), src
    assert not any(w in x.lower() for x in got for w in ("лодку", "красили", "хранит"))


def test_check_does_not_join_lines_to_find_a_repeat(tmp_path):
    _w(tmp_path, "MEMORY.md", "в пятницу мы\nкрасили старую лодку\n")
    _w(tmp_path, "guest/SOUL.md", "в пятницу мы красили старую лодку\n")
    assert _guest_lines(tmp_path) == []


def test_check_applies_the_same_rules_inside_guest(tmp_path):
    _w(tmp_path, "guest/SOUL.md", "Ты Аня.\n")
    _w(tmp_path, "guest/факты/bad.md", "---\nkeys: [ел]\n---\nфакт\n")
    _w(tmp_path, "guest/факты/nokeys.md", "факт\n")
    _w(tmp_path, "guest/факты/long.md", "---\nkeys: [лодка]\n---\n" + "а" * 1900)
    _w(tmp_path, "guest/правила/nowhen.md", "правило\n")
    got = "\n".join(_guest_lines(tmp_path))
    for need in ("guest/факты/bad.md: keys too short", "guest/факты/nokeys.md: no keys", "guest/факты/long.md",
                 "guest/правила/nowhen.md: no when"):
        assert need in got, need


@pytest.mark.parametrize("name", ["max", "mai"])
def test_examples_pass_the_guest_check(name):
    assert (MAX.parent / name / "guest" / "SOUL.md").is_file() and _guest_lines(MAX.parent / name) == []


def _panel(tmp_path, monkeypatch, state):
    """A new persona is built in the panel over an old one that has guest/."""
    from core.debug import panel_build as PB
    old, new = tmp_path / "old", tmp_path / "work" / "persona"
    _w(old, "SOUL.md", "старая\n")
    _w(old, "guest/SOUL.md", "старая для всех\n")
    _w(new, "SOUL.md", "новая\n")
    data = {"persona.dir": str(old), "persona.id": "p", "paths.data": str(tmp_path / "data"), "paths.state": str(state or old)}
    cfg = type("C", (), {"get": lambda self, k, d=None: data.get(k, d), "set": lambda self, k, v, save=True: data.update({k: v})})()
    ctx = type("X", (), {"cfg": cfg, "persona": type("P", (), {})(), "db": type("D", (), {"event": lambda self, *a, **kw: None})()})()
    monkeypatch.setattr(PB, "st", lambda c: {"persona": str(new), "dir": str(tmp_path / "work")})
    return PB.apply(ctx), old, tmp_path / "data" / "personas" / "p"


def test_panel_build_does_not_carry_the_old_guest(tmp_path, monkeypatch):
    out, old, dst = _panel(tmp_path, monkeypatch, tmp_path / "state")
    assert (dst / "SOUL.md").read_text(encoding="utf-8") == "новая\n" and not (dst / "guest").exists()
    assert "no guest/ for the new persona" in out and (old / "guest" / "SOUL.md").is_file()


def test_panel_build_in_place_warns_about_the_old_guest(tmp_path, monkeypatch):
    out, old, _ = _panel(tmp_path, monkeypatch, None)
    assert "previous character" in out and str(old / "guest") in out
    assert (old / "guest" / "SOUL.md").read_text(encoding="utf-8") == "старая для всех\n"      # the owner's file: not removed silently


async def test_guest_turn_reads_max_guest_folder_only(tmp_path):
    eng = make_max(tmp_path, [ChatResult("норм", [], "x:y") for _ in range(10)])
    eng.cfg.data["people"] = {"guests": {str(GUEST): {"name": "Петя"}}}
    await eng.reply([Incoming(chat_id=GUEST, sender_id=GUEST, msg_id=1,
                              text="привет, мы друзья? как работа в мастерской")])
    assert eng.llm.reqs
    asked = "\n".join(r.system + "\n" + "\n".join(str(m.get("content")) for m in r.messages) for r in eng.llm.reqs)
    soul = (MAX / "guest" / "SOUL.md").read_text(encoding="utf-8").strip()
    assert soul in asked
    for rel in OWNER_FILES:
        for line in (MAX / rel).read_text(encoding="utf-8").splitlines():
            if line.strip() not in ("", "---"):
                assert line.strip() not in asked, f"{rel}: {line}"


def test_build_says_to_make_guest_and_does_not_make_it(tmp_path, monkeypatch, capsys):
    from app import config
    from app.llm import router
    from tools.builder import __main__ as cli
    from tools.builder import build

    class Fake:
        calls = tokens = 0

        def __init__(self, *a, **kw):
            pass

        async def run(self, *a, **kw):
            return {"stats": {}, "chunks": 1, "raw_facts": 0}

    cfg = type("C", (), {"get": lambda self, *a: {}})()
    monkeypatch.setattr(config.Config, "load", classmethod(lambda cls, *a, **kw: cfg))
    monkeypatch.setattr(router, "LLM", lambda *a: None)
    monkeypatch.setattr(build, "Builder", Fake)
    monkeypatch.setattr(build, "write_persona", lambda res, out: out.mkdir(parents=True, exist_ok=True) or out)
    monkeypatch.setattr(cli, "merged", lambda *a: [])
    monkeypatch.setattr(cli, "config_hints", lambda s: {})
    monkeypatch.setattr(sys, "argv", ["b", "build", "x", "--who", "Аня", "--out", str(tmp_path / "p")])
    cli.main()
    said = [x for x in capsys.readouterr().out.splitlines() if "guest/" in x]
    assert len(said) == 1 and "docs/setup.md" in said[0]
    assert not (tmp_path / "p" / "guest").exists()
