import os
import secrets
from dotenv import load_dotenv

load_dotenv()

def normalize_database_uri(uri):
    if uri.startswith(("postgres://", "postgresql://")):
        _, _, connection = uri.partition("://")
        return f"postgresql+psycopg2://{connection}"
    return uri


class Config:
    SQLALCHEMY_DATABASE_URI = normalize_database_uri(
        os.getenv("DATABASE_URL", "")
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SECRET_KEY = os.getenv("SECRET_KEY")
    PRODUCTION = bool(os.getenv("RENDER")) or os.getenv(
        "ENVIRONMENT", ""
    ).lower() == "production"
    if not SECRET_KEY:
        if PRODUCTION:
            raise RuntimeError("Configura SECRET_KEY como variable de entorno.")
        SECRET_KEY = secrets.token_hex(32)
    ENABLE_CONTRACTOR_REGISTRATION = os.getenv(
        "ENABLE_CONTRACTOR_REGISTRATION", "true"
    ).lower() == "true"
    BREVO_API_KEY = os.getenv("BREVO_API_KEY")
    MAIL_FROM_EMAIL = os.getenv("MAIL_FROM_EMAIL")
    MAIL_FROM_NAME = os.getenv("MAIL_FROM_NAME", "MiObra")
    MAIL_USERNAME = os.getenv("MAIL_USERNAME")
    MAIL_PASSWORD = os.getenv("MAIL_PASSWORD")
    TURNSTILE_SITE_KEY = os.getenv("TURNSTILE_SITE_KEY")
    TURNSTILE_SECRET_KEY = os.getenv("TURNSTILE_SECRET_KEY")
    PUBLIC_BASE_URL = os.getenv(
        "PUBLIC_BASE_URL", "https://miobra.onrender.com"
    ).rstrip("/")
    GOOGLE_SITE_VERIFICATION = os.getenv(
        "GOOGLE_SITE_VERIFICATION", ""
    ).strip()
    VAPID_PUBLIC_KEY = os.getenv("VAPID_PUBLIC_KEY", "").strip()
    VAPID_PRIVATE_KEY = os.getenv("VAPID_PRIVATE_KEY", "").strip()
    VAPID_CLAIMS_EMAIL = os.getenv(
        "VAPID_CLAIMS_EMAIL",
        MAIL_FROM_EMAIL or PUBLIC_BASE_URL
    ).strip()
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.getenv(
        "SESSION_COOKIE_SECURE", "true" if PRODUCTION else "false"
    ).lower() == "true"
    MAX_CONTENT_LENGTH = 5 * 1024 * 1024