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


@pytest.fixture
def cfg():
    from app.config import load_config

    return load_config(str(Path(__file__).parent.parent / "config.yaml"))


@pytest.fixture
def post_factory():
    from app.models import Post

    def make(**overrides):
        base = dict(
            id=1,
            source="anthropic",
            company="Anthropic",
            url="https://www.anthropic.com/news/x",
            url_key="anthropic.com/news/x",
            title="Some title",
            title_ko="어떤 제목",
            summary=["첫째 줄", "둘째 줄", "셋째 줄"],
            published_at=datetime(2026, 12, 2, 8, 0, tzinfo=timezone.utc),  # KST 12/2 17:00
            precision="date",
            detected_at=NOW,
            summary_status="done",
            summary_attempts=1,
            notify_state="pending",
            notified_at=None,
            telegram_message_id=None,
            excerpt="",
        )
        base.update(overrides)
        return Post(**base)

    return make


@pytest.fixture
def post_pqc(post_factory):
    return post_factory(
        id=7,
        title="Joint statement on transition to post-quantum cryptography",
        title_ko="양자내성암호(PQC) 전환 공동성명",
        summary=["빅테크 8곳 공동 서명", "NIST PQC 알고리즘 채택 지지", "구체적 시한은 없음"],
        url="https://www.anthropic.com/news/joint-statement-post-quantum-cryptography",
        published_at=datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc),
        precision="date",
    )


@pytest.fixture
def post_no_summary(post_factory):
    return post_factory(id=8, title_ko=None, summary=None, summary_status="pending")
