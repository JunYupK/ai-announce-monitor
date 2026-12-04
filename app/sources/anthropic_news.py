# 날짜 없거나 파싱 불가 시 감지 시각(now) + precision="time".
# 날짜 출처: 화면의 <time>(예: "Nov 20, 2026")만 사용 -> precision="date", 00:00 UTC.
# 조사 결과: sitemap.xml의 lastmod는 수정 시각이고, 내장 JSON(publishedOn)도 날짜뿐이라
# 정확한 게시 시각이 없다. 폴링당 HTTP 요청 1회 유지를 위해 sitemap은 조회하지 않는다.
import re
from datetime import datetime, timezone
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from app.config import SourceConfig
from app.models import RawItem

BASE_URL = "https://www.anthropic.com"
EXCERPT_MAX = 500
_ARTICLE_HREF = re.compile(r"^/news/[^/?#]+$")
_DATE_RE = re.compile(r"^([A-Za-z]{3})[a-z]*\.? (\d{1,2}), (\d{4})$")
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_WS_RE = re.compile(r"\s+")
_MAX_LEVELS = 8


def _clean(text: str) -> str:
    return _WS_RE.sub(" ", text).strip()


def _parse_date(text: str) -> datetime | None:
    m = _DATE_RE.match(_clean(text))
    if not m or m.group(1).lower() not in _MONTHS:
        return None
    try:
        return datetime(int(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2)),
                        tzinfo=timezone.utc)
    except ValueError:
        return None


def _card_date(link) -> datetime | None:
    """Date from a <time> inside the link, else the nearest ancestor with exactly one."""
    own = link.css_first("time")
    if own is not None:
        return _parse_date(own.text())
    node = link
    for _ in range(_MAX_LEVELS):
        node = node.parent
        if node is None:
            return None
        times = node.css("time")
        if times:
            return _parse_date(times[0].text()) if len(times) == 1 else None
    return None


def parse_anthropic_news(html: str, source: SourceConfig, now: datetime) -> list[RawItem]:
    tree = LexborHTMLParser(html)
    links = [a for a in tree.css("a[href^='/news/']")
             if _ARTICLE_HREF.match(a.attributes.get("href") or "")]
    excerpts: dict[str, str] = {}
    for a in links:  # description lives in a sibling link of the same card
        p = a.css_first("p")
        if p is not None:
            excerpts.setdefault(a.attributes["href"], _clean(p.text())[:EXCERPT_MAX])
    items: list[RawItem] = []
    seen: set[str] = set()
    for a in links:
        href = a.attributes["href"]
        heading = a.css_first("h1, h2, h3, h4")  # category/nav links carry no heading
        if heading is None or href in seen:
            continue
        title = _clean(heading.text())
        published = _card_date(a)
        if not title:
            continue
        precision = "date"
        if published is None:  # 날짜 없음/파싱 불가: 감지 시각 사용
            published, precision = now, "time"
        seen.add(href)
        items.append(RawItem(
            source=source.name,
            company=source.company,
            title=title,
            url=urljoin(BASE_URL, href),
            published_at=published,
            precision=precision,
            excerpt=excerpts.get(href, ""),
        ))
    return items
