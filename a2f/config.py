"""Runtime configuration. Values come from environment variables (or a local .env file)."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

ENGINE_VERSION = "match-engine/1.0.0"
APP_VERSION = "0.1.0"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="A2F_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://a2f_app:devapp@127.0.0.1:5432/a2f"
    database_owner_url: str = "postgresql+psycopg://a2f_owner:devowner@127.0.0.1:5432/a2f"
    secret_key: str = "dev-only-secret-change-me"
    env: str = "dev"

    crawler_user_agent: str = "AMI-A2F-Monitor/0.1 (+contact: set-a-monitored-address)"
    crawler_timeout_seconds: float = 20.0
    crawler_max_bytes: int = 2_000_000

    stale_days_call: int = 30
    stale_days_product: int = 90
    stale_days_institution: int = 180
    closing_soon_days: int = 45

    demo_password: str = ""
    smtp_url: str = ""
    slack_webhook_url: str = ""

    @property
    def is_production(self) -> bool:
        return self.env == "production"


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    if s.is_production and s.secret_key.startswith("dev-only"):
        raise RuntimeError("A2F_SECRET_KEY must be set in production")
    return s
