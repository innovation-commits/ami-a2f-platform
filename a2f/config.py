"""Runtime configuration. Values come from environment variables (or a local .env file).

On Vercel with a Marketplace Postgres (e.g. Neon) the provider injects DATABASE_URL (pooled) and
DATABASE_URL_UNPOOLED. If A2F_DATABASE_URL / A2F_DATABASE_OWNER_URL are not set explicitly they are derived:
  * owner URL  = DATABASE_URL_UNPOOLED (or POSTGRES_URL_NON_POOLING, or DATABASE_URL) — the provider's owner role
  * app URL    = DATABASE_URL (pooled) with the credentials swapped for the least-privilege role a2f_app,
                 whose password is A2F_APP_DB_PASSWORD (the bootstrap creates that role).
"""
import os
from functools import lru_cache
from urllib.parse import quote, urlsplit, urlunsplit

from pydantic_settings import BaseSettings, SettingsConfigDict

ENGINE_VERSION = "match-engine/1.0.0"
APP_VERSION = "0.2.0"

LOCAL_APP_URL = "postgresql+psycopg://a2f_app:devapp@127.0.0.1:5432/a2f"
LOCAL_OWNER_URL = "postgresql+psycopg://a2f_owner:devowner@127.0.0.1:5432/a2f"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="A2F_", env_file=".env", extra="ignore")

    database_url: str = ""
    database_owner_url: str = ""
    app_db_password: str = ""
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
    admin_email: str = ""
    admin_password: str = ""
    auto_bootstrap: bool = False
    smtp_url: str = ""
    slack_webhook_url: str = ""

    @property
    def is_production(self) -> bool:
        return self.env == "production"

    @property
    def serverless(self) -> bool:
        return bool(os.environ.get("VERCEL"))

    @property
    def secure_cookies(self) -> bool:
        return self.is_production or self.serverless


LIBPQ_PARAMS = {"sslmode", "sslrootcert", "channel_binding", "connect_timeout", "application_name", "options",
                "target_session_attrs", "gssencmode", "keepalives", "keepalives_idle"}


def sqlalchemy_url(url: str) -> str:
    """Normalise a provider URL for SQLAlchemy + psycopg. Drops query parameters libpq does not know
    (Supabase adds e.g. `supa=base-pooler.x`, which psycopg rejects)."""
    for p in ("postgres://", "postgresql://"):
        if url.startswith(p):
            url = "postgresql+psycopg://" + url[len(p):]
            break
    parts = urlsplit(url)
    if parts.query:
        kept = [q for q in parts.query.split("&") if q.split("=", 1)[0] in LIBPQ_PARAMS]
        url = urlunsplit((parts.scheme, parts.netloc, parts.path, "&".join(kept), parts.fragment))
    return url


def with_credentials(url: str, user: str, password: str) -> str:
    """Swap credentials. Supabase's shared pooler (*.pooler.supabase.com) identifies the project by a
    username suffix (`postgres.<project-ref>`), so the runtime role becomes `a2f_app.<project-ref>` there."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if host.endswith("pooler.supabase.com") and parts.username and "." in parts.username:
        user = f"{user}.{parts.username.split('.', 1)[1]}"
    if parts.port:
        host = f"{host}:{parts.port}"
    netloc = f"{quote(user, safe='')}:{quote(password, safe='')}@{host}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    env = os.environ
    provider_pooled = env.get("DATABASE_URL") or env.get("POSTGRES_URL")
    provider_owner = env.get("DATABASE_URL_UNPOOLED") or env.get("POSTGRES_URL_NON_POOLING") or provider_pooled
    if not s.database_owner_url:
        s.database_owner_url = sqlalchemy_url(provider_owner) if provider_owner else LOCAL_OWNER_URL
    if not s.database_url:
        if provider_pooled and s.app_db_password:
            s.database_url = with_credentials(sqlalchemy_url(provider_pooled), "a2f_app", s.app_db_password)
        else:
            s.database_url = LOCAL_APP_URL
    s.database_url = sqlalchemy_url(s.database_url)
    s.database_owner_url = sqlalchemy_url(s.database_owner_url)
    if (s.is_production or s.serverless) and s.secret_key.startswith("dev-only"):
        raise RuntimeError("A2F_SECRET_KEY must be set")
    return s
