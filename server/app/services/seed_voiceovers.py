import asyncio
from typing import Any

from ..db import get_conn, utc_now_iso
from .http_client import make_client
from .steam import pick_best_steam_match, search_steam_games

GAMESVOICE_API = "https://api.gamesvoice.ru/api/products"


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
        # Очищаем старые записи перед пересборкой, чтобы убрать неточные совпадения
        conn.execute("DELETE FROM voiceovers WHERE studio_id = ?", (studio_id,))

    added = 0
    skipped = 0
    for item in items:
        title = str(item.get("title_eng") or item.get("title_rus") or "").strip()
        alias = str(item.get("alias") or "").strip()
        if not title:
            skipped += 1
            continue

        is_dev = bool(item.get("is_develop"))
        status = "in_progress" if is_dev else "released"
        # У проектов в разработке на сайте GamesVoice нет отдельной страницы по alias (возвращает 404)
        download_url = (
            "https://www.gamesvoice.ru/"
            if (is_dev or not alias)
            else f"https://www.gamesvoice.ru/{alias}"
        )

        try:
            matches = await search_steam_games(title, limit=8)
            game = pick_best_steam_match(title, matches)
            if not game:
                skipped += 1
                continue
            with get_conn() as conn:
                conn.execute(
                    """
                    INSERT INTO voiceovers (steam_appid, game_name, studio_id, status, download_url, notes, updated_at)
                    VALUES (?, ?, ?, ?, ?, '', ?)
                    ON CONFLICT(steam_appid, studio_id) DO UPDATE SET
                        game_name = excluded.game_name,
                        status = excluded.status,
                        download_url = excluded.download_url,
                        updated_at = excluded.updated_at
                    """,
                    (game["appid"], game["name"], studio_id, status, download_url, utc_now_iso()),
                )
            added += 1
            await asyncio.sleep(0.15)
        except Exception:
            skipped += 1
            continue

    return {"studio": "GamesVoice", "total": len(items), "added": added, "skipped": skipped}
