from datetime import datetime, timezone
from typing import Any

from ..config import settings
from ..db import get_conn, utc_now_iso
from .http_client import make_client

HLTB_API_BASE = "https://hltbapi.codepotatoes.de/steam"
HLTB_GAME_URL_BASE = "https://howlongtobeat.com/game"

OK_TTL_SECONDS = 30 * 24 * 3600
NOT_FOUND_TTL_SECONDS = 7 * 24 * 3600


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _is_stale(status: str, checked_at: str | None) -> bool:
    dt = _parse_iso(checked_at)
    if dt is None:
        return True
    age = (datetime.now(timezone.utc) - dt).total_seconds()
    ttl = OK_TTL_SECONDS if status == "ok" else NOT_FOUND_TTL_SECONDS
    return age >= ttl


def _row_to_payload(row: Any, *, cached: bool = True) -> dict[str, Any]:
    status = str(row["status"] or "not_found")
    checked_at = str(row["checked_at"] or "")
    hltb_id = row["hltb_id"]
    hltb_url = str(row["hltb_url"] or "")
    if not hltb_url and hltb_id:
        hltb_url = f"{HLTB_GAME_URL_BASE}/{hltb_id}"

    found = status == "ok" and any(
        row[k] is not None and float(row[k]) > 0
        for k in ("main_story", "main_extras", "completionist")
    )

    return {
        "steam_appid": int(row["steam_appid"]),
        "found": found,
        "cached": cached,
        "status": status,
        "stale": _is_stale(status, checked_at),
        "hltb_id": int(hltb_id) if hltb_id is not None else None,
        "title": str(row["title"] or ""),
        "main_story": round(float(row["main_story"]), 1) if row["main_story"] is not None else None,
        "main_extras": round(float(row["main_extras"]), 1) if row["main_extras"] is not None else None,
        "completionist": round(float(row["completionist"]), 1) if row["completionist"] is not None else None,
        "hltb_url": hltb_url,
        "checked_at": checked_at,
    }


def _clean_hours(val: Any) -> float | None:
    if val is None:
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if num <= 0:
        return None
    return round(num, 2)


def get_hltb_cached(appid: int) -> dict[str, Any]:
    """Read HLTB data strictly from local SQLite cache (no external requests)."""
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT steam_appid, hltb_id, title, main_story, main_extras,
                   completionist, hltb_url, status, checked_at
            FROM hltb_cache
            WHERE steam_appid = ?
            """,
            (appid,),
        ).fetchone()

    if not row:
        return {
            "steam_appid": appid,
            "found": False,
            "cached": False,
            "status": "missing",
            "stale": True,
            "hltb_id": None,
            "title": "",
            "main_story": None,
            "main_extras": None,
            "completionist": None,
            "hltb_url": "",
            "checked_at": "",
        }
    return _row_to_payload(row, cached=True)


def get_hltb_cached_batch(appids: list[int]) -> dict[int, dict[str, Any]]:
    """Batch-read HLTB rows strictly from SQLite cache."""
    unique = sorted({int(a) for a in appids if a and int(a) > 0})
    if not unique:
        return {}

    result: dict[int, dict[str, Any]] = {}
    with get_conn() as conn:
        for i in range(0, len(unique), 500):
            chunk = unique[i : i + 500]
            placeholders = ",".join("?" for _ in chunk)
            rows = conn.execute(
                f"""
                SELECT steam_appid, hltb_id, title, main_story, main_extras,
                       completionist, hltb_url, status, checked_at
                FROM hltb_cache
                WHERE steam_appid IN ({placeholders})
                """,
                chunk,
            ).fetchall()
            for r in rows:
                payload = _row_to_payload(r, cached=True)
                result[payload["steam_appid"]] = payload
    return result


def get_appids_needing_hltb(appids: list[int]) -> list[int]:
    """Return appids that are missing from hltb_cache or whose TTL has expired."""
    unique = sorted({int(a) for a in appids if a and int(a) > 0})
    if not unique:
        return []
    cached = get_hltb_cached_batch(unique)
    return [aid for aid in unique if aid not in cached or cached[aid]["stale"]]


def get_wishlist_appids() -> list[int]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT steam_appid FROM wishlist_price_history WHERE steam_appid > 0"
        ).fetchall()
    return [int(r["steam_appid"]) for r in rows]


def get_tracked_appids() -> list[int]:
    """Return wishlist + known library appids (wishlist first) for gentle background HLTB backfill."""
    with get_conn() as conn:
        wish_rows = conn.execute(
            "SELECT steam_appid FROM wishlist_price_history WHERE steam_appid > 0 ORDER BY steam_appid ASC"
        ).fetchall()
        lib_rows = conn.execute(
            "SELECT steam_appid FROM steam_app_languages WHERE steam_appid > 0 ORDER BY steam_appid ASC"
        ).fetchall()
    seen: set[int] = set()
    ordered: list[int] = []
    for r in (*wish_rows, *lib_rows):
        aid = int(r["steam_appid"])
        if aid > 0 and aid not in seen:
            seen.add(aid)
            ordered.append(aid)
    return ordered


def _save_hltb_row(
    appid: int,
    *,
    status: str,
    hltb_id: int | None = None,
    title: str = "",
    main_story: float | None = None,
    main_extras: float | None = None,
    completionist: float | None = None,
    hltb_url: str = "",
) -> dict[str, Any]:
    now = utc_now_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO hltb_cache (
                steam_appid, hltb_id, title, main_story, main_extras,
                completionist, hltb_url, status, checked_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(steam_appid) DO UPDATE SET
                hltb_id = excluded.hltb_id,
                title = excluded.title,
                main_story = excluded.main_story,
                main_extras = excluded.main_extras,
                completionist = excluded.completionist,
                hltb_url = excluded.hltb_url,
                status = excluded.status,
                checked_at = excluded.checked_at
            """,
            (
                appid,
                hltb_id,
                title,
                main_story,
                main_extras,
                completionist,
                hltb_url,
                status,
                now,
            ),
        )
    return get_hltb_cached(appid)


async def _request_hltb_api(appid: int) -> tuple[str, dict[str, Any] | None]:
    """Fetch HLTB data from community mirror.

    Returns ('ok', data), ('not_found', None), or ('error', None) on transient failures.
    """
    url = f"{HLTB_API_BASE}/{appid}"
    # На сервере прямое подключение часто уходит в таймаут, поэтому при наличии прокси идём сразу через него
    proxy_modes = [True, False] if settings.proxy_url else [False]

    last_status = "error"
    for use_proxy in proxy_modes:
        try:
            async with make_client(use_proxy=use_proxy, timeout=8.0) as client:
                resp = await client.get(url)
            if resp.status_code in (400, 404):
                return "not_found", None
            if resp.status_code == 429 or resp.status_code >= 500:
                last_status = "error"
                continue
            if resp.status_code != 200:
                last_status = "error"
                continue
            data = resp.json()
            if not isinstance(data, dict):
                return "not_found", None
            return "ok", data
        except Exception:
            last_status = "error"
            continue

    return last_status, None


async def fetch_and_cache_hltb(appid: int, *, force_refresh: bool = False) -> dict[str, Any]:
    """Fetch HLTB data if missing or stale, store in SQLite cache, and return normalized payload."""
    if not force_refresh:
        cached = get_hltb_cached(appid)
        if cached["cached"] and not cached["stale"]:
            return cached

    state, data = await _request_hltb_api(appid)
    if state == "not_found":
        return _save_hltb_row(appid, status="not_found")
    if state != "ok" or not data:
        # Не перезаписываем кэш при временной ошибке сети или самого зеркала
        cached = get_hltb_cached(appid)
        cached["error"] = "Не удалось получить данные с внешнего источника"
        return cached

    raw_hltb_id = data.get("hltbId")
    hltb_id = int(raw_hltb_id) if raw_hltb_id is not None and str(raw_hltb_id).isdigit() else None
    main_story = _clean_hours(data.get("mainStory"))
    main_extras = _clean_hours(data.get("mainStoryWithExtras"))
    completionist = _clean_hours(data.get("completionist"))
    title = str(data.get("title") or "").strip()
    hltb_url = f"{HLTB_GAME_URL_BASE}/{hltb_id}" if hltb_id else ""

    if main_story is None and main_extras is None and completionist is None:
        return _save_hltb_row(appid, status="not_found", hltb_id=hltb_id, title=title, hltb_url=hltb_url)

    return _save_hltb_row(
        appid,
        status="ok",
        hltb_id=hltb_id,
        title=title,
        main_story=main_story,
        main_extras=main_extras,
        completionist=completionist,
        hltb_url=hltb_url,
    )
