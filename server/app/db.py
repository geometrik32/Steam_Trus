import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

from .config import settings

REMOVE_STUDIOS = (
    "Shimon",
    "Blue Pea",
    "Flarrow Films",
    "Amber",
    "SKETCHES",
    "Orta Dub",
    "EnterTorMent",
    "RavenCat",
    "AniLibria",
)

STARTER_STUDIOS = [
    ("GamesVoice", "https://www.gamesvoice.ru/", "gamesvoiceru", 1),
    ("Mechanics VoiceOver", "https://vk.com/mvo_team", "rg_mvo", 1),
    ("COOL-GAMES", "https://cool-games.info/", "coolgames_studio", 1),
    ("ElikaStudio", "https://vk.com/elikastudio", "elikastudio_live", 1),
    ("Designer Team", "https://vk.com/teamdescom", "", 1),
    ("R.G. DualShock", "https://vk.com/rgdshock", "RGDShock", 1),
    ("CGInfo", "https://vk.com/cginfo", "", 1),
    ("The Bullfinch Team", "https://vk.com/thebullfinchteam", "TheBullfinchTeam", 1),
    ("Piligrim Voice", "https://vk.com/piligrim_voice", "PiligrimVoice", 1),
    ("VoicePlay", "https://vk.com/voiceplay_games", "voiceplay_studios", 1),
    ("Chpok Street", "https://vk.com/chpok_street", "cpok_street", 1),
    ("Inter-Voice", "https://vk.com/inter_voice", "", 1),
    ("Team Raccoon", "https://vk.com/teamraccoon", "", 1),
    ("SHIZA Project", "https://shizaproject.com/", "", 1),
    ("Реплика", "", "", 1),
    ("Eloquence Studio", "https://eloquence-studio.ru/", "", 1),
    ("Voice of Folk", "https://vk.com/club228769189", "", 1),
    ("NikiStudio", "https://nikistudio.ru/", "", 1),
    ("Dark Sonic & Co.", "https://vk.com/dark_sonic_co", "dark_sonic_co", 1),
    ("Студия Пазл", "https://vk.com/puzzle.studio", "mystudiopazzle", 1),
    ("KrakenVO", "https://vk.com/krakenvo", "", 1),
    ("FreedomHellVOICE", "https://freedomhellvoice.ru/", "", 1),
    ("LapkiDub Studio", "https://vk.com/lapkidub", "", 1),
    ("Saint-Sound", "https://vk.com/saint_sound", "", 1),
    ("SunDub", "https://vk.com/sundub", "", 1),
    ("DubClub Games", "https://vk.com/dubclub_anime", "dubclub_online", 1),
    ("What If?", "https://whatif.one/", "", 1),
]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init_db() -> None:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    with get_conn() as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")

        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS studios (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                website_url TEXT NOT NULL DEFAULT '',
                telegram_channel TEXT NOT NULL DEFAULT '',
                last_post_id INTEGER NOT NULL DEFAULT 0,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS voiceovers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                steam_appid INTEGER NOT NULL,
                game_name TEXT NOT NULL,
                studio_id INTEGER NOT NULL REFERENCES studios(id) ON DELETE CASCADE,
                status TEXT NOT NULL CHECK(status IN ('in_progress', 'released')),
                download_url TEXT NOT NULL DEFAULT '',
                cover_url TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                UNIQUE(steam_appid, studio_id)
            );

            CREATE INDEX IF NOT EXISTS idx_voiceovers_appid ON voiceovers(steam_appid);
            CREATE INDEX IF NOT EXISTS idx_voiceovers_status ON voiceovers(status);

            CREATE TABLE IF NOT EXISTS exchange_rates (
                pair TEXT PRIMARY KEY,
                rate REAL NOT NULL,
                source TEXT NOT NULL,
                fetched_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS wishlist_price_history (
                steam_appid INTEGER PRIMARY KEY,
                game_name TEXT NOT NULL,
                best_steam_kzt REAL,
                best_steam_rub REAL,
                itad_low_kzt REAL,
                best_plati_rub REAL,
                best_ggsel_rub REAL,
                current_steam_kzt REAL,
                current_steam_rub REAL,
                current_steam_discount INTEGER NOT NULL DEFAULT 0,
                current_plati_rub REAL,
                current_ggsel_rub REAL,
                current_plati_url TEXT NOT NULL DEFAULT '',
                current_ggsel_url TEXT NOT NULL DEFAULT '',
                current_best_offer_url TEXT NOT NULL DEFAULT '',
                current_best_offer_market TEXT NOT NULL DEFAULT '',
                last_notified_price_rub REAL,
                last_notified_at TEXT,
                cover_url TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS steam_app_languages (
                steam_appid INTEGER PRIMARY KEY,
                has_ru_audio INTEGER NOT NULL DEFAULT 0,
                has_ru_text INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'ok',
                checked_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS itad_game_cache (
                steam_appid INTEGER PRIMARY KEY,
                itad_id TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS hltb_cache (
                steam_appid INTEGER PRIMARY KEY,
                hltb_id INTEGER,
                title TEXT NOT NULL DEFAULT '',
                main_story REAL,
                main_extras REAL,
                completionist REAL,
                hltb_url TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'ok',
                checked_at TEXT NOT NULL
            );
            """
        )

        now = utc_now_iso()
        for k, v in (
            ("kzt_markup_percent", str(settings.default_kzt_markup_percent)),
            ("notify_voiceovers", "1"),
            ("notify_wishlist", "1"),
            ("check_interval_days", "7"),
        ):
            conn.execute(
                """
                INSERT OR IGNORE INTO app_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                """,
                (k, v, now),
            )

        for name in REMOVE_STUDIOS:
            conn.execute("DELETE FROM studios WHERE name = ?", (name,))

        # Убираем неверные/дублирующие Telegram-каналы у существующих студий
        conn.execute("UPDATE studios SET telegram_channel = '' WHERE name IN ('Team Raccoon', 'Inter-Voice', 'SHIZA Project') AND telegram_channel IN ('rg_mvo', 'Inter_Voice_ru', 'shizaproject')")

        for name, website, tg, active in STARTER_STUDIOS:
            conn.execute(
                """
                INSERT OR IGNORE INTO studios (name, website_url, telegram_channel, active, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (name, website, tg, active, now),
            )
            if tg:
                conn.execute(
                    "UPDATE studios SET telegram_channel = ? WHERE name = ? AND telegram_channel = ''",
                    (tg, name),
                )
            if website:
                conn.execute(
                    "UPDATE studios SET website_url = ? WHERE name = ? AND website_url = ''",
                    (website, name),
                )

        # Мягкая миграция: добавляем недостающие колонки в существующие таблицы
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(studios)").fetchall()]
        if "last_post_id" not in cols:
            conn.execute("ALTER TABLE studios ADD COLUMN last_post_id INTEGER NOT NULL DEFAULT 0")
        v_cols = [r["name"] for r in conn.execute("PRAGMA table_info(voiceovers)").fetchall()]
        if "cover_url" not in v_cols:
            conn.execute("ALTER TABLE voiceovers ADD COLUMN cover_url TEXT NOT NULL DEFAULT ''")
        w_cols = [r["name"] for r in conn.execute("PRAGMA table_info(wishlist_price_history)").fetchall()]
        if "cover_url" not in w_cols:
            conn.execute("ALTER TABLE wishlist_price_history ADD COLUMN cover_url TEXT NOT NULL DEFAULT ''")
        for col_name, col_def in (
            ("current_steam_kzt", "REAL"),
            ("current_steam_rub", "REAL"),
            ("current_steam_discount", "INTEGER NOT NULL DEFAULT 0"),
            ("current_plati_rub", "REAL"),
            ("current_ggsel_rub", "REAL"),
            ("current_plati_url", "TEXT NOT NULL DEFAULT ''"),
            ("current_ggsel_url", "TEXT NOT NULL DEFAULT ''"),
            ("current_best_offer_url", "TEXT NOT NULL DEFAULT ''"),
            ("current_best_offer_market", "TEXT NOT NULL DEFAULT ''"),
        ):
            if col_name not in w_cols:
                conn.execute(f"ALTER TABLE wishlist_price_history ADD COLUMN {col_name} {col_def}")


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(settings.db_path, timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_markup_percent() -> float:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = 'kzt_markup_percent'"
        ).fetchone()
        if row:
            try:
                return float(row["value"])
            except ValueError:
                pass
    return settings.default_kzt_markup_percent


def set_markup_percent(value: float) -> float:
    clamped = max(0.0, min(50.0, round(float(value), 2)))
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO app_settings (key, value, updated_at)
            VALUES ('kzt_markup_percent', ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (str(clamped), utc_now_iso()),
        )
    return clamped


def get_bot_settings() -> dict[str, str]:
    defaults = {
        "notify_voiceovers": "1",
        "notify_wishlist": "1",
        "check_interval_days": "7",
    }
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT key, value FROM app_settings WHERE key IN ('notify_voiceovers', 'notify_wishlist', 'check_interval_days')"
        ).fetchall()
    for r in rows:
        defaults[r["key"]] = r["value"]
    return defaults


def set_bot_setting(key: str, value: str) -> None:
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO app_settings (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (key, value, utc_now_iso()),
        )
