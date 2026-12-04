from datetime import datetime, timezone

import pytest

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
