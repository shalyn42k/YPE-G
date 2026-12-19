"""Первый запуск: понятные остановки и подсказки вместо тишины и трейсбеков."""
import logging
import os

import pytest

from app.channels.strangers import note_stranger
from app.config import Config
from app.llm.router import LLM
from app.main import check_keys, check_state, open_db


# --- ключ модели ---------------------------------------------------------------------------

def test_missing_key(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    llm = LLM({"my": {"type": "openai", "base_url": "http://x", "api_key": "k"}}, {})
    assert llm.missing_key("openrouter:deepseek/x") == "OPENROUTER_API_KEY"
    assert llm.missing_key("ollama:qwen3:8b") is None          # локальная — ключ не нужен
    assert llm.missing_key("my:model") is None                  # ключ прямо в конфиге
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk")
    assert llm.missing_key("openrouter:deepseek/x") is None


def test_check_keys_stops_without_any_key(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    cfg = Config({})
    with pytest.raises(SystemExit, match="OPENROUTER_API_KEY"):
        check_keys(cfg, LLM(cfg.get("providers"), cfg.get("models")))


def test_check_state_warns_when_state_is_the_persona_folder(tmp_path, caplog):
    """paths.state = папка персоны: запись бота (память, медиа) идёт в файлы персоны, папка не только для чтения."""
    (tmp_path / "p").mkdir()
    same = Config({"persona": {"dir": str(tmp_path / "p")}, "paths": {"state": str(tmp_path / "p") + "/"}})
    apart = Config({"persona": {"dir": str(tmp_path / "p")}, "paths": {"state": str(tmp_path / "s")}})
    with caplog.at_level("WARNING", logger="main"):
        check_state(apart)
        assert caplog.text == ""
        check_state(same)
    assert "paths.state" in caplog.text


def test_check_keys_warns_for_fallback_only(monkeypatch, caplog):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    cfg = Config({"models": {"fallback": ["deepseek:deepseek-chat"]}})
    with caplog.at_level("WARNING", logger="main"):
        check_keys(cfg, LLM(cfg.get("providers"), cfg.get("models")))
    assert "DEEPSEEK_API_KEY" in caplog.text


# --- папка данных --------------------------------------------------------------------------

@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root пишет куда угодно")
def test_open_db_no_permission(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    data.chmod(0o500)
    try:
        with pytest.raises(SystemExit, match="mkdir data"):
            open_db(data / "anya" / "ypeg.db")
    finally:
        data.chmod(0o700)


# --- незнакомцы ----------------------------------------------------------------------------

class Cfg:
    def __init__(self, owner):
        self.owner_id = owner


def test_note_stranger_once_and_hint_without_owner(caplog):
    seen: set[int] = set()
    with caplog.at_level("INFO", logger="channel"):
        note_stranger(Cfg(0), seen, 777)
        note_stranger(Cfg(0), seen, 777)
    lines = [r for r in caplog.records if "777" in r.getMessage()]
    assert len(lines) == 1 and lines[0].levelno == logging.WARNING and "owner.id" in lines[0].getMessage()


# --- вход юзербота -------------------------------------------------------------------------

def test_tg_login_creds(monkeypatch):
    from tools.tg_login import api_creds
    monkeypatch.delenv("TG_API_ID", raising=False)
    monkeypatch.delenv("TG_API_HASH", raising=False)
    with pytest.raises(SystemExit, match="my.telegram.org"):
        api_creds()
    monkeypatch.setenv("TG_API_ID", "abc")
    monkeypatch.setenv("TG_API_HASH", "h")
    with pytest.raises(SystemExit, match="числом"):
        api_creds()
    monkeypatch.setenv("TG_API_ID", " 123 ")
    assert api_creds() == (123, "h")
