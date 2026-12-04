import httpx

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def make_client(timeout_sec: int) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=timeout_sec,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT},
    )


_BLOCK_MARKERS = ("attention required", "just a moment", "cf-challenge", "cf-browser-verification")


def looks_blocked(html: str) -> bool:
    """Cloudflare 등의 차단/챌린지 페이지처럼 보이는지."""
    low = html.lower()
    return any(m in low for m in _BLOCK_MARKERS)


async def fetch_text(client: httpx.AsyncClient, url: str) -> str:
    resp = await client.get(url)
    resp.raise_for_status()
    return resp.text
