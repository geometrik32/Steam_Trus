import asyncio
from typing import Any

from ..db import get_conn, utc_now_iso
from .http_client import make_client
from .steam import get_steam_app_kz, pick_best_steam_match, search_steam_games

GAMESVOICE_API = "https://api.gamesvoice.ru/api/products"


async def _resolve_cover_url(client, appid: int, preview: str) -> str:
    """Возвращает рабочую ссылку на постер игры (Steam header, appdetails или preview студии)."""
    default_cover = f"https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/{appid}/header.jpg"
    try:
        head_resp = await client.head(default_cover, follow_redirects=True)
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

    return preview


async def seed_from_gamesvoice() -> dict[str, Any]:
    async with make_client(use_proxy=False, timeout=15.0) as client:
        resp = await client.get(GAMESVOICE_API)
        resp.raise_for_status()
        items = (resp.json() or {}).get("data") or []

    with get_conn() as conn:
        row = conn.execute("SELECT id FROM studios WHERE name = 'GamesVoice'").fetchone()
        if not row:
            return {"added": 0, "skipped": len(items), "error": "Студия GamesVoice не найдена в базе"}
        studio_id = int(row["id"])
        conn.execute("DELETE FROM voiceovers WHERE studio_id = ?", (studio_id,))

    added = 0
    skipped = 0
    async with make_client(use_proxy=False, timeout=10.0) as img_client:
        for item in items:
            title = str(item.get("title_eng") or item.get("title_rus") or "").strip()
            alias = str(item.get("alias") or "").strip()
            preview = str(item.get("preview") or "").strip()
            if not title:
                skipped += 1
                continue

            is_dev = bool(item.get("is_develop"))
            status = "in_progress" if is_dev else "released"
            download_url = (
                f"https://www.gamesvoice.ru/product/{alias}"
                if alias
                else "https://www.gamesvoice.ru/"
            )

            try:
                matches = await search_steam_games(title, limit=8)
                game = pick_best_steam_match(title, matches)
                if game:
                    appid = int(game["appid"])
                    game_name = str(game["name"])
                    cover_url = await _resolve_cover_url(img_client, appid, preview)
                else:
                    # Игры или моды, которых нет в Steam (напр. Silent Hill: Alchemilla)
                    appid = -int(item["id"])
                    game_name = title
                    cover_url = preview

                with get_conn() as conn:
                    conn.execute(
                        """
                        INSERT INTO voiceovers (steam_appid, game_name, studio_id, status, download_url, cover_url, notes, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, '', ?)
                        ON CONFLICT(steam_appid, studio_id) DO UPDATE SET
                            game_name = excluded.game_name,
                            status = excluded.status,
                            download_url = excluded.download_url,
                            cover_url = excluded.cover_url,
                            updated_at = excluded.updated_at
                        """,
                        (appid, game_name, studio_id, status, download_url, cover_url, utc_now_iso()),
                    )
                added += 1
                await asyncio.sleep(0.12)
            except Exception:
                skipped += 1
                continue

    return {"studio": "GamesVoice", "total": len(items), "added": added, "skipped": skipped}
