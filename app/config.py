from dataclasses import dataclass
from typing import Literal

import yaml
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    anthropic_api_key: str | None = None
    telegram_bot_token: str
    telegram_chat_id: int
    base_url: str = "https://ai.flight-friend.com"
    db_path: str = "data/monitor.db"
    config_path: str = "config.yaml"


@dataclass
class SourceConfig:
    name: str
    company: str
    kind: Literal["rss", "anthropic", "xai"]
    url: str
    interval_sec: int


@dataclass
class AppConfig:
    sources: list[SourceConfig]
    ask_prompt: str
    model: str = "claude-haiku-5-5"
    price_in_per_mtok: float = 0.10
    price_out_per_mtok: float = 0.50
    monthly_budget_usd: float = 2.0
    article_max_chars: int = 20000
    freshness_days: int = 3
    burst_threshold: int = 8
    backfill_days: int = 10
    summary_max_attempts: int = 5
    notify_retry_hours: int = 24
    jitter_sec: int = 30
    http_timeout_sec: int = 20


def load_config(path: str) -> AppConfig:
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    sources = [SourceConfig(**s) for s in raw.pop("sources")]
    return AppConfig(sources=sources, **raw)
