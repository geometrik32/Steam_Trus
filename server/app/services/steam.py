import json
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


async def resolve_steam_header_image(
    appid: int, client: Any | None = None, *, skip_head: bool = False
) -> str:
    """Return a working Steam header image URL, falling back to appdetails for hashed assets."""
    if appid <= 0:
        return ""
    default_cover = f"https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/{appid}/header.jpg"
    if not skip_head:
        try:
            if client is not None:
                head_resp = await client.head(default_cover, follow_redirects=True)
            else:
                async with make_client(use_proxy=True, timeout=8.0) as tmp_client:
                    head_resp = await tmp_client.head(default_cover, follow_redirects=True)
            if head_resp.status_code == 200:
                return default_cover
        except Exception:
            pass

    try:
        details = await get_steam_app_kz(appid)
        if details and details.get("header_image"):
            return str(details["header_image"])
    except Exception:
        pass
    return ""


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


async def fetch_steam_app_languages_batch(
    appids: list[int],
) -> dict[int, tuple[bool, bool, str]]:
    """Batch-fetch official Russian audio/text support via Steam IStoreBrowseService/GetItems (100 per call)."""
    results: dict[int, tuple[bool, bool, str]] = {}
    if not appids:
        return results

    url = "https://api.steampowered.com/IStoreBrowseService/GetItems/v1/"
    async with make_client(use_proxy=True, timeout=15.0) as client:
        for i in range(0, len(appids), 100):
            chunk = appids[i : i + 100]
            payload = {
                "ids": [{"appid": int(a)} for a in chunk],
                "context": {"language": "russian", "country_code": "KZ"},
                "data_request": {"include_supported_languages": True},
            }
            try:
                resp = await client.get(url, params={"input_json": json.dumps(payload)})
                if resp.status_code != 200:
                    continue
                data = resp.json()
            except Exception:
                continue

            seen_in_chunk: set[int] = set()
            for item in (data.get("response") or {}).get("store_items") or []:
                aid = int(item.get("appid") or 0)
                if aid <= 0:
                    continue
                seen_in_chunk.add(aid)
                langs = item.get("supported_languages") or []
                ru = next((l for l in langs if l.get("elanguage") == 8), None)
                has_audio = bool(ru and ru.get("full_audio"))
                has_text = bool(ru and (ru.get("supported") or ru.get("subtitles") or has_audio))
                results[aid] = (has_audio, has_text, "ok")

            for aid in chunk:
                if aid not in seen_in_chunk:
                    results[aid] = (False, False, "unavailable")

    return results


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
