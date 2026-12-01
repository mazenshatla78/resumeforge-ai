import os
from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(os.path.join(BASE_DIR, ".env"))

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
GROQ_MODEL_FAST = os.getenv("GROQ_MODEL_FAST", "openai/gpt-oss-20b")

JWT_SECRET = os.getenv("JWT_SECRET", "")
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_MINUTES = int(os.getenv("JWT_EXPIRE_MINUTES", "10080"))

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///" + os.path.join(BASE_DIR, "data", "app.db").replace("\\", "/"))

# CORS
ALLOWED_ORIGINS = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "http://localhost:8000,http://127.0.0.1:8000").split(",") if o.strip()]

# Security
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", str(5 * 1024 * 1024)))
MAX_TEXT_CHARS = int(os.getenv("MAX_TEXT_CHARS", "50000"))
RATE_LIMIT_AUTH = os.getenv("RATE_LIMIT_AUTH", "5/minute")
RATE_LIMIT_AI = os.getenv("RATE_LIMIT_AI", "10/minute")

# SMTP (optional; if not configured, dev-mode links are returned in API responses ONLY outside production, never logged)
SMTP_HOST = os.getenv("SMTP_HOST", "")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587") or "587")
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
SMTP_FROM = os.getenv("SMTP_FROM", "no-reply@resumeforge.ai")
APP_BASE_URL = os.getenv("APP_BASE_URL", "http://localhost:8000")

# Admin bootstrap (one-time)
ADMIN_BOOTSTRAP_SECRET = os.getenv("ADMIN_BOOTSTRAP_SECRET", "")

# Payments — Paddle (international)
PADDLE_API_KEY = os.getenv("PADDLE_API_KEY", "")
PADDLE_CLIENT_TOKEN = os.getenv("PADDLE_CLIENT_TOKEN", "")
PADDLE_WEBHOOK_SECRET = os.getenv("PADDLE_WEBHOOK_SECRET", "")
PADDLE_ENVIRONMENT = os.getenv("PADDLE_ENVIRONMENT", "sandbox")  # sandbox | production
PADDLE_PRICE_MONTHLY = os.getenv("PADDLE_PRICE_MONTHLY", "")
PADDLE_PRICE_ANNUAL = os.getenv("PADDLE_PRICE_ANNUAL", "")

# Payments — Paymob (Egypt)
PAYMOB_API_KEY = os.getenv("PAYMOB_API_KEY", "")
PAYMOB_SECRET_KEY = os.getenv("PAYMOB_SECRET_KEY", "")
PAYMOB_PUBLIC_KEY = os.getenv("PAYMOB_PUBLIC_KEY", "")
PAYMOB_INTEGRATION_ID = os.getenv("PAYMOB_INTEGRATION_ID", "")
PAYMOB_IFRAME_ID = os.getenv("PAYMOB_IFRAME_ID", "")
PAYMOB_WEBHOOK_SECRET = os.getenv("PAYMOB_WEBHOOK_SECRET", "")

FREE_MONTHLY_LIMIT = int(os.getenv("FREE_MONTHLY_LIMIT", "3"))
PREMIUM_MONTHLY_PRICE = 19.00
PREMIUM_ANNUAL_PRICE = 149.00

APP_NAME = "ResumeForge AI"
APP_VERSION = "1.0.0"
FRONTEND_DIR = os.path.join(BASE_DIR, "frontend")

# Environment detection (no secrets here; values read from process env only).
ENVIRONMENT = (os.getenv("ENVIRONMENT") or os.getenv("APP_ENV") or "").lower()


def is_production() -> bool:
    """True when running in a production deployment.

    Never trust request data; only platform/process env. Render sets RENDER=true;
    Netlify-style names accepted too. Explicit ENVIRONMENT/APP_ENV=production wins.
    """
    if ENVIRONMENT in ("production", "prod", "live"):
        return True
    if (os.getenv("RENDER") or "").lower() == "true":
        return True
    if (os.getenv("APP_ENV") or "").lower() in ("production", "prod", "live"):
        return True
    return False


def validate_runtime_config() -> list:
    """Return list of configuration problems (no secret VALUES are returned).

    Non-empty list should block production startup. Names only, never values.
    """
    problems = []
    if not JWT_SECRET:
        problems.append("JWT_SECRET is not set (required; tokens would be forgeable)")
    elif is_production() and len(JWT_SECRET) < 32:
        problems.append("JWT_SECRET is too short for production (use a random secret >= 32 bytes)")
    if is_production() and not os.getenv("ALLOWED_ORIGINS"):
        problems.append("ALLOWED_ORIGINS is not set in production")
    if is_production() and (os.getenv("DATABASE_URL") or "").startswith("sqlite"):
        problems.append("DATABASE_URL points to local SQLite in production; use PostgreSQL (Supabase Session Pooler)")
    return problems
