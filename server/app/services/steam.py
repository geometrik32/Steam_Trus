import re
from typing import Any

from .http_client import make_client


def _clean_title(s: str) -> str:
    return re.sub(r"[^a-z0-9а-яё]+", " ", s.lower()).strip()


def pick_best_steam_match(query: str, items: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not items:
        return None
    target = _clean_title(query)
    for it in items:
        if _clean_title(it.get("name", "")) == target:
            return it
    target_tokens = set(target.split())
    best = min(
        items,
        key=lambda it: (
            0 if target_tokens.issubset(set(_clean_title(it.get("name", "")).split())) else 1,
            abs(len(_clean_title(it.get("name", ""))) - len(target)),
        ),
    )
    return best


async def get_steam_app_kz(appid: int) -> dict[str, Any] | None:
    url = f"https://store.steampowered.com/api/appdetails?appids={appid}&cc=kz&l=russian"
    async with make_client(use_proxy=True, timeout=12.0) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        payload = resp.json()

    entry = payload.get(str(appid))
    if not entry or not entry.get("success"):
        return None

    data = entry["data"]
    po = data.get("price_overview") or {}
    is_free = bool(data.get("is_free", False))

    final_kzt = (po.get("final") / 100.0) if po.get("final") is not None else None
    initial_kzt = (po.get("initial") / 100.0) if po.get("initial") is not None else None

    return {
        "appid": appid,
        "name": data.get("name", f"App {appid}"),
        "header_image": data.get("header_image", ""),
        "is_free": is_free,
        "currency": po.get("currency", "KZT"),
        "final_kzt": final_kzt,
        "initial_kzt": initial_kzt,
        "discount_percent": int(po.get("discount_percent", 0)),
        "final_formatted": po.get("final_formatted") or ("Бесплатно" if is_free else "Нет цены"),
        "has_russian_audio": bool(
            re.search(r"(?:русский|russian)\s*<strong>\*</strong>", data.get("supported_languages") or "", re.I)
        ),
        "store_url": f"https://store.steampowered.com/app/{appid}/",
        "steamdb_url": f"https://steamdb.info/app/{appid}/",
    }


def parse_russian_language_support(supported_languages: str) -> tuple[bool, bool]:
    """Return (has_ru_audio, has_ru_text) from Steam appdetails supported_languages HTML."""
    if not supported_languages:
        return False, False
    has_audio = bool(
        re.search(r"(?:русский|russian)\s*(?:<[^>]+>)*\*", supported_languages, re.IGNORECASE)
    )
    has_text = bool(re.search(r"(?:русский|russian)\b", supported_languages, re.IGNORECASE))
    return has_audio, has_text or has_audio


async def fetch_steam_app_languages(
    appid: int, client: Any | None = None
) -> tuple[bool, bool, str] | None:
    """Fetch Russian audio/text support from Steam appdetails.

    Returns (has_ru_audio, has_ru_text, status) or None on transient/rate-limit error.
    """
    url = f"https://store.steampowered.com/api/appdetails?appids={appid}&cc=kz&l=russian"
    try:
        if client is not None:
            resp = await client.get(url)
        else:
            async with make_client(use_proxy=True, timeout=12.0) as tmp_client:
                resp = await tmp_client.get(url)
        if resp.status_code == 429 or resp.status_code >= 500:
            return None
        resp.raise_for_status()
        payload = resp.json()
    except Exception:
        return None

    entry = payload.get(str(appid))
    if not entry:
        return None
    if not entry.get("success"):
        return False, False, "unavailable"

    data = entry.get("data") or {}
    supported = data.get("supported_languages") or ""
    has_audio, has_text = parse_russian_language_support(supported)
    return has_audio, has_text, "ok"


async def search_steam_games(query: str, limit: int = 8) -> list[dict[str, Any]]:
    url = "https://store.steampowered.com/api/storesearch/"
    params = {"term": query, "cc": "kz", "l": "russian"}
    async with make_client(use_proxy=True, timeout=10.0) as client:
        resp = await client.get(url, params=params)
        resp.raise_for_status()
        data = resp.json()

    results = []
    for item in (data.get("items") or [])[:limit]:
        price = item.get("price") or {}
        final_kzt = (price.get("final") / 100.0) if price.get("final") is not None else None
        results.append(
            {
                "appid": int(item["id"]),
                "name": item.get("name", ""),
                "tiny_image": item.get("tiny_image", ""),
                "final_kzt": final_kzt,
                "currency": price.get("currency", "KZT"),
            }
        )
    return results
