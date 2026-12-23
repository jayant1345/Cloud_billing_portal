import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _resolve_database_url() -> str:
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        instance_dir = BASE_DIR / "instance"
        instance_dir.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{(instance_dir / 'cloudbill.db').as_posix()}"
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql://", 1)
    return url


def _resolve_app_base_url() -> str:
    explicit = os.getenv("APP_BASE_URL", "").strip()
    if explicit:
        return explicit.rstrip("/")
    railway_domain = os.getenv("RAILWAY_PUBLIC_DOMAIN", "").strip()
    if railway_domain:
        return f"https://{railway_domain}"
    return "http://127.0.0.1:5000"


class Config:
    SECRET_KEY = os.getenv("FLASK_SECRET_KEY", "dev-cloudbill-secret-key")
    ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "admin123")

    SQLALCHEMY_DATABASE_URI = _resolve_database_url()
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_pre_ping": True,
    }

    RAILWAY_API_TOKEN = os.getenv("RAILWAY_API_TOKEN", "").lstrip("\ufeff").strip()
    RAILWAY_GRAPHQL_URL = "https://backboard.railway.com/graphql/v2"

    USD_TO_INR_RATE = float(os.getenv("USD_TO_INR_RATE", "86.50"))
    FX_EXTRA_CHARGE_PCT = float(os.getenv("FX_EXTRA_CHARGE_PCT", "3.5"))
    OPENROUTER_RECHARGE_OVERHEAD_PCT = float(os.getenv("OPENROUTER_RECHARGE_OVERHEAD_PCT", "28.5"))
    DEFAULT_GST_PCT = float(os.getenv("DEFAULT_GST_PCT", "18.0"))

    ACTIVE_GATEWAY = os.getenv("ACTIVE_GATEWAY", "razorpay").strip().lower()

    RAZORPAY_KEY_ID = os.getenv("RAZORPAY_KEY_ID", "").strip()
    RAZORPAY_KEY_SECRET = os.getenv("RAZORPAY_KEY_SECRET", "").strip()
    RAZORPAY_WEBHOOK_SECRET = os.getenv("RAZORPAY_WEBHOOK_SECRET", "mock_razorpay_webhook_secret").strip()

    CASHFREE_APP_ID = os.getenv("CASHFREE_APP_ID", "").strip()
    CASHFREE_SECRET_KEY = os.getenv("CASHFREE_SECRET_KEY", "").strip()
    CASHFREE_WEBHOOK_SECRET = os.getenv("CASHFREE_WEBHOOK_SECRET", "mock_cashfree_webhook_secret").strip()
    CASHFREE_ENV = os.getenv("CASHFREE_ENV", "sandbox").strip().lower()

    INGEST_API_KEY = os.getenv("INGEST_API_KEY", "cb_ingest_dev_secret_key_2026").strip()
    APP_BASE_URL = _resolve_app_base_url()
