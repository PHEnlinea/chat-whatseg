from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent.parent


def load_env_file() -> None:
    env_path = BASE_DIR / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "y", "on"}


def env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    app_name: str
    host: str
    port: int
    db_path: Path
    whatsapp_dry_run: bool
    whatsapp_graph_version: str
    whatsapp_phone_number_id: str
    whatsapp_business_account_id: str
    whatsapp_access_token: str
    whatsapp_webhook_verify_token: str
    whatsapp_bridge_url: str
    whatsapp_bridge_token: str
    app_ingest_token: str
    campaign_batch_limit: int
    require_approved_template_for_campaigns: bool
    ai_provider: str
    ai_api_key: str
    ai_model: str
    ai_base_url: str
    ai_timeout_seconds: int
    ai_image_provider: str
    ai_image_model: str
    ai_image_base_url: str
    ai_image_size: str
    ai_transcription_provider: str
    ai_transcription_model: str
    ai_transcription_base_url: str

    @property
    def whatsapp_configured(self) -> bool:
        return bool(self.whatsapp_phone_number_id and self.whatsapp_access_token)


def load_settings() -> Settings:
    load_env_file()
    db_path = Path(os.getenv("APP_DB_PATH", str(BASE_DIR / "data" / "app.sqlite3")))
    if not db_path.is_absolute():
        db_path = BASE_DIR / db_path

    return Settings(
        app_name=os.getenv("APP_NAME", "Conecta Suite"),
        host=os.getenv("APP_HOST", "127.0.0.1"),
        port=env_int("APP_PORT", 8010),
        db_path=db_path,
        whatsapp_dry_run=env_bool("WHATSAPP_DRY_RUN", True),
        whatsapp_graph_version=os.getenv("WHATSAPP_GRAPH_VERSION", "v23.0"),
        whatsapp_phone_number_id=os.getenv("WHATSAPP_PHONE_NUMBER_ID", ""),
        whatsapp_business_account_id=os.getenv("WHATSAPP_BUSINESS_ACCOUNT_ID", ""),
        whatsapp_access_token=os.getenv("WHATSAPP_ACCESS_TOKEN", ""),
        whatsapp_webhook_verify_token=os.getenv(
            "WHATSAPP_WEBHOOK_VERIFY_TOKEN", "change-me"
        ),
        whatsapp_bridge_url=os.getenv("WHATSAPP_BRIDGE_URL", "http://127.0.0.1:3025"),
        whatsapp_bridge_token=os.getenv(
            "WHATSAPP_BRIDGE_TOKEN", "change-me-local-token"
        ),
        app_ingest_token=os.getenv("APP_INGEST_TOKEN", "change-me-local-token"),
        campaign_batch_limit=env_int("CAMPAIGN_BATCH_LIMIT", 50),
        require_approved_template_for_campaigns=env_bool(
            "REQUIRE_APPROVED_TEMPLATE_FOR_CAMPAIGNS", True
        ),
        ai_provider=os.getenv("AI_PROVIDER", "ollama").strip().lower() or "ollama",
        ai_api_key=os.getenv("OPENAI_API_KEY", ""),
        ai_model=os.getenv("AI_MODEL", "llama3.2:3b"),
        ai_base_url=os.getenv("AI_BASE_URL", "http://127.0.0.1:11434"),
        ai_timeout_seconds=env_int("AI_TIMEOUT_SECONDS", 30),
        ai_image_provider=os.getenv("AI_IMAGE_PROVIDER", "disabled").strip().lower()
        or "disabled",
        ai_image_model=os.getenv("AI_IMAGE_MODEL", "gpt-image-1"),
        ai_image_base_url=os.getenv("AI_IMAGE_BASE_URL", "https://api.openai.com/v1"),
        ai_image_size=os.getenv("AI_IMAGE_SIZE", "1024x1024"),
        ai_transcription_provider=os.getenv(
            "AI_TRANSCRIPTION_PROVIDER", "disabled"
        ).strip().lower()
        or "disabled",
        ai_transcription_model=os.getenv("AI_TRANSCRIPTION_MODEL", "whisper-1"),
        ai_transcription_base_url=os.getenv(
            "AI_TRANSCRIPTION_BASE_URL", "https://api.openai.com/v1"
        ),
    )
