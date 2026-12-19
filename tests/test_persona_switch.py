"""Плагин persona_switch: смена персоны из пульта с перезапуском; память персон не смешивается."""
import json
import sys
from types import SimpleNamespace

import pytest

from app import lifecycle
from app.config import Config
from tests.test_skills import OWNER, make, octx


def setup(tmp_path, monkeypatch, settings=None, home="anya"):
    monkeypatch.delenv("PERSONA", raising=False)
    monkeypatch.setenv("YPEG_ENV", str(tmp_path / "no.env"))
    roots = tmp_path / "personas"
    for pid, name in (("anya", "Аня"), ("max", "Макс")):
        (roots / pid).mkdir(parents=True)
        (roots / pid / "persona.json").write_text(json.dumps({"name": name}))
    s = {"persona": home, "owner": {"id": OWNER}, "telegram": {"mode": "bot"},
         "paths": {"data": str(tmp_path / "data")}, "personas": {"paths": [str(roots)]}}
    for k, v in (settings or {}).items():
        s.setdefault(k, {}).update(v) if isinstance(v, dict) else s.__setitem__(k, v)
    p = tmp_path / "settings.json"
    p.write_text(json.dumps(s))
    return p


def plugin():
    return sys.modules["ypeg_plugins.persona_switch.persona_switch"]


def test_argv_for():
    assert lifecycle.argv_for(["--console", "--persona", "anya", "-v"], "max") == ["--console", "-v", "--persona", "max"]
    assert lifecycle.argv_for(["--persona=anya"], None) == []


def test_own_paths_ok(tmp_path, monkeypatch):
    p = setup(tmp_path, monkeypatch)
    make(tmp_path, extra={"plugins": {"enabled": ["persona_switch"]}})    # грузит плагин
    ctx = SimpleNamespace(cfg=Config.load(str(p)))
    cfg, problems, notes = plugin().check(ctx, "max")
    assert problems == [] and cfg.get("persona.name") == "Макс"
    assert cfg.get("paths.db") != ctx.cfg.get("paths.db") and "max" in cfg.get("paths.db")
    assert any("own database" in n for n in notes)


@pytest.mark.parametrize("key", ["db", "state"])
def test_shared_paths_block(tmp_path, monkeypatch, key):
    p = setup(tmp_path, monkeypatch, {"paths": {key: str(tmp_path / "shared")}})
    make(tmp_path, extra={"plugins": {"enabled": ["persona_switch"]}})
    ctx = SimpleNamespace(cfg=Config.load(str(p)))
    _, problems, _ = plugin().check(ctx, "max")
    assert any(f"paths.{key}" in x for x in problems)


def test_userbot_needs_session(tmp_path, monkeypatch):
    p = setup(tmp_path, monkeypatch, {"telegram": {"mode": "userbot"}})
    make(tmp_path, extra={"plugins": {"enabled": ["persona_switch"]}})
    ctx = SimpleNamespace(cfg=Config.load(str(p)))
    _, problems, _ = plugin().check(ctx, "max")
    assert any("tg_login" in x for x in problems)
    sess = tmp_path / "data" / "max" / "telegram.session"
    sess.parent.mkdir(parents=True)
    sess.write_text("x")
    assert plugin().check(ctx, "max")[1] == []


def test_unknown_persona(tmp_path, monkeypatch):
    p = setup(tmp_path, monkeypatch)
    make(tmp_path, extra={"plugins": {"enabled": ["persona_switch"]}})
    cfg, problems, _ = plugin().check(SimpleNamespace(cfg=Config.load(str(p))), "нет")
    assert cfg is None and "не найдена" in problems[0]


async def test_panel_flow(tmp_path, monkeypatch):
    p = setup(tmp_path, monkeypatch)
    eng, _ = make(tmp_path, extra={"plugins": {"enabled": ["persona_switch"]}})
    real = Config.load(str(p))
    eng.cfg.data.update({k: real.data[k] for k in ("persona", "paths", "personas", "telegram")})
    eng.cfg.path = p
    from core.debug import panel as P
    c = octx(eng)
    _, kb = P.scr_persona(c)                                     # смена персоны — на экране «Персонаж»
    assert any(b["callback_data"] == "ps:list" for row in kb for b in row)
    (text, kb), _ = P.act(c, "ps:list")
    assert "home 🏠: <b>anya</b>" in text and any(b["callback_data"] == "ps:pick:max" for row in kb for b in row)
    asked = []
    monkeypatch.setattr(plugin(), "request_restart", lambda pid=None: asked.append(pid))
    (text, kb), note = P.act(c, "ps:pick:max")
    assert "Макс" in text and any(b["callback_data"] == "ps:go:max" for row in kb for b in row)
    _, note = P.act(c, "ps:go:max")
    assert asked == ["max"] and "Restarting" in note
    mx = Config.load(str(p), persona="max")                     # теперь мы — max, вернуться домой = без --persona
    eng.cfg.data.update({k: mx.data[k] for k in ("persona", "paths", "telegram")})
    P.act(c, "ps:go:anya")
    assert asked == ["max", None]
    _, note = P.act(c, "ps:go:max")
    assert note == "Already active" and len(asked) == 2


async def test_menu_hidden_when_plugin_off(tmp_path):
    eng, _ = make(tmp_path)
    from core.debug import panel as P
    _, kb = P.scr_persona(octx(eng))
    assert not any(b["callback_data"].startswith("ps:") for row in kb for b in row)
