"""
Application configuration.

Loads settings from environment variables (via a .env file in development).
Uses PostgreSQL when DATABASE_URL is provided, and falls back to a local
SQLite file so the project runs anywhere with zero setup (smoke tests, demos).

--- EXTENSION POINTS ---
# STRIPE BILLING: add STRIPE_SECRET_KEY / STRIPE_WEBHOOK_SECRET here later.
# API KEYS: add a PUBLIC_API_KEY_SALT for hashing customer-facing API keys.
# WHITE-LABEL: add a DEFAULT_BRAND_DOMAIN / CDN_BASE_URL for custom domains.
"""
import os
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = os.path.abspath(os.path.dirname(os.path.dirname(__file__)))


def _normalize_db_url(url: str) -> str:
    """
    Heroku/Render and some providers hand out 'postgres://' URLs, but
    SQLAlchemy + psycopg2 expects 'postgresql+psycopg2://'. Normalize here so
    the same env var works everywhere.
    """
    if not url:
        return url
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql://", 1)
    if url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg2://", 1)
    return url


class Config:
    # --- Core Flask ---
    # A stable, secret value signs session cookies. Keep it out of source
    # control and identical across restarts (rotating it logs everyone out).
    # Generate one with:  python -c "import secrets; print(secrets.token_hex(32))"
    _DEV_SECRET = "dev-secret-change-me-in-production"
    # Placeholders that must never reach production (the .env.example default and
    # the in-code fallback). Checked by ProductionConfig's guard below.
    _INSECURE_SECRETS = {_DEV_SECRET, "change-me-to-a-long-random-string", ""}
    SECRET_KEY = os.environ.get("SECRET_KEY", _DEV_SECRET)

    # --- Reverse-proxy trust ---
    # 1 when the app runs behind a TLS-terminating proxy (all managed hosts).
    # Enables ProxyFix so HTTPS URLs and client IPs are correct. See __init__.py.
    TRUST_PROXY = os.environ.get("TRUST_PROXY", "0") == "1"

    # --- Database ---
    # If DATABASE_URL is set we use Postgres; otherwise fall back to SQLite.
    _raw_db_url = os.environ.get("DATABASE_URL", "").strip()
    if _raw_db_url:
        SQLALCHEMY_DATABASE_URI = _normalize_db_url(_raw_db_url)
    else:
        SQLALCHEMY_DATABASE_URI = "sqlite:///" + os.path.join(BASE_DIR, "tagtical.db")

    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_pre_ping": True,  # recycle dead connections (matters for Postgres)
    }

    # --- Privacy / analytics ---
    # Salt used to hash IP addresses. We NEVER store raw IPs. Rotate carefully:
    # changing this breaks unique-visitor continuity for historical rows.
    IP_HASH_SALT = os.environ.get("IP_HASH_SALT", "dev-ip-salt-change-me")

    # Session cookie hardening. Set SESSION_COOKIE_SECURE=1 behind HTTPS.
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.environ.get("SESSION_COOKIE_SECURE", "0") == "1"


class DevelopmentConfig(Config):
    DEBUG = True


class ProductionConfig(Config):
    DEBUG = False
    SESSION_COOKIE_SECURE = True
    # A managed host always sits behind a proxy; default it on in production so
    # you don't have to remember the TRUST_PROXY env var. Override with
    # TRUST_PROXY=0 only if you terminate TLS in the app itself (uncommon).
    TRUST_PROXY = os.environ.get("TRUST_PROXY", "1") == "1"

    def __init__(self):
        # Fail fast rather than silently sign cookies with a public default.
        if self.SECRET_KEY in self._INSECURE_SECRETS:
            raise RuntimeError(
                "SECRET_KEY is unset or still a placeholder but FLASK_CONFIG="
                "production. Set a real SECRET_KEY env var before deploying. "
                'Generate one with: python -c "import secrets; '
                'print(secrets.token_hex(32))"'
            )


config_by_name = {
    "development": DevelopmentConfig,
    "production": ProductionConfig,
    "default": DevelopmentConfig,
}
