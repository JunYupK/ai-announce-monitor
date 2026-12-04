# x.ai/news: 정적 HTTP를 먼저 시도하고, 실패하거나 링크가 없으면 Playwright 렌더링으로 대체한다.
# 주의: 개발 환경에서 x.ai는 정적/브라우저 모두 Cloudflare 차단 페이지만 반환해
# 실제 마크업을 확인하지 못했다. 파서는 일반적인 카드 구조(/news/<slug> 링크 + 제목 + 날짜 텍스트)를
# 가정하므로 서버에서 실제 페이지로 검증해야 한다.
import asyncio
import re
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

import httpx
from playwright.async_api import async_playwright
from selectolax.lexbor import LexborHTMLParser

from app.config import SourceConfig
from app.models import RawItem
from app.sources.http import fetch_text

BASE_URL = "https://x.ai"
BROWSER_TIMEOUT_SEC = 30
EXCERPT_MAX = 500
_HOSTS = {"x.ai", "www.x.ai"}
_ARTICLE_PATH = re.compile(r"^/news/[^/?#]+/?$")
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_TEXT_DATE = re.compile(r"\b([A-Za-z]{3})[a-z]*\.? (\d{1,2}), (\d{4})\b")
_ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_WS_RE = re.compile(r"\s+")
_MAX_LEVELS = 8


def _clean(text: str) -> str:
    return _WS_RE.sub(" ", text).strip()


def _dates_in(text: str) -> list[datetime]:
    found: list[datetime] = []
    for m in _TEXT_DATE.finditer(text):
        mon = _MONTHS.get(m.group(1).lower())
        if mon:
            try:
                found.append(datetime(int(m.group(3)), mon, int(m.group(2)), tzinfo=timezone.utc))
            except ValueError:
                pass
    for m in _ISO_DATE.finditer(text):
        try:
            found.append(datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                                  tzinfo=timezone.utc))
        except ValueError:
            pass
    return found


def _node_dates(node) -> list[datetime]:
    """<time datetime> 속성과 텍스트의 날짜 패턴을 모두 모은다."""
    out = _dates_in(node.text(separator=" "))
    for t in node.css("time[datetime]"):
        out.extend(_dates_in(t.attributes.get("datetime") or ""))
    return out


def _card_date(link) -> datetime | None:
    """링크 안, 아니면 날짜가 정확히 하나만 있는 가장 가까운 조상에서 날짜를 읽는다."""
    own = _node_dates(link)
    if own:
        return own[0]
    node = link
    for _ in range(_MAX_LEVELS):
        node = node.parent
        if node is None:
            return None
        dates = _node_dates(node)
        if dates:
            return dates[0] if len(set(dates)) == 1 else None
    return None


def _article_url(href: str) -> str | None:
    parsed = urlparse(urljoin(BASE_URL + "/", href))
    if parsed.scheme not in ("http", "https") or parsed.netloc.lower() not in _HOSTS:
        return None
    if not _ARTICLE_PATH.match(parsed.path):
        return None
    return f"https://x.ai{parsed.path}"


def parse_xai_news(html: str, source: SourceConfig, now: datetime) -> list[RawItem]:
    tree = LexborHTMLParser(html)
    items: list[RawItem] = []
    seen: set[str] = set()
    for a in tree.css("a[href]"):
        url = _article_url(a.attributes.get("href") or "")
        if url is None or url in seen:
            continue
        heading = a.css_first("h1, h2, h3, h4, h5")
        title = _clean((heading or a).text())
        if not title:
            continue
        published = _card_date(a)
        if heading is None and published is None:
            continue  # 제목 태그도 날짜도 없는 링크는 네비게이션으로 간주
        precision = "date"
        if published is None:  # 날짜 없음/파싱 불가: 감지 시각 사용
            published, precision = now, "time"
        p = a.css_first("p")
        seen.add(url)
        items.append(RawItem(
            source=source.name,
            company=source.company,
            title=title,
            url=url,
            published_at=published,
            precision=precision,
            excerpt=_clean(p.text())[:EXCERPT_MAX] if p is not None else "",
        ))
    return items


async def render_with_browser(url: str, timeout_sec: int) -> str:
    async def _run() -> str:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                page = await browser.new_page()
                await page.goto(url, wait_until="networkidle", timeout=timeout_sec * 1000)
                return await page.content()
            finally:
                await browser.close()

    return await asyncio.wait_for(_run(), timeout=timeout_sec + 5)


class SourceBlockedError(RuntimeError):
    """브라우저로도 차단/챌린지 페이지(Cloudflare 등)만 받은 경우."""


_BLOCK_MARKERS = ("attention required", "just a moment", "cf-challenge", "cf-browser-verification")


def _looks_blocked(html: str) -> bool:
    low = html.lower()
    return any(m in low for m in _BLOCK_MARKERS)


def _usable(items: list[RawItem]) -> bool:
    return any(i.url for i in items)


async def collect_xai(
    source: SourceConfig, client: httpx.AsyncClient, now: datetime
) -> list[RawItem]:
    items: list[RawItem] = []
    try:
        items = parse_xai_news(await fetch_text(client, source.url), source, now)
    except httpx.HTTPError:
        pass  # 403 등: 브라우저로 대체
    if _usable(items):
        return items
    html = await render_with_browser(source.url, BROWSER_TIMEOUT_SEC)
    items = parse_xai_news(html, source, now)
    if not items and _looks_blocked(html):
        raise SourceBlockedError(f"{source.name}: blocked by challenge page")
    return items
