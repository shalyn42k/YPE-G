"""tools.builder CLI: only commands whose module is present are offered."""
from __future__ import annotations

from tools.builder import __main__ as cli


def test_builder_commands_hide_missing_owner_tools(monkeypatch):
    real = cli.importlib.util.find_spec
    monkeypatch.setattr(cli.importlib.util, "find_spec", lambda name: None if name.endswith(".ab") else real(name))
    cmds = cli.commands()
    assert "ab" not in cmds
    assert {"check", "build", "replay", "sim", "manner"} <= set(cmds)


def test_builder_commands_keep_public_ones_without_lookup(monkeypatch):
    monkeypatch.setattr(cli.importlib.util, "find_spec", lambda name: None)
    assert set(cli.commands()) == set(cli.COMMANDS) - cli.OWN_MODULE
