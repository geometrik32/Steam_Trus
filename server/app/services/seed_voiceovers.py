import asyncio
from datetime import datetime, timezone
import html as html_lib
import re
from typing import Any

from ..db import get_conn, utc_now_iso
from .http_client import make_client
from .steam import (
    extract_steam_appid_from_url,
    get_steam_app_kz,
    pick_best_steam_match,
    resolve_steam_header_image,
    search_steam_games,
)

GAMESVOICE_API = "https://api.gamesvoice.ru/api/products"
COOLGAMES_URL = "https://cool-games.info/rus"
TAG_RE = re.compile(r"<[^>]+>")


async def _resolve_cover_url(client, appid: int, preview: str) -> str:
    """Возвращает рабочую ссылку на постер игры (Steam header, appdetails или preview студии)."""
    return (await resolve_steam_header_image(appid, client=client)) or preview


async def _find_steam_game_multilang(title_eng: str, title_rus: str = "", limit: int = 8) -> dict[str, Any] | None:
    """Ищет игру в Steam по английскому и русскому названиям с учётом языка ответа."""
    candidates: list[tuple[str, str]] = []
    if title_eng:
        candidates.append((title_eng, "english"))
    if title_rus and title_rus.lower() != title_eng.lower():
        candidates.append((title_rus, "russian"))
    if title_eng:
        candidates.append((title_eng, "russian"))

    for query, lang in candidates:
        matches = await search_steam_games(query, limit=limit, language=lang)
        game = pick_best_steam_match(query, matches)
        if game:
            return game
    return None


def _extract_gamesvoice_steam_appid(item: dict[str, Any]) -> int | None:
    for store in item.get("stores") or []:
        link = str((store or {}).get("link") or "")
        appid = extract_steam_appid_from_url(link)
        if appid:
            return appid
    return None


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
            title_eng = str(item.get("title_eng") or "").strip()
            title_rus = str(item.get("title_rus") or "").strip()
            title = title_eng or title_rus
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
                direct_appid = _extract_gamesvoice_steam_appid(item)
                if direct_appid:
                    appid = direct_appid
                    game_name = title
                    cover_url = await _resolve_cover_url(img_client, appid, preview)
                else:
                    game = await _find_steam_game_multilang(title_eng, title_rus, limit=8)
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


GAMELOC_STUDIO_SLUGS = {
    "Mechanics VoiceOver": "mechanics-voiceover",
    "COOL-GAMES": "cool-games",
    "CGInfo": "cginfo",
    "ElikaStudio": "elikastudio",
    "Designer Team": "designer-team",
    "The Bullfinch Team": "the-bullfinch-team",
    "Piligrim Voice": "piligrim-voice",
    "VoicePlay": "voiceplay",
    "Chpok Street": "chpok-street",
    "Team Raccoon": "team-raccoon",
    "SHIZA Project": "shiza-project",
    "Eloquence Studio": "eloquence-studio",
    "NikiStudio": "nikistudio",
    "Dark Sonic & Co.": "dark-sonic-co",
    "KrakenVO": "krakenvo",
    "FreedomHellVOICE": "freedomhellvoice",
    "LapkiDub Studio": "lapkidub-studio",
    "Saint-Sound": "saint-sound",
    "What If?": "what-if",
}


async def seed_from_gameloc() -> dict[str, Any]:
    """Собирает полную историю озвучек для студий из каталога GameLoc (без текстовых переводов)."""
    with get_conn() as conn:
        studio_rows = {
            r["name"]: int(r["id"])
            for r in conn.execute("SELECT id, name FROM studios WHERE active = 1").fetchall()
        }

    added = 0
    skipped = 0
    by_studio: dict[str, int] = {}

    async with make_client(use_proxy=False, timeout=15.0) as client:
        for studio_name, slug in GAMELOC_STUDIO_SLUGS.items():
            studio_id = studio_rows.get(studio_name)
            if not studio_id:
                continue

            try:
                r = await client.get(f"https://gameloc.ru/studios/{slug}")
                if r.status_code != 200:
                    continue
            except Exception:
                continue

            # Карточки игр на странице студии
            cards = re.findall(
                r'<a class="poster-card" href="(/games/[^"]+)">(.*?)</a>',
                r.text,
                re.S,
            )
            st_added = 0
            for game_path, card_html in cards:
                # Отсекаем чисто текстовые переводы сразу по карточке
                if "· Текст" in card_html:
                    skipped += 1
                    continue

                title_m = re.search(r'<div class="poster-title">(.*?)</div>', card_html, re.S)
                if not title_m:
                    continue
                title = html_lib.unescape(TAG_RE.sub("", title_m.group(1))).strip()
                if not title:
                    continue

                img_m = re.search(r'<img src="([^"]+)"', card_html)
                gameloc_cover = f"https://gameloc.ru{img_m.group(1)}" if img_m and img_m.group(1).startswith("/") else ""
                game_page_url = f"https://gameloc.ru{game_path}"

                try:
                    gr = await client.get(game_page_url)
                    if gr.status_code != 200:
                        continue
                    ghtml = gr.text
                except Exception:
                    continue

                # Проверяем, что это именно озвучка (дата выхода озвучки или актёры озвучивания)
                has_voice = (
                    "Дата выхода озвучки" in ghtml
                    or "Актёры озвучивания" in ghtml
                    or "Команда озвучания" in ghtml
                    or "Озвучивание" in ghtml
                )
                if not has_voice:
                    skipped += 1
                    continue

                dl_m = re.search(r'href="(https?://[^"]+)"[^>]*>\s*Скачать русификатор', ghtml)
                download_url = dl_m.group(1) if dl_m else game_page_url
                status = "released" if (dl_m or "Дата выхода озвучки" in ghtml) else "in_progress"

                try:
                    matches = await search_steam_games(title, limit=6)
                    game = pick_best_steam_match(title, matches)
                    if game:
                        appid = int(game["appid"])
                        game_name = str(game["name"])
                        cover_url = await _resolve_cover_url(client, appid, gameloc_cover)
                    else:
                        appid = -(abs(hash(game_path)) % 1000000 + 10000)
                        game_name = title
                        cover_url = gameloc_cover

                    with get_conn() as conn:
                        conn.execute(
                            """
                            INSERT INTO voiceovers (steam_appid, game_name, studio_id, status, download_url, cover_url, notes, updated_at)
                            VALUES (?, ?, ?, ?, ?, ?, '', ?)
                            ON CONFLICT(steam_appid, studio_id) DO NOTHING
                            """,
                            (appid, game_name, studio_id, status, download_url, cover_url, utc_now_iso()),
                        )
                    added += 1
                    st_added += 1
                    await asyncio.sleep(0.08)
                except Exception:
                    skipped += 1
                    continue

            by_studio[studio_name] = st_added

    return {"added": added, "skipped": skipped, "by_studio": by_studio}


AI_VOICE_RE = re.compile(r"(нейросет\w*|нейроозвуч\w*|синтез\s+речи|ии[\s-]*озвуч\w*|ai[\s-]*voice)", re.I)


def _is_future_voice_date(ghtml: str) -> bool:
    m = re.search(r"<dt>Дата выхода озвучки</dt>\s*<dd>([^<]+)</dd>", ghtml, re.S)
    if not m:
        return False
    raw = m.group(1).strip()
    now = datetime.now(timezone.utc)
    if re.fullmatch(r"\d{4}", raw):
        return int(raw) > now.year
    m_dmy = re.fullmatch(r"(\d{2})\.(\d{2})\.(\d{4})", raw)
    if m_dmy:
        d, mo, y = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
        try:
            return datetime(y, mo, d, tzinfo=timezone.utc) > now
        except ValueError:
            return False
    return False


async def sync_gameloc_unofficial(max_pages: int = 27, stop_on_existing: bool = False) -> dict[str, Any]:
    """Собирает или обновляет базу всех неофициальных живых озвучек с GameLoc."""
    added = 0
    skipped = 0
    new_events: list[dict[str, Any]] = []

    async with make_client(use_proxy=False, timeout=15.0) as client:
        for page in range(1, max_pages + 1):
            try:
                r = await client.get(f"https://gameloc.ru/games?official=0&sort=new&page={page}")
                if r.status_code != 200:
                    break
            except Exception:
                break

            cards = re.findall(
                r'<a class="poster-card" href="(/games/[^"]+)">(.*?)</a>',
                r.text,
                re.S,
            )
            if not cards:
                break

            page_new = 0
            for game_path, card_html in cards:
                if "· Текст" in card_html:
                    skipped += 1
                    continue

                title_m = re.search(r'<div class="poster-title">(.*?)</div>', card_html, re.S)
                if not title_m:
                    continue
                title = html_lib.unescape(TAG_RE.sub("", title_m.group(1))).strip()
                if not title:
                    continue

                img_m = re.search(r'<img src="([^"]+)"', card_html)
                gameloc_cover = f"https://gameloc.ru{img_m.group(1)}" if img_m and img_m.group(1).startswith("/") else ""
                game_page_url = f"https://gameloc.ru{game_path}"

                try:
                    gr = await client.get(game_page_url)
                    if gr.status_code != 200:
                        continue
                    ghtml = gr.text
                except Exception:
                    continue

                if AI_VOICE_RE.search(ghtml):
                    skipped += 1
                    continue

                has_voice = (
                    "Дата выхода озвучки" in ghtml
                    or "Актёры озвучивания" in ghtml
                    or "Команда озвучания" in ghtml
                )
                if not has_voice:
                    skipped += 1
                    continue

                dl_m = re.search(r'href="(https?://[^"]+)"[^>]*>\s*Скачать русификатор', ghtml)
                download_url = dl_m.group(1) if dl_m else game_page_url
                is_future = _is_future_voice_date(ghtml)
                status = "released" if (dl_m or ("Дата выхода озвучки" in ghtml and not is_future)) else "in_progress"

                # Ищем студии на странице игры
                studio_chips = re.findall(
                    r'<a class="chip" href="/studios/[^"]+">\s*(?:<img[^>]+>\s*)?([^<\n]+)',
                    ghtml,
                )
                studio_names = [html_lib.unescape(s).strip() for s in studio_chips if s.strip()]
                if not studio_names:
                    studio_names = ["Сообщество"]

                try:
                    matches = await search_steam_games(title, limit=6)
                    game = pick_best_steam_match(title, matches)
                    if game:
                        appid = int(game["appid"])
                        game_name = str(game["name"])
                        cover_url = await _resolve_cover_url(client, appid, gameloc_cover)
                    else:
                        appid = -(abs(hash(game_path)) % 1000000 + 10000)
                        game_name = title
                        cover_url = gameloc_cover

                    now_iso = utc_now_iso()
                    for st_name in studio_names:
                        with get_conn() as conn:
                            conn.execute(
                                """
                                INSERT OR IGNORE INTO studios (name, website_url, telegram_channel, active, created_at)
                                VALUES (?, '', '', 1, ?)
                                """,
                                (st_name, now_iso),
                            )
                            st_row = conn.execute("SELECT id FROM studios WHERE name = ?", (st_name,)).fetchone()
                            if not st_row:
                                continue
                            st_id = int(st_row["id"])
                            exists = conn.execute(
                                "SELECT id FROM voiceovers WHERE steam_appid = ? AND studio_id = ?",
                                (appid, st_id),
                            ).fetchone()
                            if exists:
                                continue
                            conn.execute(
                                """
                                INSERT INTO voiceovers (steam_appid, game_name, studio_id, status, download_url, cover_url, notes, updated_at)
                                VALUES (?, ?, ?, ?, ?, ?, '', ?)
                                """,
                                (appid, game_name, st_id, status, download_url, cover_url, now_iso),
                            )
                            added += 1
                            page_new += 1
                            new_events.append(
                                {
                                    "appid": appid,
                                    "game_name": game_name,
                                    "studio_name": st_name,
                                    "status": status,
                                    "download_url": download_url,
                                }
                            )
                    await asyncio.sleep(0.06)
                except Exception:
                    skipped += 1
                    continue

            if stop_on_existing and page_new == 0:
                break

    return {"added": added, "skipped": skipped, "events": new_events}


_PG_ROMAN_MAP = {
    "ii": "2",
    "iii": "3",
    "iv": "4",
    "v": "5",
    "vi": "6",
    "vii": "7",
    "viii": "8",
    "ix": "9",
    "x": "10",
}


def _to_playground_slug(text: str) -> str:
    s = html_lib.unescape(text).lower()
    s = s.replace("™", "").replace("®", "").replace("©", "").replace("'", "").replace("’", "")
    s = s.replace("&", " and ")
    return re.sub(r"[^a-z0-9]+", "_", s).strip("_")


def _playground_slug_candidates(game_name: str, stopgame_slug: str = "") -> list[str]:
    candidates: list[str] = []
    for base in (stopgame_slug.strip().lower(), _to_playground_slug(game_name)):
        if not base:
            continue
        candidates.append(base)
        parts = base.split("_")
        arabic_parts = [_PG_ROMAN_MAP.get(p, p) for p in parts]
        arabic_slug = "_".join(arabic_parts)
        if arabic_slug != base:
            candidates.append(arabic_slug)
    return list(dict.fromkeys(candidates))


def _score_playground_file(title: str) -> int | None:
    t = title.lower()
    if any(bad in t for bad in ("сохранени", "трейнер", "костюм", "скин ", "набор карт")):
        return None

    is_loc = any(
        kw in t
        for kw in (
            "русификатор",
            "руссификатор",
            "rusifikator",
            "озвуч",
            "дубляж",
            "локализ",
            "перевод",
            "русский текст",
            "текст+звук",
            "текст и звук",
            "текс/звук",
        )
    )
    if not is_loc:
        return None

    score = 0
    if any(kw in t for kw in ("русификатор", "руссификатор", "rusifikator")):
        score += 12
    has_eng_audio = "английская озвучка" in t or "eng audio" in t
    has_ru_audio = any(kw in t for kw in ("звук", "озвуч", "дубляж", "полный", "полная")) and not has_eng_audio
    if has_ru_audio:
        score += 20
    if any(kw in t for kw in ("steam", "стим")):
        score += 6
    if any(kw in t for kw in ("акелла", "1с", "1c", "бука", "новый диск", "руссобит", "софтклаб")):
        score += 4
    if "текст" in t and not has_ru_audio:
        score -= 4
    if has_eng_audio:
        score -= 6
    if any(kw in t for kw in ("бета", "30%", "демо")):
        score -= 5
    return score


async def resolve_playground_rusifikator(
    client,
    game_name: str,
    stopgame_slug: str = "",
) -> str:
    """Ищет страницу скачивания русификатора для игры в разделе /file/rus на Playground.ru."""
    for slug in _playground_slug_candidates(game_name, stopgame_slug):
        pg_url = f"https://www.playground.ru/{slug}/file/rus"
        try:
            r = await client.get(pg_url)
            if r.status_code != 200:
                continue
        except Exception:
            continue

        pattern = rf'href="(https://www\.playground\.ru/{re.escape(slug)}/file/[^"#]+-\d+)"[^>]*>([^<]+)<'
        best_url = ""
        best_score = -999
        for file_url, raw_title in re.findall(pattern, r.text):
            title = html_lib.unescape(raw_title).strip()
            sc = _score_playground_file(title)
            if sc is not None and sc > best_score:
                best_score = sc
                best_url = file_url
        if best_url:
            return best_url
    return ""


async def seed_from_stopgame(
    compilation_id: int,
    studio_name: str,
    *,
    check_missing_steam_audio: bool = False,
    max_pages: int = 70,
    refresh: bool = False,
) -> dict[str, Any]:
    """Загружает подборку игр со StopGame и подбирает ссылки на русификаторы с Playground.ru."""
    now_iso = utc_now_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO studios (name, website_url, telegram_channel, active, created_at)
            VALUES (?, ?, '', 1, ?)
            """,
            (studio_name, f"https://stopgame.ru/games/compilation/{compilation_id}", now_iso),
        )
        studio_id = int(conn.execute("SELECT id FROM studios WHERE name = ?", (studio_name,)).fetchone()["id"])
        if refresh:
            conn.execute("DELETE FROM voiceovers WHERE studio_id = ?", (studio_id,))

    added = 0
    skipped = 0
    seen_slugs: set[str] = set()

    async with make_client(use_proxy=False, timeout=15.0) as client:
        for page in range(1, max_pages + 1):
            url = (
                f"https://stopgame.ru/games/compilation/{compilation_id}"
                if page == 1
                else f"https://stopgame.ru/games/compilation/{compilation_id}/p{page}"
            )
            try:
                r = await client.get(url)
                if r.status_code != 200:
                    break
            except Exception:
                break

            cards = re.findall(r'href="/game/([^"]+)"[^>]*title="([^"]+)"', r.text)
            if not cards:
                break

            page_unique = 0
            for slug, raw_title in cards:
                if slug in seen_slugs:
                    continue
                seen_slugs.add(slug)
                page_unique += 1
                title = html_lib.unescape(raw_title).strip()
                if not title:
                    continue

                try:
                    matches = await search_steam_games(title, limit=20)
                    game = pick_best_steam_match(title, matches)
                    if not game:
                        skipped += 1
                        continue
                    appid = int(game["appid"])

                    # Если игра уже есть в нашей базе от любой другой студии — не дублируем
                    with get_conn() as conn:
                        already = conn.execute(
                            "SELECT id FROM voiceovers WHERE steam_appid = ?",
                            (appid,),
                        ).fetchone()
                    if already:
                        skipped += 1
                        continue

                    if check_missing_steam_audio:
                        details = await get_steam_app_kz(appid)
                        if not details or details.get("has_russian_audio"):
                            skipped += 1
                            continue

                    cover_url = await _resolve_cover_url(client, appid, "")
                    download_url = await resolve_playground_rusifikator(client, str(game["name"]), slug)
                    with get_conn() as conn:
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO voiceovers (steam_appid, game_name, studio_id, status, download_url, cover_url, notes, updated_at)
                            VALUES (?, ?, ?, 'released', ?, ?, '', ?)
                            """,
                            (appid, str(game["name"]), studio_id, download_url, cover_url, utc_now_iso()),
                        )
                    added += 1
                    await asyncio.sleep(0.08)
                except Exception:
                    skipped += 1
                    continue

            if page_unique == 0:
                break

    return {
        "compilation_id": compilation_id,
        "studio": studio_name,
        "seen": len(seen_slugs),
        "added": added,
        "skipped": skipped,
    }
