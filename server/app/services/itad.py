from typing import Any

from ..config import settings
from .http_client import make_client

ITAD_BASE = "https://api.isthereanydeal.com"
STEAM_SHOP_ID = "61"


async def get_kz_historical_low(appid: int, initial_kzt: float | None = None) -> dict[str, Any]:
    if not settings.itad_api_key:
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

    async with make_client(use_proxy=True, timeout=12.0) as client:
        lookup_resp = await client.get(
            f"{ITAD_BASE}/games/lookup/v1",
            params={"appid": appid, "key": settings.itad_api_key},
        )
        lookup_resp.raise_for_status()
        lookup_data = lookup_resp.json()

        game = lookup_data.get("game")
        if not lookup_data.get("found") or not game or not game.get("id"):
            return {
                "configured": True,
                "available": False,
                "low_kzt": None,
                "low_usd": None,
                "cut_percent": None,
                "shop": "Steam",
                "timestamp": None,
                "note": "Игра не найдена в IsThereAnyDeal",
            }

        game_id = game["id"]
        low_resp = await client.post(
            f"{ITAD_BASE}/games/storelow/v2",
            params={"country": "KZ", "shops": STEAM_SHOP_ID, "key": settings.itad_api_key},
            json=[game_id],
        )
        low_resp.raise_for_status()
        low_list = low_resp.json()

    lows = (low_list[0].get("lows") if low_list else None) or []
    if not lows:
        return {
            "configured": True,
            "available": False,
            "low_kzt": None,
            "low_usd": None,
            "cut_percent": None,
            "shop": "Steam",
            "timestamp": None,
            "note": "Нет истории цен Steam в IsThereAnyDeal",
        }

    lowest = lows[0]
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
