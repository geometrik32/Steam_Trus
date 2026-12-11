import asyncio
from typing import Any

from ..config import settings
from ..db import get_conn, utc_now_iso
from .cbr import convert_kzt_to_rub, get_kzt_to_rub_rate
from .http_client import make_client
from .itad import get_kz_historical_low
from .markets import search_all_markets
from .steam import get_steam_app_kz, resolve_steam_header_image


async def fetch_steam_wishlist_appids(steam_id: str) -> list[int]:
    if not steam_id:
        return []

    # Официальный публичный эндпоинт IWishlistService (работает для открытых профилей без API-ключа)
    url = f"https://api.steampowered.com/IWishlistService/GetWishlist/v1/?steamid={steam_id}"
    async with make_client(use_proxy=True, timeout=15.0) as client:
        resp = await client.get(url)
        if resp.status_code == 200:
            items = (resp.json().get("response") or {}).get("items") or []
            if items:
                return [int(it["appid"]) for it in items if it.get("appid")]

        # Резервный вариант через wishlistdata
        fallback_url = f"https://store.steampowered.com/wishlist/profiles/{steam_id}/wishlistdata/?p=0"
        resp2 = await client.get(fallback_url)
        if resp2.status_code == 200:
            data = resp2.json()
            if isinstance(data, dict):
                return [int(k) for k in data.keys() if k.isdigit()]
    return []


async def check_wishlist_records() -> dict[str, Any]:
    if not settings.steam_id:
        return {"checked": 0, "alerts": [], "note": "STEAM_ID не задан"}

    appids = await fetch_steam_wishlist_appids(settings.steam_id)
    if not appids:
        return {"checked": 0, "alerts": [], "note": "Список желаемого пуст или закрыт настройками приватности"}

    rate_info = await get_kzt_to_rub_rate()
    eff_rate = rate_info["effective_rate"]
    alerts: list[dict[str, Any]] = []
    checked = 0

    for appid in appids:
        try:
            steam_info = await get_steam_app_kz(appid)
            if not steam_info or steam_info.get("is_free") or steam_info.get("final_kzt") is None:
                continue
            checked += 1

            try:
                itad_low = await get_kz_historical_low(appid, initial_kzt=steam_info.get("initial_kzt"))
            except Exception:
                itad_low = {}

            try:
                markets = await search_all_markets(steam_info["name"], per_market_limit=3)
            except Exception:
                markets = {}

            cur_kzt = float(steam_info["final_kzt"])
            cur_rub = convert_kzt_to_rub(cur_kzt, eff_rate)
            low_kzt = float(itad_low["low_kzt"]) if itad_low.get("low_kzt") is not None else None
            low_rub = convert_kzt_to_rub(low_kzt, eff_rate) if low_kzt is not None else None

            best_plati = markets.get("best_plati_rub")
            best_ggsel = markets.get("best_ggsel_rub")
            best_market_rub = markets.get("best_overall_rub")
            best_offer = (markets.get("offers") or [None])[0]

            with get_conn() as conn:
                prev = conn.execute(
                    "SELECT * FROM wishlist_price_history WHERE steam_appid = ?",
                    (appid,),
                ).fetchone()

                prev_steam_kzt = prev["best_steam_kzt"] if prev else None
                prev_plati = prev["best_plati_rub"] if prev else None
                prev_ggsel = prev["best_ggsel_rub"] if prev else None
                last_notified_rub = prev["last_notified_price_rub"] if prev else None

                reasons: list[str] = []

                # 1. Проверка исторического минимума Steam (KZ)
                if low_kzt is not None and steam_info["discount_percent"] > 0 and cur_kzt <= low_kzt * 1.02:
                    if last_notified_rub is None or cur_rub < last_notified_rub:
                        reasons.append(f"Steam повторил/пробил минимум ({int(cur_kzt)} ₸ / ~{cur_rub} ₽)")

                # 2. Проверка нового минимума на Plati.Market / GGSEL или цены ниже дна Steam
                if best_market_rub is not None:
                    beat_steam_low = low_rub is not None and best_market_rub < low_rub
                    beat_own_plati = best_plati is not None and prev_plati is not None and best_plati < prev_plati
                    beat_own_ggsel = best_ggsel is not None and prev_ggsel is not None and best_ggsel < prev_ggsel
                    if (beat_steam_low or beat_own_plati or beat_own_ggsel) and (
                        last_notified_rub is None or best_market_rub < last_notified_rub
                    ):
                        label = f"на {best_offer['market']}" if best_offer else "на площадках"
                        reasons.append(f"выгодная цена {label}: {best_market_rub} ₽")

                new_best_steam_kzt = min([x for x in (prev_steam_kzt, cur_kzt, low_kzt) if x is not None])
                new_best_steam_rub = convert_kzt_to_rub(new_best_steam_kzt, eff_rate)
                new_best_plati = min([x for x in (prev_plati, best_plati) if x is not None], default=None)
                new_best_ggsel = min([x for x in (prev_ggsel, best_ggsel) if x is not None], default=None)

                best_candidate_rub = min([x for x in (cur_rub, best_market_rub) if x is not None])
                notified_rub = best_candidate_rub if reasons else last_notified_rub
                notified_at = utc_now_iso() if reasons else (prev["last_notified_at"] if prev else None)

                cover_url = str(steam_info.get("header_image") or "")

                conn.execute(
                    """
                    INSERT INTO wishlist_price_history (
                        steam_appid, game_name, best_steam_kzt, best_steam_rub, itad_low_kzt,
                        best_plati_rub, best_ggsel_rub, last_notified_price_rub, last_notified_at,
                        cover_url, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(steam_appid) DO UPDATE SET
                        game_name = excluded.game_name,
                        best_steam_kzt = excluded.best_steam_kzt,
                        best_steam_rub = excluded.best_steam_rub,
                        itad_low_kzt = excluded.itad_low_kzt,
                        best_plati_rub = excluded.best_plati_rub,
                        best_ggsel_rub = excluded.best_ggsel_rub,
                        last_notified_price_rub = excluded.last_notified_price_rub,
                        last_notified_at = excluded.last_notified_at,
                        cover_url = CASE
                            WHEN excluded.cover_url != '' THEN excluded.cover_url
                            ELSE wishlist_price_history.cover_url
                        END,
                        updated_at = excluded.updated_at
                    """,
                    (
                        appid,
                        steam_info["name"],
                        new_best_steam_kzt,
                        new_best_steam_rub,
                        low_kzt,
                        new_best_plati,
                        new_best_ggsel,
                        notified_rub,
                        notified_at,
                        cover_url,
                        utc_now_iso(),
                    ),
                )

                if reasons:
                    alerts.append(
                        {
                            "appid": appid,
                            "name": steam_info["name"],
                            "steam_kzt": int(cur_kzt),
                            "steam_rub": cur_rub,
                            "low_rub": low_rub,
                            "best_offer": best_offer,
                            "reasons": reasons,
                        }
                    )

            await asyncio.sleep(0.5)
        except Exception:
            continue

    return {"checked": checked, "alerts": alerts}


async def backfill_wishlist_covers() -> int:
    """Populate missing cover_url values for existing wishlist_price_history rows."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT steam_appid FROM wishlist_price_history WHERE cover_url = '' AND steam_appid > 0"
        ).fetchall()
    appids = [int(r["steam_appid"]) for r in rows]
    if not appids:
        return 0

    updated = 0
    async with make_client(use_proxy=True, timeout=8.0) as client:
        for appid in appids:
            default_cover = f"https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/{appid}/header.jpg"
            cover_url = ""
            try:
                head_resp = await client.head(default_cover, follow_redirects=True)
                if head_resp.status_code == 200:
                    cover_url = default_cover
            except Exception:
                pass

            if not cover_url:
                cover_url = await resolve_steam_header_image(appid, client=client, skip_head=True)
                await asyncio.sleep(0.25)

            if cover_url:
                with get_conn() as conn:
                    conn.execute(
                        "UPDATE wishlist_price_history SET cover_url = ? WHERE steam_appid = ? AND cover_url = ''",
                        (cover_url, appid),
                    )
                updated += 1
    return updated
