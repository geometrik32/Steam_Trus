import asyncio
from typing import Any

import httpx

from ..config import settings
from ..db import get_conn, utc_now_iso
from .http_client import make_client

ITAD_BASE = "https://api.isthereanydeal.com"
STEAM_SHOP_ID = "61"
_STORE_LOW_BATCH_SIZE = 50


def _unconfigured_result() -> dict[str, Any]:
    return {
        "configured": False,
        "available": False,
        "low_kzt": None,
        "low_usd": None,
        "cut_percent": None,
        "shop": "Steam",
        "timestamp": None,
        "note": "Ключ IsThereAnyDeal пока не задан",
    }


def _empty_result(note: str) -> dict[str, Any]:
    return {
        "configured": True,
        "available": False,
        "low_kzt": None,
        "low_usd": None,
        "cut_percent": None,
        "shop": "Steam",
        "timestamp": None,
        "note": note,
    }


def _build_low_result(lowest: dict[str, Any] | None, initial_kzt: float | None) -> dict[str, Any]:
    """Build normalized historical-low payload from a single ITAD storelow entry."""
    if not lowest:
        return _empty_result("Нет истории цен Steam в IsThereAnyDeal")

    price_obj = lowest.get("price") or {}
    cut_percent = lowest.get("cut")
    low_usd = price_obj.get("amount") if price_obj.get("currency") == "USD" else None

    low_kzt: int | None = None
    if initial_kzt is not None and cut_percent is not None:
        low_kzt = int(round(initial_kzt * (1.0 - float(cut_percent) / 100.0)))

    return {
        "configured": True,
        "available": cut_percent is not None or low_usd is not None,
        "low_kzt": low_kzt,
        "low_usd": low_usd,
        "cut_percent": int(cut_percent) if cut_percent is not None else None,
        "shop": "Steam",
        "timestamp": lowest.get("timestamp"),
        "note": "",
    }


def _get_cached_itad_ids(appids: list[int]) -> dict[int, str]:
    if not appids:
        return {}
    placeholders = ",".join("?" for _ in appids)
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT steam_appid, itad_id FROM itad_game_cache WHERE steam_appid IN ({placeholders})",
            appids,
        ).fetchall()
    return {int(r["steam_appid"]): str(r["itad_id"]) for r in rows if r["itad_id"]}


def _save_cached_itad_id(appid: int, itad_id: str) -> None:
    if appid <= 0 or not itad_id:
        return
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO itad_game_cache (steam_appid, itad_id, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(steam_appid) DO UPDATE SET
                itad_id = excluded.itad_id,
                updated_at = excluded.updated_at
            """,
            (appid, itad_id, utc_now_iso()),
        )


def _retry_delay_seconds(resp: httpx.Response | None, attempt: int) -> float:
    if resp is not None and resp.status_code == 429:
        raw = resp.headers.get("Retry-After", "").strip()
        if raw.isdigit():
            return max(1.0, min(90.0, float(raw)))
        return min(60.0, 15.0 * attempt)
    return min(20.0, 2.0 * attempt)


async def _request_with_retry(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    max_attempts: int = 4,
    **kwargs: Any,
) -> httpx.Response:
    """Execute an ITAD HTTP request with backoff on rate limits and transient errors."""
    last_exc: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            resp = await client.request(method, url, **kwargs)
            if resp.status_code in (429, 502, 503, 504) and attempt < max_attempts:
                await asyncio.sleep(_retry_delay_seconds(resp, attempt))
                continue
            resp.raise_for_status()
            return resp
        except httpx.HTTPError as exc:
            last_exc = exc
            if attempt >= max_attempts:
                raise
            await asyncio.sleep(_retry_delay_seconds(None, attempt))
    assert last_exc is not None
    raise last_exc


async def _lookup_itad_id(client: httpx.AsyncClient, appid: int) -> str | None:
    resp = await _request_with_retry(
        client,
        "GET",
        f"{ITAD_BASE}/games/lookup/v1",
        params={"appid": appid, "key": settings.itad_api_key},
    )
    data = resp.json()
    game = data.get("game")
    if not data.get("found") or not game or not game.get("id"):
        return None
    itad_id = str(game["id"])
    _save_cached_itad_id(appid, itad_id)
    return itad_id


async def get_kz_historical_low(appid: int, initial_kzt: float | None = None) -> dict[str, Any]:
    """Fetch historical Steam (KZ) low price for a single Steam app."""
    if not settings.itad_api_key:
        return _unconfigured_result()

    cached = _get_cached_itad_ids([appid])
    game_id = cached.get(appid)

    async with make_client(use_proxy=True, timeout=15.0) as client:
        if not game_id:
            game_id = await _lookup_itad_id(client, appid)
            if not game_id:
                return _empty_result("Игра не найдена в IsThereAnyDeal")

        low_resp = await _request_with_retry(
            client,
            "POST",
            f"{ITAD_BASE}/games/storelow/v2",
            params={"country": "KZ", "shops": STEAM_SHOP_ID, "key": settings.itad_api_key},
            json=[game_id],
        )
        low_list = low_resp.json()

    lows = (low_list[0].get("lows") if low_list else None) or []
    return _build_low_result(lows[0] if lows else None, initial_kzt)


async def get_kz_historical_lows_batch(
    items: list[tuple[int, float | None]],
) -> dict[int, dict[str, Any]]:
    """Fetch historical Steam (KZ) low prices in batches using cached ITAD game IDs."""
    if not items:
        return {}
    if not settings.itad_api_key:
        return {appid: _unconfigured_result() for appid, _ in items}

    initial_by_appid = {appid: init_kzt for appid, init_kzt in items}
    appids = list(initial_by_appid.keys())
    id_map = _get_cached_itad_ids(appids)
    results: dict[int, dict[str, Any]] = {}

    async with make_client(use_proxy=True, timeout=15.0) as client:
        missing_appids = [appid for appid in appids if appid not in id_map]
        for appid in missing_appids:
            try:
                itad_id = await _lookup_itad_id(client, appid)
                if itad_id:
                    id_map[appid] = itad_id
                else:
                    results[appid] = _empty_result("Игра не найдена в IsThereAnyDeal")
            except Exception:
                # Оставляем без записи в results, чтобы не затирать старое значение в БД
                pass
            await asyncio.sleep(0.35)

        appid_by_itad_id: dict[str, list[int]] = {}
        for appid, itad_id in id_map.items():
            appid_by_itad_id.setdefault(itad_id, []).append(appid)

        itad_ids = list(appid_by_itad_id.keys())
        for start in range(0, len(itad_ids), _STORE_LOW_BATCH_SIZE):
            batch_ids = itad_ids[start : start + _STORE_LOW_BATCH_SIZE]
            try:
                low_resp = await _request_with_retry(
                    client,
                    "POST",
                    f"{ITAD_BASE}/games/storelow/v2",
                    params={"country": "KZ", "shops": STEAM_SHOP_ID, "key": settings.itad_api_key},
                    json=batch_ids,
                )
                low_list = low_resp.json() or []
            except Exception:
                continue

            lows_by_id: dict[str, list[dict[str, Any]]] = {
                str(entry["id"]): (entry.get("lows") or [])
                for entry in low_list
                if isinstance(entry, dict) and entry.get("id")
            }
            for itad_id in batch_ids:
                lows = lows_by_id.get(itad_id) or []
                lowest = lows[0] if lows else None
                for appid in appid_by_itad_id[itad_id]:
                    results[appid] = _build_low_result(lowest, initial_by_appid.get(appid))

            if start + _STORE_LOW_BATCH_SIZE < len(itad_ids):
                await asyncio.sleep(0.5)

    return results
