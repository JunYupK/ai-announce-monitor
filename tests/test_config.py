import pytest
from pydantic import ValidationError

from app.config import Settings, load_config


def test_load_config_has_five_sources_with_intervals():
    cfg = load_config("config.yaml")
    names = {s.name: s for s in cfg.sources}
    assert set(names) == {"openai", "gemini", "deepmind", "anthropic", "xai"}
    assert names["openai"].url == "https://openai.com/news/rss.xml"
    assert names["gemini"].url == "https://blog.google/products/gemini/rss/"
    assert names["deepmind"].url == "https://deepmind.google/blog/rss.xml"
    assert names["anthropic"].url == "https://www.anthropic.com/news"
    assert names["xai"].url == "https://x.ai/news"
    assert names["xai"].interval_sec == 900
    assert all(names[n].interval_sec == 300 for n in ["openai", "gemini", "deepmind", "anthropic"])
    assert names["gemini"].company == "Google" and names["deepmind"].company == "Google"
    assert "{summary_lines}" in cfg.ask_prompt and cfg.model == "claude-haiku-5-5"


def test_settings_defaults_and_required(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for k in ["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "ANTHROPIC_API_KEY"]:
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(ValidationError):
        Settings()
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "123")
    s = Settings()
    assert s.telegram_chat_id == 123
    assert s.anthropic_api_key is None
    assert s.db_path == "data/monitor.db" and s.config_path == "config.yaml"
