import asyncio
import html as html_lib
import re
from typing import Any

from ..db import get_conn, utc_now_iso
from .http_client import make_client
from .steam import get_steam_app_kz, pick_best_steam_match, search_steam_games

GAMESVOICE_API = "https://api.gamesvoice.ru/api/products"
COOLGAMES_URL = "https://cool-games.info/rus"
TAG_RE = re.compile(r"<[^>]+>")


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


async def seed_from_coolgames() -> dict[str, Any]:
    async with make_client(use_proxy=False, timeout=15.0) as client:
        resp = await client.get(COOLGAMES_URL)
        resp.raise_for_status()
        body = resp.text

    with get_conn() as conn:
        row = conn.execute("SELECT id FROM studios WHERE name = 'COOL-GAMES'").fetchone()
        if not row:
            return {"studio": "COOL-GAMES", "added": 0, "skipped": 0}
        studio_id = int(row["id"])
        conn.execute("DELETE FROM voiceovers WHERE studio_id = ?", (studio_id,))

    seen: set[str] = set()
    added = 0
    skipped = 0

    for m in re.finditer(r"\(РУССКАЯ ОЗВУЧКА\)", body, re.I):
        before = body[max(0, m.start() - 450):m.start()]
        # Берём последний блок <strong>...</strong> целиком, очищая вложенные span
        strongs = re.findall(r"<strong[^>]*>(.*?)</strong>", before, re.S | re.I)
        raw_title = html_lib.unescape(TAG_RE.sub("", strongs[-1])) if strongs else ""
        title = re.sub(r"\s+", " ", raw_title.replace("\xa0", " ")).strip()
        title = re.sub(r"\s*\(РАДИО\)\s*", "", title, flags=re.I).strip()
        if not title or len(title) < 2 or title.lower() in seen:
            continue
        seen.add(title.lower())

        chunk = body[max(0, m.start() - 500):m.end() + 700]
        links = re.findall(r'href="(https?://cool-games\.info/[A-Za-z0-9_-]+)"', chunk)
        links = [l for l in links if not l.endswith("/rus") and not l.endswith("/uslugi")]
        download_url = links[0] if links else COOLGAMES_URL

        try:
            matches = await search_steam_games(title, limit=8)
            game = pick_best_steam_match(title, matches)
            if not game:
                skipped += 1
                continue
            appid = int(game["appid"])
            cover_url = f"https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/{appid}/header.jpg"
            with get_conn() as conn:
                conn.execute(
                    """
                    INSERT INTO voiceovers (steam_appid, game_name, studio_id, status, download_url, cover_url, notes, updated_at)
                    VALUES (?, ?, ?, 'released', ?, ?, '', ?)
                    ON CONFLICT(steam_appid, studio_id) DO UPDATE SET
                        game_name = excluded.game_name,
                        status = excluded.status,
                        download_url = excluded.download_url,
                        cover_url = excluded.cover_url,
                        updated_at = excluded.updated_at
                    """,
                    (appid, str(game["name"]), studio_id, download_url, cover_url, utc_now_iso()),
                )
            added += 1
            await asyncio.sleep(0.12)
        except Exception:
            skipped += 1
            continue

    return {"studio": "COOL-GAMES", "total": len(seen), "added": added, "skipped": skipped}
