import asyncio
from typing import Any

from ..config import settings
from ..db import get_conn, utc_now_iso
from .cbr import convert_kzt_to_rub, get_kzt_to_rub_rate
from .http_client import make_client
from .itad import get_kz_historical_lows_batch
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

    steam_entries: list[tuple[int, dict[str, Any]]] = []
    for appid in appids:
        try:
            steam_info = await get_steam_app_kz(appid)
            if not steam_info or steam_info.get("is_free") or steam_info.get("final_kzt") is None:
                continue
            steam_entries.append((appid, steam_info))
            await asyncio.sleep(0.25)
        except Exception:
            continue

    with get_conn() as conn:
        existing_rows = conn.execute(
            "SELECT steam_appid, itad_low_kzt FROM wishlist_price_history"
        ).fetchall()
    existing_itad_by_appid = {
        int(r["steam_appid"]): float(r["itad_low_kzt"])
        for r in existing_rows
        if r["itad_low_kzt"] is not None
    }

    missing_itad_items = [
        (appid, info.get("initial_kzt"))
        for appid, info in steam_entries
        if appid not in existing_itad_by_appid
    ]
    if missing_itad_items:
        try:
            itad_lows = await get_kz_historical_lows_batch(missing_itad_items)
        except Exception:
            itad_lows = {}
    else:
        itad_lows = {}

    for appid, steam_info in steam_entries:
        try:
            checked += 1
            existing_low_kzt = existing_itad_by_appid.get(appid)
            itad_low = itad_lows.get(appid) or {}

            try:
                markets = await search_all_markets(steam_info["name"], per_market_limit=3)
            except Exception:
                markets = {}

            cur_kzt = float(steam_info["final_kzt"])
            cur_rub = convert_kzt_to_rub(cur_kzt, eff_rate)
            fetched_low_kzt = float(itad_low["low_kzt"]) if itad_low.get("low_kzt") is not None else None
            low_kzt = existing_low_kzt if existing_low_kzt is not None else fetched_low_kzt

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
                prev_itad_kzt = float(prev["itad_low_kzt"]) if prev and prev["itad_low_kzt"] is not None else None
                prev_plati = prev["best_plati_rub"] if prev else None
                prev_ggsel = prev["best_ggsel_rub"] if prev else None
                prev_local_min_rub = (
                    int(round(float(prev["last_notified_price_rub"])))
                    if prev and prev["last_notified_price_rub"] is not None
                    else None
                )

                effective_low_kzt = low_kzt if low_kzt is not None else prev_itad_kzt
                low_rub = convert_kzt_to_rub(effective_low_kzt, eff_rate) if effective_low_kzt is not None else None

                # Определяем лучшую текущую цену среди Steam и маркетплейсов
                current_candidates: list[tuple[int, str, str]] = [
                    (cur_rub, "Steam", f"https://store.steampowered.com/app/{appid}/"),
                ]
                if best_plati is not None:
                    current_candidates.append((int(best_plati), "Plati.Market", str(markets.get("best_plati_url") or "")))
                if best_ggsel is not None:
                    current_candidates.append((int(best_ggsel), "GGSEL", str(markets.get("best_ggsel_url") or "")))

                best_candidate_rub, best_candidate_source, best_candidate_url = min(
                    current_candidates, key=lambda x: x[0]
                )

                reasons: list[str] = []
                if prev_local_min_rub is not None:
                    # Локальный минимум уже зафиксирован: уведомляем только при цене строго ниже него
                    if best_candidate_rub < prev_local_min_rub:
                        reasons.append(
                            f"новая минимальная цена на {best_candidate_source}: {best_candidate_rub} ₽ "
                            f"(ниже локального минимума {prev_local_min_rub} ₽)"
                        )
                elif low_rub is not None:
                    # Первый порог — исторический минимум SteamDB (меньше либо равно)
                    steam_matched_kzt = (
                        effective_low_kzt is not None
                        and steam_info["discount_percent"] > 0
                        and cur_kzt <= effective_low_kzt * 1.02
                    )
                    if best_candidate_rub <= low_rub or steam_matched_kzt:
                        reasons.append(
                            f"выгодная цена на {best_candidate_source}: {best_candidate_rub} ₽ "
                            f"(минимум SteamDB: {low_rub} ₽)"
                        )

                new_best_steam_kzt = min([x for x in (prev_steam_kzt, cur_kzt) if x is not None])
                new_best_steam_rub = convert_kzt_to_rub(new_best_steam_kzt, eff_rate)
                new_best_plati = min([x for x in (prev_plati, best_plati) if x is not None], default=None)
                new_best_ggsel = min([x for x in (prev_ggsel, best_ggsel) if x is not None], default=None)

                notified_rub = best_candidate_rub if reasons else prev_local_min_rub
                notified_at = utc_now_iso() if reasons else (prev["last_notified_at"] if prev else None)

                cover_url = str(steam_info.get("header_image") or "")
                cur_discount = int(steam_info.get("discount_percent") or 0)
                cur_plati_url = str(markets.get("best_plati_url") or "")
                cur_ggsel_url = str(markets.get("best_ggsel_url") or "")
                cur_offer_url = str(best_offer.get("url") or "") if best_offer else ""
                cur_offer_market = str(best_offer.get("market") or "") if best_offer else ""

                conn.execute(
                    """
                    INSERT INTO wishlist_price_history (
                        steam_appid, game_name, best_steam_kzt, best_steam_rub, itad_low_kzt,
                        best_plati_rub, best_ggsel_rub,
                        current_steam_kzt, current_steam_rub, current_steam_discount,
                        current_plati_rub, current_ggsel_rub,
                        current_plati_url, current_ggsel_url,
                        current_best_offer_url, current_best_offer_market,
                        last_notified_price_rub, last_notified_at,
                        cover_url, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(steam_appid) DO UPDATE SET
                        game_name = excluded.game_name,
                        best_steam_kzt = excluded.best_steam_kzt,
                        best_steam_rub = excluded.best_steam_rub,
                        itad_low_kzt = COALESCE(excluded.itad_low_kzt, wishlist_price_history.itad_low_kzt),
                        best_plati_rub = excluded.best_plati_rub,
                        best_ggsel_rub = excluded.best_ggsel_rub,
                        current_steam_kzt = excluded.current_steam_kzt,
                        current_steam_rub = excluded.current_steam_rub,
                        current_steam_discount = excluded.current_steam_discount,
                        current_plati_rub = excluded.current_plati_rub,
                        current_ggsel_rub = excluded.current_ggsel_rub,
                        current_plati_url = excluded.current_plati_url,
                        current_ggsel_url = excluded.current_ggsel_url,
                        current_best_offer_url = excluded.current_best_offer_url,
                        current_best_offer_market = excluded.current_best_offer_market,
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
                        cur_kzt,
                        cur_rub,
                        cur_discount,
                        best_plati,
                        best_ggsel,
                        cur_plati_url,
                        cur_ggsel_url,
                        cur_offer_url,
                        cur_offer_market,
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
                            "prev_local_min_rub": prev_local_min_rub,
                            "best_offer": best_offer,
                            "best_candidate_rub": best_candidate_rub,
                            "best_candidate_source": best_candidate_source,
                            "best_candidate_url": best_candidate_url,
                            "cover_url": cover_url,
                            "reasons": reasons,
                        }
                    )

            await asyncio.sleep(0.5)
        except Exception:
            continue

    return {"checked": checked, "alerts": alerts}


def get_wishlist_items(eff_rate: float, only_deals: bool = False) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT steam_appid, game_name, best_steam_kzt, best_steam_rub, itad_low_kzt,
                   best_plati_rub, best_ggsel_rub,
                   current_steam_kzt, current_steam_rub, current_steam_discount,
                   current_plati_rub, current_ggsel_rub,
                   current_plati_url, current_ggsel_url,
                   current_best_offer_url, current_best_offer_market,
                   last_notified_price_rub, last_notified_at,
                   cover_url, updated_at
            FROM wishlist_price_history
            ORDER BY game_name ASC
            """
        ).fetchall()

    items: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        appid = int(d.get("steam_appid") or 0)
        low_kzt = float(d["itad_low_kzt"]) if d.get("itad_low_kzt") is not None else None
        steamdb_rub = convert_kzt_to_rub(low_kzt, eff_rate) if low_kzt is not None else None
        d["steamdb_low_rub"] = steamdb_rub

        cur_steam_kzt = float(d["current_steam_kzt"]) if d.get("current_steam_kzt") is not None else None
        if cur_steam_kzt is not None:
            cur_steam_rub: int | None = convert_kzt_to_rub(cur_steam_kzt, eff_rate)
        elif d.get("current_steam_rub") is not None:
            cur_steam_rub = int(round(float(d["current_steam_rub"])))
        else:
            cur_steam_rub = None
        cur_discount = int(d.get("current_steam_discount") or 0)
        cur_plati_rub = int(round(float(d["current_plati_rub"]))) if d.get("current_plati_rub") is not None else None
        cur_ggsel_rub = int(round(float(d["current_ggsel_rub"]))) if d.get("current_ggsel_rub") is not None else None
        offer_url = str(d.get("current_best_offer_url") or "")
        offer_market = str(d.get("current_best_offer_market") or "")
        plati_url = str(d.get("current_plati_url") or "") or (offer_url if offer_market == "Plati.Market" else "")
        ggsel_url = str(d.get("current_ggsel_url") or "") or (offer_url if offer_market == "GGSEL" else "")

        d["current_steam_rub"] = cur_steam_rub
        d["current_steam_discount"] = cur_discount
        d["current_plati_rub"] = cur_plati_rub
        d["current_ggsel_rub"] = cur_ggsel_rub
        d["current_plati_url"] = plati_url
        d["current_ggsel_url"] = ggsel_url
        d["local_min_rub"] = (
            int(round(float(d["last_notified_price_rub"])))
            if d.get("last_notified_price_rub") is not None
            else None
        )
        d["has_current_prices"] = any(x is not None for x in (cur_steam_rub, cur_plati_rub, cur_ggsel_rub))

        # Текущий минимум среди всех доступных площадок
        current_candidates: list[tuple[int, str, str]] = []
        if cur_steam_rub is not None:
            current_candidates.append(
                (cur_steam_rub, "Steam", f"https://store.steampowered.com/app/{appid}/" if appid > 0 else "")
            )
        if cur_plati_rub is not None:
            current_candidates.append((cur_plati_rub, "Plati.Market", plati_url))
        if cur_ggsel_rub is not None:
            current_candidates.append((cur_ggsel_rub, "GGSEL", ggsel_url))

        if current_candidates:
            d["current_min_rub"], d["current_min_source"], d["current_min_url"] = min(
                current_candidates, key=lambda x: x[0]
            )
        else:
            d["current_min_rub"], d["current_min_source"], d["current_min_url"] = None, "", ""

        # Проверка условия: текущая цена на любой площадке <= минимума SteamDB
        deal_candidates: list[tuple[int, str, str]] = []
        if low_kzt is not None and steamdb_rub is not None:
            if cur_steam_kzt is not None and cur_discount > 0 and cur_steam_kzt <= low_kzt * 1.02:
                deal_candidates.append(
                    (
                        cur_steam_rub if cur_steam_rub is not None else steamdb_rub,
                        "Steam",
                        f"https://store.steampowered.com/app/{appid}/" if appid > 0 else "",
                    )
                )
            if cur_plati_rub is not None and cur_plati_rub <= steamdb_rub:
                deal_candidates.append((cur_plati_rub, "Plati.Market", plati_url))
            if cur_ggsel_rub is not None and cur_ggsel_rub <= steamdb_rub:
                deal_candidates.append((cur_ggsel_rub, "GGSEL", ggsel_url))

        if deal_candidates:
            deal_price, deal_source, deal_url = min(deal_candidates, key=lambda x: x[0])
            d["is_at_or_below_steamdb_low"] = True
            d["is_below_steamdb_low"] = steamdb_rub is not None and deal_price < steamdb_rub
            d["deal_price_rub"] = deal_price
            d["deal_source"] = deal_source
            d["deal_url"] = deal_url
        else:
            d["is_at_or_below_steamdb_low"] = False
            d["is_below_steamdb_low"] = False
            d["deal_price_rub"] = None
            d["deal_source"] = ""
            d["deal_url"] = ""

        # Исторический минимум (для совместимости)
        hist_candidates = []
        if steamdb_rub is not None:
            hist_candidates.append((steamdb_rub, "SteamDB"))
        if d.get("best_plati_rub") is not None:
            hist_candidates.append((int(round(float(d["best_plati_rub"]))), "Plati.Market"))
        if d.get("best_ggsel_rub") is not None:
            hist_candidates.append((int(round(float(d["best_ggsel_rub"]))), "GGSEL"))
        if hist_candidates:
            d["overall_min_rub"], d["overall_min_source"] = min(hist_candidates, key=lambda x: x[0])
        else:
            d["overall_min_rub"], d["overall_min_source"] = None, ""

        if only_deals and not d["is_at_or_below_steamdb_low"]:
            continue
        items.append(d)

    return items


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


async def backfill_wishlist_current_steam() -> int:
    """Populate current Steam prices for rows missing current_steam_kzt without sending alerts."""
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT steam_appid, best_steam_kzt, itad_low_kzt, last_notified_at
            FROM wishlist_price_history
            WHERE current_steam_kzt IS NULL AND steam_appid > 0
            """
        ).fetchall()
    if not rows:
        return 0

    rate_info = await get_kzt_to_rub_rate()
    eff_rate = rate_info["effective_rate"]
    updated = 0

    for r in rows:
        appid = int(r["steam_appid"])
        try:
            steam_info = await get_steam_app_kz(appid)
            if not steam_info or steam_info.get("is_free") or steam_info.get("final_kzt") is None:
                continue

            cur_kzt = float(steam_info["final_kzt"])
            cur_rub = convert_kzt_to_rub(cur_kzt, eff_rate)
            cur_discount = int(steam_info.get("discount_percent") or 0)

            # Очищаем ошибочно записанный в best_steam_kzt минимум SteamDB
            best_kzt = r["best_steam_kzt"]
            itad_kzt = r["itad_low_kzt"]
            fix_best = (
                best_kzt is None
                or (
                    itad_kzt is not None
                    and abs(float(best_kzt) - float(itad_kzt)) < 1.0
                    and cur_kzt > float(itad_kzt)
                    and not r["last_notified_at"]
                )
            )

            with get_conn() as conn:
                if fix_best:
                    conn.execute(
                        """
                        UPDATE wishlist_price_history
                        SET current_steam_kzt = ?,
                            current_steam_rub = ?,
                            current_steam_discount = ?,
                            best_steam_kzt = ?,
                            best_steam_rub = ?
                        WHERE steam_appid = ?
                        """,
                        (cur_kzt, cur_rub, cur_discount, cur_kzt, cur_rub, appid),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE wishlist_price_history
                        SET current_steam_kzt = ?,
                            current_steam_rub = ?,
                            current_steam_discount = ?
                        WHERE steam_appid = ?
                        """,
                        (cur_kzt, cur_rub, cur_discount, appid),
                    )
            updated += 1
        except Exception:
            pass
        await asyncio.sleep(0.25)

    return updated
