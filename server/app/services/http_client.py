import httpx

from ..config import settings

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
}


def make_client(*, use_proxy: bool = False, timeout: float = 12.0) -> httpx.AsyncClient:
    proxy = settings.proxy_url if (use_proxy and settings.proxy_url) else None
    return httpx.AsyncClient(
        headers=DEFAULT_HEADERS,
        proxy=proxy,
        timeout=timeout,
        follow_redirects=True,
    )
