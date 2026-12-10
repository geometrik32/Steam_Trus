import asyncio
import html as html_lib
import json
import re
from typing import Any

from ..config import settings
from ..db import get_conn, utc_now_iso
from .http_client import make_client
from .steam import pick_best_steam_match, search_steam_games

POST_BLOCK_RE = re.compile(
    r'data-post="[^/]+/(\d+)".*?<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>',
    re.S,
)
TAG_RE = re.compile(r"<[^>]+>")


def _normalize_channel(raw: str) -> str:
    s = raw.strip()
    s = re.sub(r"^https?://(t\.me|telegram\.me)/(s/)?", "", s)
    return s.lstrip("@").strip("/")


async def fetch_new_tg_posts(channel: str, last_post_id: int) -> tuple[list[dict[str, Any]], int]:
    slug = _normalize_channel(channel)
    if not slug:
        return [], last_post_id

    url = f"https://t.me/s/{slug}"
    async with make_client(use_proxy=True, timeout=15.0) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        body = resp.text

    posts: list[dict[str, Any]] = []
    max_id = last_post_id
    for m in POST_BLOCK_RE.finditer(body):
        pid = int(m.group(1))
        if pid <= last_post_id:
            continue
        raw_html = m.group(2).replace("<br/>", "\n").replace("<br>", "\n")
        clean_text = html_lib.unescape(TAG_RE.sub("", raw_html)).strip()
        if not clean_text:
            continue
        max_id = max(max_id, pid)
        posts.append(
            {
                "post_id": pid,
                "url": f"https://t.me/{slug}/{pid}",
                "text": clean_text[:1500],
            }
        )
    return posts, max_id


async def _ask_llm_extract_events(studio_name: str, posts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not settings.llm_api_key or not posts:
        return []

    posts_block = "\n\n---\n\n".join(
        f"[POST_URL: {p['url']}]\n{p['text']}" for p in posts
    )
    prompt = (
        f"Ты анализируешь посты студии русской озвучки игр «{studio_name}».\n"
        "Из списка постов выдели ТОЛЬКО два типа событий:\n"
        '1. "started" — студия объявила о начале работы над новой русской озвучкой или открыла сборы на неё.\n'
        '2. "released" — русская озвучка (или финальный релиз/обновление) уже ВЫШЛА и доступна.\n\n'
        "Игнорируй весь остальной шум (прогресс в %, стримы, мемы, поздравления, вакансии, новости кино, нейросетевые озвучки).\n"
        "Верни строго JSON-массив объектов (без пояснений и markdown):\n"
        '[{"game_name": "Точное название игры на английском как в Steam", "event": "started" | "released", "download_url": "ссылка из поста или POST_URL"}]\n'
        "Если подходящих событий нет — верни [].\n\n"
        f"ПОСТЫ:\n{posts_block}"
    )

    if settings.llm_provider == "openrouter":
        raw_text = await _call_openrouter(prompt)
    else:
        raw_text = await _call_google_gemini(prompt)

    return _parse_json_array(raw_text)


async def _call_google_gemini(prompt: str) -> str:
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-3.8-flash:generateContent?key={settings.llm_api_key}"
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "thinkingConfig": {"thinkingBudget": 0},
        },
    }
    async with make_client(use_proxy=True, timeout=60.0) as client:
        resp = await client.post(url, json=payload)
        resp.raise_for_status()
        data = resp.json()
    candidates = data.get("candidates") or []
    if not candidates:
        return "[]"
    parts = (candidates[0].get("content") or {}).get("parts") or []
    return "".join(p.get("text", "") for p in parts if not p.get("thought"))


async def _call_openrouter(prompt: str) -> str:
    url = "https://openrouter.ai/api/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {settings.llm_api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": "google/gemini-2.0-flash-exp:free",
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.1,
    }
    async with make_client(use_proxy=True, timeout=30.0) as client:
        resp = await client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
    choices = data.get("choices") or []
    if not choices:
        return "[]"
    return (choices[0].get("message") or {}).get("content") or "[]"


def _parse_json_array(text: str) -> list[dict[str, Any]]:
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    m = re.search(r"\[.*\]", cleaned, re.S)
    if not m:
        return []
    try:
        arr = json.loads(m.group(0))
        return arr if isinstance(arr, list) else []
    except json.JSONDecodeError:
        return []


async def check_studio_news() -> dict[str, Any]:
    with get_conn() as conn:
        studios = conn.execute(
            "SELECT id, name, telegram_channel, last_post_id FROM studios WHERE active = 1 AND telegram_channel != ''"
        ).fetchall()

    events: list[dict[str, Any]] = []
    errors: list[str] = []

    for st in studios:
        try:
            posts, max_id = await fetch_new_tg_posts(st["telegram_channel"], st["last_post_id"])
            if not posts:
                continue

            # Если это первый запуск для канала (last_post_id == 0), запоминаем хвост без спама старыми постами
            if st["last_post_id"] == 0:
                with get_conn() as conn:
                    conn.execute("UPDATE studios SET last_post_id = ? WHERE id = ?", (max_id, st["id"]))
                continue

            extracted = await _ask_llm_extract_events(st["name"], posts[-15:])
            for ev in extracted:
                game_name = str(ev.get("game_name") or "").strip()
                ev_type = ev.get("event")
                if not game_name or ev_type not in ("started", "released"):
                    continue

                steam_matches = await search_steam_games(game_name, limit=6)
                game = pick_best_steam_match(game_name, steam_matches)
                if not game:
                    continue
                status = "released" if ev_type == "released" else "in_progress"
                dl_url = str(ev.get("download_url") or "").strip()

                with get_conn() as conn:
                    conn.execute(
                        """
                        INSERT INTO voiceovers (steam_appid, game_name, studio_id, status, download_url, notes, updated_at)
                        VALUES (?, ?, ?, ?, ?, '', ?)
                        ON CONFLICT(steam_appid, studio_id) DO UPDATE SET
                            status = excluded.status,
                            download_url = CASE WHEN excluded.download_url != '' THEN excluded.download_url ELSE voiceovers.download_url END,
                            updated_at = excluded.updated_at
                        """,
                        (game["appid"], game["name"], st["id"], status, dl_url, utc_now_iso()),
                    )

                events.append(
                    {
                        "appid": game["appid"],
                        "game_name": game["name"],
                        "studio_name": st["name"],
                        "status": status,
                        "download_url": dl_url,
                    }
                )

            with get_conn() as conn:
                conn.execute("UPDATE studios SET last_post_id = ? WHERE id = ?", (max_id, st["id"]))
        except Exception as exc:
            errors.append(f"{st['name']}: {exc}")

    return {"events": events, "errors": errors}


async def seed_from_telegram_channels(posts_per_channel: int = 20) -> dict[str, Any]:
    """Первичное наполнение базы по последним постам всех активных Telegram-каналов."""
    with get_conn() as conn:
        studios = conn.execute(
            "SELECT id, name, telegram_channel, website_url FROM studios WHERE active = 1 AND telegram_channel != ''"
        ).fetchall()

    added = 0
    errors: list[str] = []
    seen_channels: dict[str, int] = {}

    for st in studios:
        ch = st["telegram_channel"].strip()
        try:
            posts, max_id = await fetch_new_tg_posts(ch, 0)
            if not posts:
                continue
            extracted = await _ask_llm_extract_events(st["name"], posts[-posts_per_channel:])
            for ev in extracted:
                game_name = str(ev.get("game_name") or "").strip()
                ev_type = ev.get("event")
                if not game_name or ev_type not in ("started", "released"):
                    continue
                steam_matches = await search_steam_games(game_name, limit=6)
                game = pick_best_steam_match(game_name, steam_matches)
                if not game:
                    continue
                appid = int(game["appid"])
                status = "released" if ev_type == "released" else "in_progress"
                dl_url = str(ev.get("download_url") or "").strip() or st["website_url"] or f"https://t.me/{_normalize_channel(ch)}"
                cover_url = f"https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/{appid}/header.jpg"

                with get_conn() as conn:
                    conn.execute(
                        """
                        INSERT INTO voiceovers (steam_appid, game_name, studio_id, status, download_url, cover_url, notes, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, '', ?)
                        ON CONFLICT(steam_appid, studio_id) DO UPDATE SET
                            status = excluded.status,
                            download_url = CASE WHEN excluded.download_url != '' THEN excluded.download_url ELSE voiceovers.download_url END,
                            cover_url = excluded.cover_url,
                            updated_at = excluded.updated_at
                        """,
                        (appid, str(game["name"]), st["id"], status, dl_url, cover_url, utc_now_iso()),
                    )
                added += 1

            with get_conn() as conn:
                conn.execute("UPDATE studios SET last_post_id = ? WHERE id = ?", (max_id, st["id"]))
            seen_channels[st["name"]] = len(extracted)
            await asyncio.sleep(0.5)
        except Exception as exc:
            errors.append(f"{st['name']}: {exc}")

    return {"added": added, "channels": seen_channels, "errors": errors}
