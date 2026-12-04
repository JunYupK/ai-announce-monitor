from datetime import datetime

import httpx

from app.config import SourceConfig
from app.models import RawItem
from app.sources.http import fetch_text
from app.sources.rss import parse_rss


async def collect(
    source: SourceConfig, client: httpx.AsyncClient, now: datetime
) -> list[RawItem]:
    if source.kind == "rss":
        return parse_rss(await fetch_text(client, source.url), source, now)
    raise NotImplementedError(f"source kind not implemented: {source.kind}")
