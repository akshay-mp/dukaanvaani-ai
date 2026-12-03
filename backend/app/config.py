"""Application settings loaded from environment variables."""

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Central configuration for DukaanVaani AI backend."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Vertex AI / Google Cloud
    GOOGLE_GENAI_USE_VERTEXAI: bool = True
    GOOGLE_CLOUD_PROJECT: str = "retail-voice-hackathon"
    GOOGLE_CLOUD_LOCATION: str = "us-central1"
    VERTEX_LIVE_MODEL: str = "gemini-3.8-live"
    VERTEX_LIVE_FALLBACK_MODEL: str = "gemini-live-2.5-flash-native-audio"
    VERTEX_FAST_MODEL: str = "gemini-3.5-flash"
    VERTEX_TTS_MODEL: str = "gemini-3.8-flash-tts"
    VERTEX_FAST_LOCATION: str = "global"

    # Data, Storage & Governance
    FIRESTORE_DATABASE: str = "(default)"
    GCS_BUCKET_NAME: str = "dukaanvaani-intake-retail-voice-hackathon"
    MODEL_ARMOR_ENABLED: bool = True
    MODEL_ARMOR_LOCATION: str = "us-central1"
    MODEL_ARMOR_TEMPLATE_ID: str = "dukaanvaani-guard"
    USE_MOCK_DB: bool = True

    # Guardrails & Cost Circuit Breakers
    MAX_CLEARANCE_DISCOUNT_PCT: int = 25
    MAX_LIVE_SESSION_SECONDS: int = 300
    MAX_CONCURRENT_LIVE_SESSIONS: int = 3
    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_GENERAL_PER_MIN: int = 120
    RATE_LIMIT_AI_PER_MIN: int = 20
    MAX_DAILY_AI_CALLS: int = 500
    MAX_UPLOAD_BYTES: int = 5 * 1024 * 1024
    MAX_BATCH_PHOTOS: int = 10

    # WhatsApp Cloud API / Simulator
    WHATSAPP_SIMULATOR_MODE: bool = True
    WHATSAPP_API_TOKEN: str = ""
    WHATSAPP_PHONE_NUMBER_ID: str = ""
    WHATSAPP_VERIFY_TOKEN: str = "dukaanvaani_verify"
    WHATSAPP_APP_SECRET: str = ""


@lru_cache
def get_settings() -> Settings:
    """Return cached settings instance."""
    return Settings()
