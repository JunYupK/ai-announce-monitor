from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.config import SourceConfig
from app.db import connect, init_schema
from app.models import RawItem

NOW = datetime(2026, 12, 4, 1, 0, tzinfo=timezone.utc)  # KST 2026-12-04 10:00


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "sub" / "t.db"))
    init_schema(c)
    yield c
    c.close()


@pytest.fixture
def raw_item():
    return RawItem(
        source="openai",
        company="OpenAI",
        title="Hello",
        url="https://openai.com/index/x",
        published_at=NOW,
        precision="time",
        excerpt="ex",
    )


@pytest.fixture
def src_openai():
    return SourceConfig("openai", "OpenAI", "rss", "https://openai.com/news/rss.xml", 300)


@pytest.fixture
def src_gemini():
    return SourceConfig("gemini", "Google", "rss", "https://blog.google/products/gemini/rss/", 300)


@pytest.fixture
def src_deepmind():
    return SourceConfig("deepmind", "Google", "rss", "https://deepmind.google/blog/rss.xml", 300)


@pytest.fixture
def src_anthropic():
    return SourceConfig("anthropic", "Anthropic", "anthropic", "https://www.anthropic.com/news", 300)


@pytest.fixture
def src_xai():
    return SourceConfig("xai", "xAI", "xai", "https://x.ai/news", 900)


def read_fixture(name: str) -> str:
    return (Path(__file__).parent / "fixtures" / name).read_text(encoding="utf-8")
