import re
from urllib.parse import urlsplit


def normalize_url(url: str) -> str:
    """Reduce a URL to host+path so the same article keeps one identity across polls."""
    url = url.strip()
    parts = urlsplit(url if "://" in url else "//" + url)
    host = parts.netloc.lower()
    if host.startswith("www."):
        host = host[len("www."):]
    return host + parts.path.rstrip("/")


def normalize_title(title: str) -> str:
    """Slugify a title. Unicode letters are kept so non-Latin titles do not collide."""
    return re.sub(r"[\W_]+", "-", title.lower()).strip("-")


def make_url_key(source: str, url: str | None, title: str) -> str:
    if url:
        return f"{source}:{normalize_url(url)}"
    return f"{source}:title:{normalize_title(title)}"
