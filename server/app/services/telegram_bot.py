import asyncio
import html
import re
from typing import Any

import httpx

from ..config import settings
from ..db import get_bot_settings, get_conn, set_bot_setting
from .cbr import convert_kzt_to_rub, get_kzt_to_rub_rate
from .http_client import make_client
from .itad import get_kz_historical_low
from .markets import search_all_markets
from .steam import get_steam_app_kz, search_steam_games
from .seed_voiceovers import seed_from_stopgame, sync_gameloc_unofficial
from .voiceover_watcher import check_studio_news
from .wishlist import check_wishlist_records, get_wishlist_items

APPID_URL_RE = re.compile(r"store\.steampowered\.com/app/(\d+)")
WEEKLY_INTERVAL_SECONDS = 7 * 24 * 60 * 60
DEALS_PAGE_SIZE = 10


def _telegram_retry_delay(resp: httpx.Response | None, attempt: int) -> float:
    if resp is not None and resp.status_code == 429:
        try:
            retry_after = (resp.json().get("parameters") or {}).get("retry_after")
            if retry_after is not None:
                return max(1.0, min(60.0, float(retry_after) + 0.5))
        except Exception:
            pass
        raw = resp.headers.get("Retry-After", "").strip()
        if raw.isdigit():
            return max(1.0, min(60.0, float(raw) + 0.5))
        return min(30.0, 5.0 * attempt)
    return min(15.0, 2.0 * attempt)


async def _post_telegram_with_retry(
    client: httpx.AsyncClient,
    url: str,
    payload: dict[str, Any],
    *,
    max_attempts: int = 4,
) -> httpx.Response:
    """Send a Telegram Bot API POST request with retry on rate limits and transient errors."""
    last_exc: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            resp = await client.post(url, json=payload)
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < max_attempts:
                await asyncio.sleep(_telegram_retry_delay(resp, attempt))
                continue
            return resp
        except httpx.HTTPError as exc:
            last_exc = exc
            if attempt >= max_attempts:
                raise
            await asyncio.sleep(_telegram_retry_delay(None, attempt))
    assert last_exc is not None
    raise last_exc


async def send_telegram_message(
    chat_id: str,
    text: str,
    photo_url: str | None = None,
    reply_markup: dict[str, Any] | None = None,
) -> None:
    if not settings.telegram_bot_token or not chat_id:
        return
    base = f"https://api.telegram.org/bot{settings.telegram_bot_token}"
    async with make_client(use_proxy=True, timeout=20.0) as client:
        if photo_url and len(text) <= 1024:
            payload: dict[str, Any] = {
                "chat_id": chat_id,
                "photo": photo_url,
                "caption": text,
                "parse_mode": "HTML",
            }
            if reply_markup:
                payload["reply_markup"] = reply_markup
            resp = await _post_telegram_with_retry(client, f"{base}/sendPhoto", payload)
            if resp.status_code == 200:
                return
        msg_payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup:
            msg_payload["reply_markup"] = reply_markup
        resp = await _post_telegram_with_retry(client, f"{base}/sendMessage", msg_payload)
        resp.raise_for_status()


async def answer_callback_query(callback_id: str) -> None:
    if not settings.telegram_bot_token or not callback_id:
        return
    base = f"https://api.telegram.org/bot{settings.telegram_bot_token}"
    async with make_client(use_proxy=True, timeout=10.0) as client:
        await client.post(f"{base}/answerCallbackQuery", json={"callback_query_id": callback_id})


async def build_game_summary(appid: int) -> tuple[str, str | None]:
    steam_info, rate_info = await asyncio.gather(
        get_steam_app_kz(appid),
        get_kzt_to_rub_rate(),
    )
    if not steam_info:
        return "Не удалось найти эту игру в Steam (KZ).", None

    itad_low, markets = await asyncio.gather(
        get_kz_historical_low(appid, initial_kzt=steam_info.get("initial_kzt")),
        search_all_markets(steam_info["name"], per_market_limit=3),
    )

    with get_conn() as conn:
        vo_rows = conn.execute(
            """
            SELECT v.status, v.download_url, s.name AS studio_name
            FROM voiceovers v
            JOIN studios s ON s.id = v.studio_id
            WHERE v.steam_appid = ?
            """,
            (appid,),
        ).fetchall()

    eff = rate_info["effective_rate"]
    name = html.escape(steam_info["name"])
    lines = [f"<b>{name}</b>", ""]

    if vo_rows:
        for v in vo_rows:
            st_label = "Вышла" if v["status"] == "released" else "В разработке"
            dl = f' — <a href="{html.escape(v["download_url"])}">скачать</a>' if v["download_url"] else ""
            lines.append(f"🎙 Озвучка ({st_label}): {html.escape(v['studio_name'])}{dl}")
    else:
        lines.append("🎙 Живая озвучка: пока нет в базе")

    if steam_info["final_kzt"] is not None:
        rub = convert_kzt_to_rub(steam_info["final_kzt"], eff)
        kzt_int = int(round(steam_info["final_kzt"]))
        disc = f" · <code>-{steam_info['discount_percent']}%</code>" if steam_info["discount_percent"] else ""
        lines.append(f"💰 Steam (KZ): <b>{rub} ₽</b> ({kzt_int:,} ₸){disc}".replace(",", " "))
    else:
        lines.append(f"💰 Steam (KZ): {html.escape(steam_info['final_formatted'])}")

    if itad_low.get("available") and itad_low.get("low_kzt") is not None:
        low_rub = convert_kzt_to_rub(float(itad_low["low_kzt"]), eff)
        lines.append(
            f"📉 Минимум SteamDB (KZ): <b>{low_rub} ₽</b> ({itad_low['low_kzt']:,} ₸, макс. <code>-{itad_low['cut_percent']}%</code>)".replace(",", " ")
        )
    elif itad_low.get("note"):
        lines.append(f"📉 Минимум SteamDB (KZ): {html.escape(itad_low['note'])}")

    offers = markets.get("offers") or []
    if offers:
        lines.append("\n🛒 <b>Лучшие ключи и подарки:</b>")
        for o in offers[:4]:
            title = html.escape(o["title"][:55])
            lines.append(
                f"• <b>{o['market']}</b> — <b>{o['price_rub']} ₽</b> ({o['kind']}) · <a href=\"{html.escape(o['url'])}\">{title}</a>"
            )
    else:
        lines.append("\n🛒 На Plati.Market / GGSEL подходящих ключей не найдено.")

    lines.append(
        f'\n<a href="{steam_info["store_url"]}">Steam</a> · <a href="{steam_info["steamdb_url"]}">SteamDB</a>'
    )
    return "\n".join(lines), (steam_info.get("header_image") or None)


async def notify_voiceover_events(events: list[dict[str, Any]]) -> None:
    if not events or not settings.telegram_chat_id:
        return
    chunks: list[str] = []
    for ev in events:
        if ev["status"] == "released":
            summary, _ = await build_game_summary(ev["appid"])
            dl = f'\n🔗 <a href="{html.escape(ev["download_url"])}">Скачать озвучку</a>' if ev["download_url"] else ""
            chunks.append(f"🔥 <b>Вышла живая озвучка от {html.escape(ev['studio_name'])}!</b>{dl}\n\n{summary}")
        else:
            chunks.append(
                f"🎙 <b>Начата работа над озвучкой:</b> {html.escape(ev['game_name'])}\n"
                f"Студия: {html.escape(ev['studio_name'])}\n"
                f'<a href="https://store.steampowered.com/app/{ev["appid"]}/">Открыть в Steam</a>'
            )
    await send_telegram_message(settings.telegram_chat_id, "\n\n──────────\n\n".join(chunks))


def _format_deal_card(
    *,
    appid: int,
    name: str,
    low_rub: int | None,
    deal_price_rub: int | None,
    deal_source: str,
    deal_url: str,
    cover_url: str = "",
    local_min_rub: int | None = None,
    is_alert: bool = False,
) -> tuple[str, str | None]:
    """Format a single game deal card as (caption_html, photo_url)."""
    safe_name = html.escape(name)
    steam_url = f"https://store.steampowered.com/app/{appid}/" if appid > 0 else ""
    steamdb_url = f"https://steamdb.info/app/{appid}/" if appid > 0 else ""

    title_line = f'🎮 <a href="{steam_url}"><b>{safe_name}</b></a>' if steam_url else f"🎮 <b>{safe_name}</b>"
    low_price = f"<b>{low_rub} ₽</b>" if low_rub is not None else "<b>—</b>"
    steamdb_label = f'<a href="{steamdb_url}">SteamDB</a>' if steamdb_url else "SteamDB"

    best_price = f"<b>{deal_price_rub} ₽</b>" if deal_price_rub is not None else "<b>—</b>"
    safe_source = html.escape(deal_source or "—")
    resolved_deal_url = deal_url.strip() or (steam_url if deal_source == "Steam" else "")
    source_label = f'<a href="{html.escape(resolved_deal_url)}">{safe_source}</a>' if resolved_deal_url else safe_source

    body_lines = [
        title_line,
        "",
        f"📉 {steamdb_label}: {low_price}",
    ]
    if local_min_rub is not None:
        body_lines.append(f"📌 Локальный минимум: <b>{local_min_rub} ₽</b>")

    action_prefix = "🔥 Выгоднее" if is_alert else "💰 Сейчас мин."
    body_lines.append(f"{action_prefix} — {source_label}: {best_price}")
    caption = "\n".join(body_lines)

    resolved_cover = cover_url.strip()
    if not resolved_cover and appid > 0:
        resolved_cover = f"https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/{appid}/header.jpg"

    return caption, resolved_cover or None


async def _send_cards(
    chat_id: str,
    cards: list[tuple[str, str | None]],
    *,
    last_reply_markup: dict[str, Any] | None = None,
) -> None:
    """Send card messages sequentially with a small delay to avoid Telegram rate limits."""
    total = len(cards)
    for idx, (card_text, photo_url) in enumerate(cards):
        markup = last_reply_markup if (last_reply_markup and idx == total - 1) else None
        await send_telegram_message(chat_id, card_text, photo_url=photo_url, reply_markup=markup)
        if idx + 1 < total:
            await asyncio.sleep(0.5)


async def build_wishlist_deals_page(
    offset: int = 0,
    limit: int = DEALS_PAGE_SIZE,
) -> tuple[list[tuple[str, str | None]], dict[str, Any] | None]:
    """Return a paginated slice of /deals cards and an optional 'Show more' inline keyboard."""
    rate_info = await get_kzt_to_rub_rate()
    deals = get_wishlist_items(rate_info["effective_rate"], only_deals=True)
    total = len(deals)
    if total == 0:
        return [
            (
                "Сейчас в базе вишлиста нет игр с ценой на уровне минимума SteamDB или ниже.\n"
                "Если проверка ещё не запускалась или данные устарели, выполните /wishlist.",
                None,
            )
        ], None

    safe_offset = max(0, offset)
    if safe_offset >= total:
        return [("Больше игр в этом списке нет.", None)], None

    chunk = deals[safe_offset : safe_offset + limit]
    end = safe_offset + len(chunk)
    header = (
        f"🔥 <b>Вишлист: минимум SteamDB и ниже ({safe_offset + 1}–{end} из {total})</b>"
        if total > limit or safe_offset > 0
        else f"🔥 <b>Вишлист: минимум SteamDB и ниже ({total})</b>"
    )
    cards: list[tuple[str, str | None]] = [(header, None)]

    for d in chunk:
        cards.append(
            _format_deal_card(
                appid=int(d.get("steam_appid") or 0),
                name=str(d.get("game_name") or ""),
                low_rub=d.get("steamdb_low_rub"),
                deal_price_rub=d.get("deal_price_rub"),
                deal_source=str(d.get("deal_source") or "—"),
                deal_url=str(d.get("deal_url") or ""),
                cover_url=str(d.get("cover_url") or ""),
                local_min_rub=d.get("local_min_rub"),
                is_alert=False,
            )
        )

    reply_markup: dict[str, Any] | None = None
    if end < total:
        remaining = total - end
        next_count = min(limit, remaining)
        reply_markup = {
            "inline_keyboard": [
                [{"text": f"Показать ещё {next_count} (осталось {remaining})", "callback_data": f"deals:{end}"}]
            ]
        }
    return cards, reply_markup


async def build_wishlist_deals_cards() -> list[tuple[str, str | None]]:
    """Return a list of (caption_html, photo_url) cards for /deals."""
    rate_info = await get_kzt_to_rub_rate()
    deals = get_wishlist_items(rate_info["effective_rate"], only_deals=True)
    if not deals:
        return [
            (
                "Сейчас в базе вишлиста нет игр с ценой на уровне минимума SteamDB или ниже.\n"
                "Если проверка ещё не запускалась или данные устарели, выполните /wishlist.",
                None,
            )
        ]

    cards: list[tuple[str, str | None]] = [
        (f"🔥 <b>Вишлист: минимум SteamDB и ниже ({len(deals)})</b>", None)
    ]

    for d in deals:
        cards.append(
            _format_deal_card(
                appid=int(d.get("steam_appid") or 0),
                name=str(d.get("game_name") or ""),
                low_rub=d.get("steamdb_low_rub"),
                deal_price_rub=d.get("deal_price_rub"),
                deal_source=str(d.get("deal_source") or "—"),
                deal_url=str(d.get("deal_url") or ""),
                cover_url=str(d.get("cover_url") or ""),
                local_min_rub=d.get("local_min_rub"),
                is_alert=False,
            )
        )

    return cards


def build_wishlist_alert_cards(alerts: list[dict[str, Any]]) -> list[tuple[str, str | None]]:
    """Return a list of (caption_html, photo_url) cards for wishlist price alerts."""
    if not alerts:
        return []
    cards: list[tuple[str, str | None]] = [
        (f"💎 <b>Выгодные цены по списку желаемого ({len(alerts)})</b>", None)
    ]
    for a in alerts:
        appid = int(a.get("appid") or 0)
        steam_rub = a.get("steam_rub")
        offer = a.get("best_offer")

        candidates: list[tuple[int, str, str]] = []
        if steam_rub is not None:
            candidates.append(
                (int(steam_rub), "Steam", f"https://store.steampowered.com/app/{appid}/" if appid > 0 else "")
            )
        if offer and offer.get("price_rub") is not None:
            candidates.append(
                (int(offer["price_rub"]), str(offer.get("market") or "—"), str(offer.get("url") or ""))
            )

        if a.get("best_candidate_rub") is not None:
            best_price = int(a["best_candidate_rub"])
            best_source = str(a.get("best_candidate_source") or "—")
            best_url = str(a.get("best_candidate_url") or "")
        elif candidates:
            best_price, best_source, best_url = min(candidates, key=lambda x: x[0])
        else:
            best_price, best_source, best_url = None, "—", ""

        cards.append(
            _format_deal_card(
                appid=appid,
                name=str(a.get("name") or ""),
                low_rub=a.get("low_rub"),
                deal_price_rub=best_price,
                deal_source=best_source,
                deal_url=best_url,
                cover_url=str(a.get("cover_url") or ""),
                local_min_rub=a.get("prev_local_min_rub"),
                is_alert=True,
            )
        )
    return cards


async def notify_wishlist_alerts(alerts: list[dict[str, Any]]) -> None:
    if not alerts or not settings.telegram_chat_id:
        return
    await _send_cards(settings.telegram_chat_id, build_wishlist_alert_cards(alerts))


def _build_settings_markup() -> tuple[str, dict[str, Any]]:
    st = get_bot_settings()
    vo_on = st["notify_voiceovers"] == "1"
    wl_on = st["notify_wishlist"] == "1"
    days = st["check_interval_days"]
    text = (
        "⚙️ <b>Настройки уведомлений</b>\n\n"
        f"• Новые озвучки: <b>{'Вкл' if vo_on else 'Выкл'}</b>\n"
        f"• Скидки и минимумы вишлиста: <b>{'Вкл' if wl_on else 'Выкл'}</b>\n"
        f"• Частота автопроверки: <b>раз в {days} дн.</b>"
    )
    markup = {
        "inline_keyboard": [
            [{"text": f"🎙 Новые озвучки: {'ВКЛ' if vo_on else 'ВЫКЛ'}", "callback_data": "set:toggle_vo"}],
            [{"text": f"💎 Скидки вишлиста: {'ВКЛ' if wl_on else 'ВЫКЛ'}", "callback_data": "set:toggle_wl"}],
            [{"text": f"⏱ Частота: раз в {days} дн. (сменить)", "callback_data": "set:cycle_days"}],
        ]
    }
    return text, markup


async def _handle_message(chat_id: str, text: str) -> None:
    cmd = text.strip()
    if cmd in ("/start", "/help"):
        await send_telegram_message(
            chat_id,
            "Привет! Отправь мне название игры или ссылку на Steam — я покажу наличие русской озвучки, "
            "цену в рублях (и тенге), минимум SteamDB и лучшие ключи.\n\n"
            "Команды:\n"
            "/deals — игры вишлиста по минимуму SteamDB и ниже\n"
            "/settings — настроить уведомления\n"
            "/news — проверить новости студий сейчас\n"
            "/wishlist — проверить цены списка желаемого сейчас",
        )
        return

    if cmd == "/settings":
        msg_text, markup = _build_settings_markup()
        await send_telegram_message(chat_id, msg_text, reply_markup=markup)
        return

    if cmd == "/news":
        await send_telegram_message(chat_id, "Проверяю каналы студий…")
        res = await check_studio_news()
        if res["events"]:
            await notify_voiceover_events(res["events"])
        else:
            await send_telegram_message(chat_id, "Новых анонсов или релизов озвучек пока нет.")
        return

    if cmd == "/deals" or cmd.startswith("/deals@"):
        cards, markup = await build_wishlist_deals_page(offset=0, limit=DEALS_PAGE_SIZE)
        await _send_cards(chat_id, cards, last_reply_markup=markup)
        return

    if cmd == "/wishlist":
        await send_telegram_message(chat_id, "Проверяю список желаемого Steam и площадки…")
        res = await check_wishlist_records()
        if res.get("note"):
            await send_telegram_message(chat_id, res["note"])
        elif res["alerts"]:
            await notify_wishlist_alerts(res["alerts"])
        else:
            await send_telegram_message(chat_id, f"Проверено игр: {res['checked']}. Новых рекордов цены пока нет.")
        return

    m = APPID_URL_RE.search(cmd)
    if m:
        appid = int(m.group(1))
        reply, photo = await build_game_summary(appid)
        await send_telegram_message(chat_id, reply, photo_url=photo)
        return

    if cmd.isdigit():
        reply, photo = await build_game_summary(int(cmd))
        await send_telegram_message(chat_id, reply, photo_url=photo)
        return

    matches = await search_steam_games(cmd, limit=6)
    if not matches:
        await send_telegram_message(chat_id, "Игра не найдена в Steam. Попробуй точное название или ссылку.")
        return

    if len(matches) == 1 or matches[0]["name"].strip().lower() == cmd.lower():
        reply, photo = await build_game_summary(matches[0]["appid"])
        await send_telegram_message(chat_id, reply, photo_url=photo)
        return

    buttons = [
        [{"text": g["name"][:48], "callback_data": f"app:{g['appid']}"}]
        for g in matches
    ]
    await send_telegram_message(
        chat_id,
        f"Нашлось несколько игр по запросу «{html.escape(cmd)}». Выбери нужную:",
        reply_markup={"inline_keyboard": buttons},
    )


async def telegram_polling_loop() -> None:
    if not settings.telegram_bot_token:
        return

    offset = 0
    base = f"https://api.telegram.org/bot{settings.telegram_bot_token}"
    try:
        async with make_client(use_proxy=True, timeout=10.0) as client:
            await client.post(
                f"{base}/setMyCommands",
                json={
                    "commands": [
                        {"command": "deals", "description": "Вишлист: минимум SteamDB и ниже"},
                        {"command": "settings", "description": "Настройки уведомлений и частоты"},
                        {"command": "news", "description": "Проверить новости студий сейчас"},
                        {"command": "wishlist", "description": "Проверить цены списка желаемого"},
                        {"command": "help", "description": "Справка по боту"},
                    ]
                },
            )
    except Exception:
        pass

    while True:
        try:
            async with make_client(use_proxy=True, timeout=35.0) as client:
                resp = await client.get(
                    f"{base}/getUpdates",
                    params={"offset": offset, "timeout": 25},
                )
                resp.raise_for_status()
                updates = resp.json().get("result") or []

            for upd in updates:
                offset = max(offset, int(upd["update_id"]) + 1)

                cb = upd.get("callback_query")
                if cb:
                    cb_chat = str(((cb.get("message") or {}).get("chat") or {}).get("id") or "")
                    cb_data = str(cb.get("data") or "")
                    await answer_callback_query(str(cb.get("id") or ""))
                    if not cb_chat or (settings.telegram_chat_id and cb_chat != str(settings.telegram_chat_id)):
                        continue
                    if cb_data.startswith("set:"):
                        st = get_bot_settings()
                        if cb_data == "set:toggle_vo":
                            set_bot_setting("notify_voiceovers", "0" if st["notify_voiceovers"] == "1" else "1")
                        elif cb_data == "set:toggle_wl":
                            set_bot_setting("notify_wishlist", "0" if st["notify_wishlist"] == "1" else "1")
                        elif cb_data == "set:cycle_days":
                            nxt = {"7": "3", "3": "1", "1": "7"}.get(st["check_interval_days"], "7")
                            set_bot_setting("check_interval_days", nxt)
                        msg_text, markup = _build_settings_markup()
                        await send_telegram_message(cb_chat, msg_text, reply_markup=markup)
                    elif cb_data.startswith("deals:"):
                        try:
                            page_offset = int(cb_data.split(":", 1)[1])
                            cards, markup = await build_wishlist_deals_page(offset=page_offset, limit=DEALS_PAGE_SIZE)
                            await _send_cards(cb_chat, cards, last_reply_markup=markup)
                        except Exception as exc:
                            err_text = str(exc).strip() or type(exc).__name__
                            await send_telegram_message(cb_chat, f"Ошибка обработки: {err_text}")
                    elif cb_data.startswith("app:"):
                        try:
                            appid = int(cb_data.split(":", 1)[1])
                            reply, photo = await build_game_summary(appid)
                            await send_telegram_message(cb_chat, reply, photo_url=photo)
                        except Exception as exc:
                            err_text = str(exc).strip() or type(exc).__name__
                            await send_telegram_message(cb_chat, f"Ошибка обработки: {err_text}")
                    continue

                msg = upd.get("message") or {}
                chat_id = str((msg.get("chat") or {}).get("id") or "")
                text = str(msg.get("text") or "").strip()
                if not chat_id or not text:
                    continue
                if settings.telegram_chat_id and chat_id != str(settings.telegram_chat_id):
                    continue
                try:
                    await _handle_message(chat_id, text)
                except Exception as exc:
                    err_text = str(exc).strip() or type(exc).__name__
                    await send_telegram_message(chat_id, f"Ошибка обработки запроса: {err_text}")
        except asyncio.CancelledError:
            raise
        except Exception:
            await asyncio.sleep(5)


async def weekly_scheduler_loop() -> None:
    # Не нагружаем сервер при старте — первая плановая проверка через 6 часов
    await asyncio.sleep(6 * 60 * 60)
    while True:
        st = get_bot_settings()
        all_events: list[dict[str, Any]] = []
        try:
            gl_res = await sync_gameloc_unofficial(max_pages=2, stop_on_existing=True)
            all_events.extend(gl_res.get("events") or [])
        except Exception:
            pass

        try:
            await seed_from_stopgame(26346, "StopGame (фанатская)", check_missing_steam_audio=False, max_pages=1)
        except Exception:
            pass

        try:
            news_res = await check_studio_news()
            all_events.extend(news_res.get("events") or [])
        except Exception:
            pass

        if all_events and st.get("notify_voiceovers") == "1":
            try:
                await notify_voiceover_events(all_events[:15])
            except Exception:
                pass

        try:
            wl_res = await check_wishlist_records()
            if wl_res.get("alerts") and st.get("notify_wishlist") == "1":
                await notify_wishlist_alerts(wl_res["alerts"])
        except Exception:
            pass

        try:
            days = max(1, int(st.get("check_interval_days", "7")))
        except ValueError:
            days = 7
        await asyncio.sleep(days * 24 * 60 * 60)
