import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .db import get_conn, get_markup_percent, init_db, set_markup_percent, utc_now_iso
from .services.cbr import convert_kzt_to_rub, get_kzt_to_rub_rate
from .services.hltb import (
    fetch_and_cache_hltb,
    get_appids_needing_hltb,
    get_hltb_cached,
    get_hltb_cached_batch,
    get_tracked_appids,
    get_wishlist_appids,
)
from .services.http_client import make_client
from .services.itad import get_kz_historical_low
from .services.markets import search_all_markets
from .services.steam import (
    fetch_steam_app_languages,
    fetch_steam_app_languages_batch,
    get_steam_app_kz,
    resolve_steam_header_image,
    search_steam_games,
)
from .services.seed_voiceovers import (
    seed_from_coolgames,
    seed_from_gameloc,
    seed_from_gamesvoice,
    seed_from_stopgame,
)
from .services.telegram_bot import (
    notify_voiceover_events,
    notify_wishlist_alerts,
    telegram_polling_loop,
    weekly_scheduler_loop,
)
from .services.voiceover_watcher import check_studio_news, seed_from_telegram_channels
from .services.wishlist import (
    backfill_wishlist_covers,
    backfill_wishlist_current_steam,
    check_wishlist_records,
    get_wishlist_items,
)

STATIC_DIR = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    _schedule_cover_backfill()
    _schedule_steam_backfill()
    _schedule_hltb_backfill(get_wishlist_appids())
    tasks = [
        asyncio.create_task(telegram_polling_loop()),
        asyncio.create_task(weekly_scheduler_loop()),
        asyncio.create_task(_hltb_hourly_loop()),
    ]
    try:
        yield
    finally:
        for t in tasks:
            t.cancel()
        for bg in (_lang_worker_task, _cover_backfill_task, _steam_backfill_task):
            if bg and not bg.done():
                bg.cancel()
                tasks.append(bg)
        await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(title="Steam Hub — Озвучки и цены", version="0.1.0", lifespan=lifespan)

# Разрешаем запросы из клиента Steam (Millennium) и локального браузера
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class MarkupUpdate(BaseModel):
    kzt_markup_percent: float = Field(..., ge=0.0, le=50.0)


class StudioCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    website_url: str = ""
    telegram_channel: str = ""


class StudioUpdate(BaseModel):
    website_url: str | None = None
    telegram_channel: str | None = None


class VoiceoverUpsert(BaseModel):
    steam_appid: int = Field(..., gt=0)
    game_name: str = Field(..., min_length=1, max_length=200)
    studio_id: int = Field(..., gt=0)
    status: Literal["in_progress", "released"]
    download_url: str = ""
    notes: str = ""


class LibraryVoiceoversRequest(BaseModel):
    appids: list[int] = Field(..., max_length=10000)


_pending_lang_appids: set[int] = set()
_lang_worker_task: asyncio.Task | None = None
_cover_backfill_task: asyncio.Task | None = None
_steam_backfill_task: asyncio.Task | None = None
_pending_hltb_appids: set[int] = set()

HLTB_BATCH_SIZE = 25
HLTB_REQUEST_DELAY_S = 3.0
HLTB_LOOP_INTERVAL_S = 3600.0


def _schedule_cover_backfill() -> None:
    global _cover_backfill_task
    if _cover_backfill_task is None or _cover_backfill_task.done():
        _cover_backfill_task = asyncio.create_task(backfill_wishlist_covers())


def _schedule_steam_backfill() -> None:
    global _steam_backfill_task
    if _steam_backfill_task is None or _steam_backfill_task.done():
        _steam_backfill_task = asyncio.create_task(backfill_wishlist_current_steam())


async def _hltb_hourly_loop() -> None:
    """Бережно дозагружает до 25 игр в час из списка желаемого и библиотеки, не упираясь в лимиты зеркала."""
    await asyncio.sleep(10.0)
    while True:
        try:
            candidates = get_tracked_appids()
            if _pending_hltb_appids:
                seen = set(candidates)
                for aid in sorted(_pending_hltb_appids):
                    if aid not in seen:
                        candidates.append(aid)

            needed = get_appids_needing_hltb(candidates)
            batch = needed[:HLTB_BATCH_SIZE]
            consecutive_errors = 0

            for appid in batch:
                res = await fetch_and_cache_hltb(appid)
                if res.get("error"):
                    consecutive_errors += 1
                    if consecutive_errors >= 3:
                        break
                else:
                    consecutive_errors = 0
                    _pending_hltb_appids.discard(appid)
                await asyncio.sleep(HLTB_REQUEST_DELAY_S)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

        await asyncio.sleep(HLTB_LOOP_INTERVAL_S)


def _schedule_hltb_backfill(appids: list[int]) -> int:
    needed = get_appids_needing_hltb(appids)
    if needed:
        _pending_hltb_appids.update(needed)
    return len(needed)


async def _run_language_scanner() -> None:
    consecutive_errors = 0
    async with make_client(use_proxy=True, timeout=12.0) as client:
        while _pending_lang_appids:
            appid = _pending_lang_appids.pop()
            res = await fetch_steam_app_languages(appid, client=client)
            if res is None:
                _pending_lang_appids.add(appid)
                consecutive_errors += 1
                if consecutive_errors >= 5:
                    break
                await asyncio.sleep(15.0)
                continue

            consecutive_errors = 0
            has_audio, has_text, status = res
            with get_conn() as conn:
                conn.execute(
                    """
                    INSERT INTO steam_app_languages (steam_appid, has_ru_audio, has_ru_text, status, checked_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(steam_appid) DO UPDATE SET
                        has_ru_audio = excluded.has_ru_audio,
                        has_ru_text = excluded.has_ru_text,
                        status = excluded.status,
                        checked_at = excluded.checked_at
                    """,
                    (appid, int(has_audio), int(has_text), status, utc_now_iso()),
                )
            await asyncio.sleep(0.35)


@app.get("/", include_in_schema=False)
async def web_showcase():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
async def health():
    return {"status": "ok", "kzt_markup_percent": get_markup_percent()}


@app.get("/api/rate")
async def rate(refresh: bool = False):
    try:
        return await get_kzt_to_rub_rate(force_refresh=refresh)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Не удалось получить курс ЦБ: {exc}")


@app.patch("/api/settings")
async def update_settings(payload: MarkupUpdate):
    new_val = set_markup_percent(payload.kzt_markup_percent)
    return {"kzt_markup_percent": new_val}


@app.get("/api/studios")
async def list_studios():
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, name, website_url, telegram_channel, active FROM studios ORDER BY name"
        ).fetchall()
    return [dict(r) for r in rows]


@app.post("/api/studios")
async def create_studio(payload: StudioCreate):
    now = utc_now_iso()
    with get_conn() as conn:
        try:
            cur = conn.execute(
                """
                INSERT INTO studios (name, website_url, telegram_channel, active, created_at)
                VALUES (?, ?, ?, 1, ?)
                """,
                (payload.name.strip(), payload.website_url.strip(), payload.telegram_channel.strip(), now),
            )
        except Exception:
            raise HTTPException(status_code=409, detail="Студия с таким названием уже есть")
        row = conn.execute(
            "SELECT id, name, website_url, telegram_channel, active FROM studios WHERE id = ?",
            (cur.lastrowid,),
        ).fetchone()
    return dict(row)


@app.patch("/api/studios/{studio_id}")
async def update_studio(studio_id: int, payload: StudioUpdate):
    with get_conn() as conn:
        existing = conn.execute("SELECT id FROM studios WHERE id = ?", (studio_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Студия не найдена")
        if payload.website_url is not None:
            conn.execute(
                "UPDATE studios SET website_url = ? WHERE id = ?",
                (payload.website_url.strip(), studio_id),
            )
        if payload.telegram_channel is not None:
            tg = payload.telegram_channel.strip().lstrip("@")
            conn.execute(
                "UPDATE studios SET telegram_channel = ? WHERE id = ?",
                (tg, studio_id),
            )
        row = conn.execute(
            "SELECT id, name, website_url, telegram_channel, active FROM studios WHERE id = ?",
            (studio_id,),
        ).fetchone()
    return dict(row)


@app.get("/api/voiceovers")
async def list_voiceovers(
    appid: int | None = None,
    studio_id: int | None = None,
    status: Literal["in_progress", "released"] | None = None,
    q: str | None = None,
):
    clauses = []
    params: list = []
    if appid is not None:
        clauses.append("v.steam_appid = ?")
        params.append(appid)
    if studio_id is not None:
        clauses.append("v.studio_id = ?")
        params.append(studio_id)
    if status is not None:
        clauses.append("v.status = ?")
        params.append(status)
    if q:
        clauses.append("(LOWER(v.game_name) LIKE ? OR LOWER(s.name) LIKE ?)")
        like = f"%{q.strip().lower()}%"
        params.extend([like, like])

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"""
        SELECT
            v.id, v.steam_appid, v.game_name, v.studio_id, s.name AS studio_name,
            v.status, v.download_url, v.cover_url, v.notes, v.updated_at,
            w.best_steam_rub, w.itad_low_kzt, w.best_plati_rub, w.best_ggsel_rub
        FROM voiceovers v
        JOIN studios s ON s.id = v.studio_id
        LEFT JOIN wishlist_price_history w ON w.steam_appid = v.steam_appid AND v.steam_appid > 0
        {where}
        ORDER BY v.updated_at DESC, v.game_name ASC
    """
    rate_info = await get_kzt_to_rub_rate()
    eff = rate_info["effective_rate"]
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    result = []
    for r in rows:
        item = dict(r)
        min_price = None
        min_source = ""
        candidates = []
        if item.get("itad_low_kzt") is not None:
            candidates.append((convert_kzt_to_rub(float(item["itad_low_kzt"]), eff), "SteamDB"))
        if item.get("best_plati_rub") is not None:
            candidates.append((int(round(float(item["best_plati_rub"]))), "Plati.Market"))
        if item.get("best_ggsel_rub") is not None:
            candidates.append((int(round(float(item["best_ggsel_rub"]))), "GGSEL"))
        if candidates:
            min_price, min_source = min(candidates, key=lambda x: x[0])
        item["min_price_rub"] = min_price
        item["min_price_source"] = min_source
        result.append(item)
    return result


@app.post("/api/voiceovers")
async def upsert_voiceover(payload: VoiceoverUpsert):
    now = utc_now_iso()
    with get_conn() as conn:
        studio = conn.execute("SELECT id FROM studios WHERE id = ?", (payload.studio_id,)).fetchone()
        if not studio:
            raise HTTPException(status_code=404, detail="Студия не найдена")
        conn.execute(
            """
            INSERT INTO voiceovers (steam_appid, game_name, studio_id, status, download_url, notes, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(steam_appid, studio_id) DO UPDATE SET
                game_name = excluded.game_name,
                status = excluded.status,
                download_url = excluded.download_url,
                notes = excluded.notes,
                updated_at = excluded.updated_at
            """,
            (
                payload.steam_appid,
                payload.game_name.strip(),
                payload.studio_id,
                payload.status,
                payload.download_url.strip(),
                payload.notes.strip(),
                now,
            ),
        )
        row = conn.execute(
            """
            SELECT v.id, v.steam_appid, v.game_name, v.studio_id, s.name AS studio_name,
                   v.status, v.download_url, v.notes, v.updated_at
            FROM voiceovers v
            JOIN studios s ON s.id = v.studio_id
            WHERE v.steam_appid = ? AND v.studio_id = ?
            """,
            (payload.steam_appid, payload.studio_id),
        ).fetchone()
    return dict(row)


@app.delete("/api/voiceovers/{voiceover_id}")
async def delete_voiceover(voiceover_id: int):
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM voiceovers WHERE id = ?", (voiceover_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Запись не найдена")
    return {"deleted": voiceover_id}


@app.get("/api/wishlist")
async def list_wishlist_history(only_deals: bool = False):
    rate_info = await get_kzt_to_rub_rate()
    eff = rate_info["effective_rate"]
    items = get_wishlist_items(eff, only_deals=only_deals)
    has_missing_covers = any(
        not d.get("cover_url") and int(d.get("steam_appid") or 0) > 0
        for d in items
    )
    if has_missing_covers:
        _schedule_cover_backfill()
    if any(d.get("current_steam_rub") is None and int(d.get("steam_appid") or 0) > 0 for d in items):
        _schedule_steam_backfill()
    return {"rate": rate_info, "items": items}


@app.get("/api/wishlist/{appid}/cover")
async def resolve_wishlist_cover(appid: int, refresh: bool = False):
    if appid <= 0:
        return {"cover_url": ""}
    if not refresh:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT cover_url FROM wishlist_price_history WHERE steam_appid = ?",
                (appid,),
            ).fetchone()
        if row and row["cover_url"]:
            return {"cover_url": row["cover_url"]}

    cover_url = await resolve_steam_header_image(appid, skip_head=refresh)
    if cover_url:
        with get_conn() as conn:
            conn.execute(
                "UPDATE wishlist_price_history SET cover_url = ? WHERE steam_appid = ?",
                (cover_url, appid),
            )
    return {"cover_url": cover_url}


@app.get("/api/prices/search")
async def search_games_for_prices(q: str = Query(..., min_length=2)):
    games = await search_steam_games(q.strip(), limit=8)
    rate_info = await get_kzt_to_rub_rate()
    for g in games:
        if g["final_kzt"] is not None:
            g["final_rub"] = convert_kzt_to_rub(g["final_kzt"], rate_info["effective_rate"])
        else:
            g["final_rub"] = None
    return {"rate": rate_info, "games": games}


@app.get("/api/prices/{appid}")
async def game_prices(appid: int):
    steam_info, rate_info = await asyncio.gather(
        get_steam_app_kz(appid),
        get_kzt_to_rub_rate(),
    )
    if not steam_info:
        raise HTTPException(status_code=404, detail="Игра не найдена в Steam (KZ)")

    itad_low, markets = await asyncio.gather(
        get_kz_historical_low(appid, initial_kzt=steam_info.get("initial_kzt")),
        search_all_markets(steam_info["name"], per_market_limit=5),
    )

    steam_rub = (
        convert_kzt_to_rub(steam_info["final_kzt"], rate_info["effective_rate"])
        if steam_info["final_kzt"] is not None
        else None
    )
    steam_info["final_rub"] = steam_rub

    if itad_low.get("available") and itad_low.get("low_kzt") is not None:
        itad_low["low_rub"] = convert_kzt_to_rub(float(itad_low["low_kzt"]), rate_info["effective_rate"])
    else:
        itad_low["low_rub"] = None

    with get_conn() as conn:
        vo_rows = conn.execute(
            """
            SELECT v.id, v.status, v.download_url, v.notes, s.name AS studio_name
            FROM voiceovers v
            JOIN studios s ON s.id = v.studio_id
            WHERE v.steam_appid = ?
            """,
            (appid,),
        ).fetchall()

    return {
        "steam": steam_info,
        "rate": rate_info,
        "historical_low": itad_low,
        "markets": markets,
        "voiceovers": [dict(r) for r in vo_rows],
    }


@app.post("/api/tasks/check-news")
async def trigger_news_check():
    res = await check_studio_news()
    if res.get("events"):
        await notify_voiceover_events(res["events"])
    return res


@app.post("/api/tasks/check-wishlist")
async def trigger_wishlist_check():
    res = await check_wishlist_records()
    _schedule_hltb_backfill(get_wishlist_appids())
    if res.get("alerts"):
        await notify_wishlist_alerts(res["alerts"])
    return res


@app.post("/api/tasks/seed-gamesvoice")
async def trigger_seed_gamesvoice():
    return await seed_from_gamesvoice()


@app.post("/api/tasks/seed-all")
async def trigger_seed_all():
    gv = await seed_from_gamesvoice()
    cg = await seed_from_coolgames()
    return {"gamesvoice": gv, "coolgames": cg}


@app.post("/api/tasks/seed-telegram")
async def trigger_seed_telegram():
    return await seed_from_telegram_channels()


@app.post("/api/tasks/seed-gameloc")
async def trigger_seed_gameloc():
    return await seed_from_gameloc()


@app.post("/api/tasks/seed-stopgame")
async def trigger_seed_stopgame(refresh: bool = False):
    fan = await seed_from_stopgame(
        26346, "StopGame (фанатская)", check_missing_steam_audio=False, max_pages=15, refresh=refresh
    )
    off = await seed_from_stopgame(
        5365, "Официальная (вне Steam)", check_missing_steam_audio=True, max_pages=65, refresh=refresh
    )
    return {"fan": fan, "official_missing_in_steam": off}


@app.get("/api/hltb/{appid}")
async def get_game_hltb(appid: int, fetch: bool = False):
    if appid <= 0:
        raise HTTPException(status_code=400, detail="Некорректный AppID")
    if fetch:
        return await fetch_and_cache_hltb(appid)
    return get_hltb_cached(appid)


@app.post("/api/library/hltb")
async def get_library_hltb(payload: LibraryVoiceoversRequest):
    unique_appids = sorted({int(a) for a in payload.appids if a > 0})
    if not unique_appids:
        return {"items": {}, "pending_count": 0}

    cached = get_hltb_cached_batch(unique_appids)
    items = {str(aid): info for aid, info in cached.items() if info.get("found")}
    pending_count = _schedule_hltb_backfill(unique_appids)
    return {"items": items, "pending_count": pending_count}


@app.post("/api/library/voiceovers")
async def check_library_voiceovers(payload: LibraryVoiceoversRequest):
    global _lang_worker_task
    unique_appids = sorted({int(a) for a in payload.appids if a > 0})
    if not unique_appids:
        return {
            "official_audio_appids": [],
            "fan_released": [],
            "checked_count": 0,
            "pending_count": 0,
        }

    appid_set = set(unique_appids)
    known_rows: dict[int, int] = {}
    with get_conn() as conn:
        for i in range(0, len(unique_appids), 500):
            chunk = unique_appids[i : i + 500]
            placeholders = ",".join("?" for _ in chunk)
            rows = conn.execute(
                f"SELECT steam_appid, has_ru_audio FROM steam_app_languages WHERE steam_appid IN ({placeholders})",
                chunk,
            ).fetchall()
            for r in rows:
                known_rows[int(r["steam_appid"])] = int(r["has_ru_audio"])

        fan_rows = conn.execute(
            """
            SELECT v.steam_appid, v.game_name, s.name AS studio_name, v.download_url, v.notes
            FROM voiceovers v
            JOIN studios s ON s.id = v.studio_id
            WHERE v.status = 'released'
            ORDER BY v.game_name ASC
            """
        ).fetchall()

    missing = [a for a in unique_appids if a not in known_rows]
    if missing:
        fetched = await fetch_steam_app_languages_batch(missing)
        if fetched:
            now = utc_now_iso()
            with get_conn() as conn:
                conn.executemany(
                    """
                    INSERT INTO steam_app_languages (steam_appid, has_ru_audio, has_ru_text, status, checked_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(steam_appid) DO UPDATE SET
                        has_ru_audio = excluded.has_ru_audio,
                        has_ru_text = excluded.has_ru_text,
                        status = excluded.status,
                        checked_at = excluded.checked_at
                    """,
                    [
                        (aid, int(has_audio), int(has_text), st, now)
                        for aid, (has_audio, has_text, st) in fetched.items()
                    ],
                )
            for aid, (has_audio, _has_text, _st) in fetched.items():
                known_rows[aid] = int(has_audio)

    still_missing = [a for a in unique_appids if a not in known_rows]
    if still_missing:
        _pending_lang_appids.update(still_missing)
        if _lang_worker_task is None or _lang_worker_task.done():
            _lang_worker_task = asyncio.create_task(_run_language_scanner())

    official_audio_appids = [a for a, has_audio in known_rows.items() if has_audio == 1]
    fan_released = [dict(r) for r in fan_rows if int(r["steam_appid"]) in appid_set]

    return {
        "official_audio_appids": official_audio_appids,
        "fan_released": fan_released,
        "checked_count": len(known_rows),
        "pending_count": len(still_missing),
    }
