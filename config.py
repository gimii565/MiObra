import os
import secrets
from dotenv import load_dotenv

load_dotenv()

class Config:
    uri = os.getenv("DATABASE_URL", "")
    if uri.startswith("postgres://"):
        uri = uri.replace("postgres://", "postgresql://", 1)
    SQLALCHEMY_DATABASE_URI = uri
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
        "ENABLE_CONTRACTOR_REGISTRATION", "false"
    ).lower() == "true"
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.getenv(
        "SESSION_COOKIE_SECURE", "true" if PRODUCTION else "false"
    ).lower() == "true"
    MAX_CONTENT_LENGTH = 5 * 1024 * 1024