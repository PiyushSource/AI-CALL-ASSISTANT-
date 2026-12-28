"""Application configuration loaded from environment variables and .env."""

from functools import lru_cache
import os
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Server
    host: str = "0.0.0.0"
    port: int = 8000
    public_base_url: str = ""
    dashboard_api_key: str = ""

    # Gemini
    gemini_api_key: str = ""
    gemini_live_model: str = "gemini-2.5-flash-native-audio-preview-09-2025"
    gemini_text_model: str = "gemini-2.5-flash"
    gemini_voice_name: str = "Aoede"

    # Personal profile defaults
    owner_name: str = "Piyush"
    assistant_name: str = "Aria"
    default_availability_mode: str = "unavailable"
    default_away_reason: str = "I am currently unable to take your call."
    default_return_time: str = "later today"
    owner_phone_number: str = ""

    # Twilio
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_phone_number: str = ""
    validate_twilio_signature: bool = False

    # Exotel
    exotel_subdomain: str = "api.exotel.com"
    exotel_default_sample_rate: int = 16000

    # Storage
    database_path: str = "data/calls.db"

    @property
    def effective_public_base_url(self) -> str:
        """Return explicit PUBLIC_BASE_URL, or auto-detect Render/Railway URL."""
        if self.public_base_url.strip():
            return self.public_base_url.strip().rstrip("/")
        render_url = os.getenv("RENDER_EXTERNAL_URL", "").strip()
        if render_url:
            return render_url.rstrip("/")
        railway_domain = os.getenv("RAILWAY_PUBLIC_DOMAIN", "").strip()
        if railway_domain:
            return f"https://{railway_domain.rstrip('/')}"
        return ""

    @property
    def resolved_db_path(self) -> Path:
        path = Path(self.database_path)
        if not path.is_absolute():
            path = BASE_DIR / path
        path.parent.mkdir(parents=True, exist_ok=True)
        return path


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
