import json
import re
from typing import Any
from urllib.parse import quote

from .http_client import make_client

# Жёсткий стоп-лист мусора: аккаунты, офлайн-активации, аренда, консоли, DLC и прочее
EXCLUDE_PATTERNS = [
    r"\bофф?лайн\b",
    r"\boffline\b",
    r"\bаккаунт\w*\b",
    r"\baccount\w*\b",
    r"\bаренд\w*\b",
    r"\brent(al)?\b",
    r"\bобщий\b",
    r"\bshared\b",
    r"\bxbox\b",
    r"\bps[345]\b",
    r"\bplaystation\b",
    r"\bswitch\b",
    r"\bnintendo\b",
    r"\bepic\s*games\b",
    r"\begs\b",
    r"\buplay\b",
    r"\bubisoft\s*connect\b",
    r"\bea\s*app\b",
    r"\borigin\b",
    r"\bgog\b",
    r"\bwindows\s*store\b",
    r"\bmicrosoft\s*(store|пк|pc)\b",
    r"\bключ\w*\s*microsoft\b",
    r"\bbethesda(\.net)?\b",
    r"\brockstar\s*(games|launcher)\b",
    r"\bsocial\s*club\b",
    r"\bbattle\.net\b",
    r"\bpsn\b",
    r"\bapp\s*store\b",
    r"\bgoogle\s*play\b",
    r"\bgame\s*pass\b",
    r"\bsoundtrack\b",
    r"\bсаундтрек\b",
    r"\bartbook\b",
    r"\bартбук\b",
    r"\bost\b",
    r"\bdlc\b",
    r"\bдополнени\w*\b",
    r"\bseason\s*pass\b",
    r"\bпополнени\w*\b",
    r"\bсмена\s*регион\w*\b",
    r"\bперевод\s*аккаунт\w*\b",
    r"\bрф\s*только\b",
    r"\bonly\s*ru\b",
    r"\bтолько\s*рф\b",
    r"\bтолько\s*росси\w*\b",
    r"\bтурци\w*\s*только\b",
    r"\bтолько\s*украин\w*\b",
    r"\bua\s*only\b",
    r"\btr\s*only\b",
    r"\bаргентин\w*\s*только\b",
    r"\bактивац\w*\s*на\s*ваш\s*аккаунт\b",
    r"\bпокупк\w*\s*на\s*ваш\s*аккаунт\b",
    r"\bвход\s*в\s*аккаунт\b",
    r"\bна\s*ваш\s*аккаунт\b",
    r"\bsteam\s*guard\b",
    r"\bстим\s*гвард\b",
    r"\bсемейный\s*доступ\b",
    r"\bfamily\s*shar",
    r"\bлогин\s*и\s*парол",
    r"\bдоступ\s*к\s*игр",
    r"\bоффлайн\b",
    r"\bавтоактивац\w*\b",
]
EXCLUDE_RE = re.compile("|".join(EXCLUDE_PATTERNS), re.IGNORECASE)

# Для Plati.Market требуем явное указание ключа или гифта (иначе пролезают общие аккаунты вида "🔥STEAM🔥")
KEY_OR_GIFT_RE = re.compile(
    r"\b(ключ\w*|key|cd-?key|gift|гифт\w*)\b", re.IGNORECASE
)
# Явное упоминание Steam в названии (чтобы не пролезали ключи для Microsoft Store, EGS и т.д. с общим заголовком)
STEAM_RE = re.compile(r"\b(steam|стим)\w*\b", re.IGNORECASE)

# Признаки неподходящего региона (только РФ/Россия без СНГ/КЗ/Мир и не "кроме РФ")
RU_MENTION_RE = re.compile(r"\b(росси\w*|рф|ru)\b", re.IGNORECASE)
EXCEPT_RU_RE = re.compile(r"(кроме\s*(рф|росси)|except\s*ru|без\s*(рф|росси))", re.IGNORECASE)

# Признаки неподходящего региона (если явно указано "только X" без KZ/CIS/Global/Мир)
KZ_FRIENDLY_RE = re.compile(
    r"(кз|kz|казахстан|kazakhstan|снг|cis|мир|world|global|row|region\s*free|весь\s*мир|все\s*страны|all\s*region)",
    re.IGNORECASE,
)


# Служебные слова маркетплейсов, которые не относятся к названию самой игры
NOISE_TOKENS = {
    "steam", "стим", "key", "ключ", "ключи", "gift", "гифт", "подарок", "cd",
    "pc", "пк", "win", "global", "row", "world", "мир", "весь", "cis", "снг",
    "kz", "кз", "казахстан", "kazakhstan", "ru", "рф", "россия", "ua", "украина",
    "ukraina", "in", "индия", "tr", "турция", "ar", "аргентина", "eu", "us",
    "region", "free", "auto", "авто", "автодоставка", "автовыдача", "быстро",
    "моментально", "мгновенно", "официальный", "лицензия", "license", "game",
    "edition", "издание", "deluxe", "gold", "ultimate", "complete", "goty",
    "definitive", "standard", "стандарт", "выбор", "издания", "cashback",
    "скидка", "бонус", "кроме", "без", "для", "все", "all", "regions", "на",
    "аккаунт", "ваш", "отправка", "ботом", "бот", "24",
}


def _clean_search_query(game_name: str) -> str:
    """Убирает символы торговых марок (™, ®, ©) и двоеточия, мешающие поиску на маркетплейсах."""
    cleaned = re.sub(r"[™®©:]+", " ", game_name)
    return " ".join(cleaned.split())


def _normalize_tokens(text: str) -> list[str]:
    clean = re.sub(r"[^a-zA-Zа-яА-Я0-9]+", " ", text.lower())
    return [t for t in clean.split() if len(t) >= 2 or t.isdigit()]


def _title_matches_game(listing_title: str, game_name: str) -> bool:
    game_tokens = _normalize_tokens(game_name)
    if not game_tokens:
        return True
    listing_tokens = _normalize_tokens(listing_title)
    listing_set = set(listing_tokens)

    # Все слова названия игры (и особенно цифры вроде "2") должны присутствовать
    for tok in game_tokens:
        if tok not in listing_set:
            return False

    # Проверяем, что фраза названия игры встречается подряд (для названий из 2+ слов)
    if len(game_tokens) >= 2:
        joined_game = " ".join(game_tokens)
        joined_listing = " ".join(listing_tokens)
        if joined_game not in joined_listing:
            return False

    # Отсекаем другие игры с похожим словом (напр. Hordes of Hunger, Fear & Hunger 2 при поиске Hunger)
    game_set = set(game_tokens)
    extra_meaningful = [
        t for t in listing_tokens
        if t not in game_set and t not in NOISE_TOKENS
    ]
    max_extra = 0 if len(game_tokens) <= 2 else 1
    if len(extra_meaningful) > max_extra:
        return False

    return True


def _is_ru_only(title: str) -> bool:
    if KZ_FRIENDLY_RE.search(title) or EXCEPT_RU_RE.search(title):
        return False
    return bool(RU_MENTION_RE.search(title))


def _is_valid_offer(title: str, game_name: str, description: str = "") -> bool:
    if not _title_matches_game(title, game_name):
        return False
    if EXCLUDE_RE.search(title):
        return False
    if _is_ru_only(title):
        return False
    # В описании проверяем самые жёсткие стоп-слова (офлайн-активация, общий аккаунт, аренда, Steam Guard, сторонние лаунчеры)
    if description and re.search(
        r"\b(офф?лайн[\s-]*активац|общий\s*аккаунт|аренд[ау]|offline\s*activation|shared\s*account|steam\s*guard|логин\s*и\s*парол|microsoft\s*store|windows\s*store|epic\s*games|ubisoft\s*connect|ea\s*app|gog|xbox|playstation)\b",
        description,
        re.IGNORECASE,
    ):
        return False
    return True


def _detect_offer_kind(title: str, content_type_id: int | None = None) -> str:
    low = title.lower()
    if content_type_id == 2 or "ключ" in low or "key" in low:
        return "Ключ Steam"
    if content_type_id == 48 or "gift" in low or "гифт" in low:
        return "Steam Gift"
    return "Steam"


async def search_plati(game_name: str, limit: int = 8) -> list[dict[str, Any]]:
    clean_name = _clean_search_query(game_name)
    query = f"{clean_name} steam"
    url = f"https://plati.io/api/search.ashx?query={quote(query)}&pagesize=35&response=json"

    async with make_client(use_proxy=False, timeout=12.0) as client:
        resp = await client.get(url, headers={"Accept": "application/json"})
        resp.raise_for_status()
        data = resp.json()

    offers: list[dict[str, Any]] = []
    for item in data.get("items") or []:
        title = str(item.get("name") or "").strip()
        desc = str(item.get("description") or "")
        price_rur = item.get("price_rur")
        if not title or price_rur is None:
            continue
        try:
            price = float(price_rur)
        except (TypeError, ValueError):
            continue
        if price <= 0:
            continue

        if not _is_valid_offer(title, game_name, desc):
            continue
        if not KEY_OR_GIFT_RE.search(title):
            continue
        if not STEAM_RE.search(title):
            continue

        offers.append(
            {
                "market": "Plati.Market",
                "title": title,
                "kind": _detect_offer_kind(title),
                "price_rub": int(round(price)),
                "seller": str(item.get("seller_name") or ""),
                "seller_rating": round(float(item.get("seller_rating") or 0), 1),
                "sales": int(item.get("numsold") or 0),
                "kz_friendly": bool(KZ_FRIENDLY_RE.search(title)),
                "url": str(item.get("url") or f"https://plati.market/itm/{item.get('id')}"),
            }
        )

    offers.sort(key=lambda x: (x["price_rub"], -x["seller_rating"]))
    return offers[:limit]


async def search_ggsel(game_name: str, limit: int = 8) -> list[dict[str, Any]]:
    clean_name = _clean_search_query(game_name)
    url = f"https://ggsel.net/search/{quote(f'{clean_name} steam')}"
    async with make_client(use_proxy=False, timeout=12.0) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        html = resp.text

    marker = '"data":[{"id_goods":'
    idx = html.find(marker)
    if idx == -1:
        return []

    start = idx + len('"data":')
    decoder = json.JSONDecoder()
    try:
        raw_items, _ = decoder.raw_decode(html, start)
    except json.JSONDecodeError:
        return []

    offers: list[dict[str, Any]] = []
    for item in raw_items:
        if not item.get("is_active", True):
            continue
        # На GGSEL: content_type_id=2 — ключи, 48 — Steam Gift; 31 — офлайн/аккаунты, 33 — Xbox, 1 — PS
        ct = item.get("content_type_id")
        if ct not in (2, 48):
            continue

        title = str(item.get("name") or "").strip()
        price_raw = item.get("price_wmr")
        if not title or price_raw is None:
            continue
        try:
            price = float(price_raw)
        except (TypeError, ValueError):
            continue
        if price <= 0:
            continue

        if not _is_valid_offer(title, game_name):
            continue
        # Обычные ключи (content_type_id=2) на GGSEL общие для всех платформ — требуем явное упоминание Steam в названии
        if ct == 2 and not STEAM_RE.search(title):
            continue

        slug = str(item.get("url") or item.get("id_goods"))
        offers.append(
            {
                "market": "GGSEL",
                "title": title,
                "kind": _detect_offer_kind(title, ct),
                "price_rub": int(round(price)),
                "seller": "",
                "seller_rating": 0.0,
                "sales": int(item.get("cnt_sell") or 0),
                "kz_friendly": bool(KZ_FRIENDLY_RE.search(title)),
                "url": f"https://ggsel.net/catalog/product/{slug}",
            }
        )

    offers.sort(key=lambda x: (x["price_rub"], -x["sales"]))
    return offers[:limit]


async def search_all_markets(game_name: str, per_market_limit: int = 5) -> dict[str, Any]:
    plati_offers: list[dict[str, Any]] = []
    ggsel_offers: list[dict[str, Any]] = []
    errors: list[str] = []

    try:
        plati_offers = await search_plati(game_name, limit=per_market_limit)
    except Exception as exc:
        errors.append(f"Plati.Market: {exc}")

    try:
        ggsel_offers = await search_ggsel(game_name, limit=per_market_limit)
    except Exception as exc:
        errors.append(f"GGSEL: {exc}")

    combined = sorted(plati_offers + ggsel_offers, key=lambda x: x["price_rub"])
    return {
        "offers": combined,
        "best_plati_rub": plati_offers[0]["price_rub"] if plati_offers else None,
        "best_ggsel_rub": ggsel_offers[0]["price_rub"] if ggsel_offers else None,
        "best_plati_url": plati_offers[0]["url"] if plati_offers else "",
        "best_ggsel_url": ggsel_offers[0]["url"] if ggsel_offers else "",
        "best_overall_rub": combined[0]["price_rub"] if combined else None,
        "errors": errors,
    }
