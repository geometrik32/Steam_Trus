import os
from pathlib import Path


def _load_dotenv() -> None:
    for candidate in (Path.cwd() / ".env", Path(__file__).resolve().parents[2] / ".env"):
        if candidate.is_file():
            for line in candidate.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                os.environ.setdefault(key, value)
            break


_load_dotenv()


class Settings:
    def __init__(self) -> None:
        self.port: int = int(os.getenv("PORT", "8080"))
        self.data_dir: Path = Path(os.getenv("DATA_DIR", "./data")).resolve()
        self.db_path: Path = self.data_dir / "steam_hub.db"
        self.default_kzt_markup_percent: float = float(
            os.getenv("DEFAULT_KZT_MARKUP_PERCENT", "5.0")
        )
        self.proxy_url: str = os.getenv("PROXY_URL", "").strip()
        self.itad_api_key: str = os.getenv("ITAD_API_KEY", "").strip()
        self.telegram_bot_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        self.telegram_chat_id: str = os.getenv("TELEGRAM_CHAT_ID", "").strip()
        self.steam_id: str = os.getenv("STEAM_ID", "").strip()
        self.llm_api_key: str = os.getenv("LLM_API_KEY", "").strip()
        self.llm_provider: str = os.getenv("LLM_PROVIDER", "google").strip().lower()


settings = Settings()
