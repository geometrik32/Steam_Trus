from datetime import datetime, timedelta, timezone

from ..db import get_conn, get_markup_percent, utc_now_iso
from .http_client import make_client

CBR_URL = "https://www.cbr-xml-daily.ru/daily_json.js"
CACHE_TTL_HOURS = 12


async def get_kzt_to_rub_rate(force_refresh: bool = False) -> dict:
    markup_percent = get_markup_percent()

    if not force_refresh:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT rate, source, fetched_at FROM exchange_rates WHERE pair = 'KZT_RUB'"
            ).fetchone()
            if row:
                fetched_at = datetime.fromisoformat(row["fetched_at"])
                if datetime.now(timezone.utc) - fetched_at < timedelta(hours=CACHE_TTL_HOURS):
                    base_rate = float(row["rate"])
                    return _format_rate(base_rate, markup_percent, row["source"], row["fetched_at"])

    async with make_client(use_proxy=False, timeout=10.0) as client:
        resp = await client.get(CBR_URL)
        resp.raise_for_status()
        data = resp.json()

    kzt = data["Valute"]["KZT"]
    base_rate = float(kzt["Value"]) / float(kzt["Nominal"])
    now = utc_now_iso()

    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO exchange_rates (pair, rate, source, fetched_at)
            VALUES ('KZT_RUB', ?, 'CBR', ?)
            ON CONFLICT(pair) DO UPDATE SET
                rate = excluded.rate,
                source = excluded.source,
                fetched_at = excluded.fetched_at
            """,
            (base_rate, now),
        )

    return _format_rate(base_rate, markup_percent, "CBR", now)


def _format_rate(base_rate: float, markup_percent: float, source: str, fetched_at: str) -> dict:
    effective_rate = base_rate * (1.0 + markup_percent / 100.0)
    return {
        "pair": "KZT_RUB",
        "base_rate": round(base_rate, 6),
        "markup_percent": markup_percent,
        "effective_rate": round(effective_rate, 6),
        "source": source,
        "fetched_at": fetched_at,
    }


def convert_kzt_to_rub(kzt_amount: float, effective_rate: float) -> int:
    return int(round(kzt_amount * effective_rate))
