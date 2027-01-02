import os
from datetime import timedelta
from urllib.parse import quote_plus, urlsplit, urlunsplit, parse_qsl, urlencode
from dotenv import load_dotenv

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))


def _normalize_mysql_url(raw_url: str) -> tuple[str, bool]:
    """Normalize mysql:// -> mysql+pymysql:// and strip incompatible ssl-mode query params."""
    url = (raw_url or "").strip()
    if url.startswith("mysql://"):
        url = "mysql+pymysql://" + url[len("mysql://"):]
    parsed = urlsplit(url)
    use_ssl = os.environ.get("MYSQL_SSL", "false").lower() == "true"
    filtered_q = []
    for k, v in parse_qsl(parsed.query, keep_blank_values=True):
        kl = k.lower()
        if kl in ("ssl-mode", "sslmode"):
            if v.upper() in ("REQUIRED", "VERIFY_CA", "VERIFY_IDENTITY", "TRUE", "1"):
                use_ssl = True
            continue
        if kl == "ssl" and v.lower() in ("true", "1", "required"):
            use_ssl = True
            continue
        filtered_q.append((k, v))
    if not any(k.lower() == "charset" for k, _ in filtered_q):
        filtered_q.append(("charset", "utf8mb4"))
    clean_url = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(filtered_q), parsed.fragment))
    return clean_url, use_ssl


def _build_mysql_uri(db_name_env="MYSQL_DB", default_db="orevo_db"):
    explicit_url = os.environ.get("DATABASE_URL") if db_name_env == "MYSQL_DB" else os.environ.get("TEST_DATABASE_URL")
    if explicit_url:
        raw_trimmed = explicit_url.strip().lower()
        if raw_trimmed.startswith(("postgres://", "postgresql://")):
            os.environ["OREVO_DB_SCHEME_ERROR"] = "Unsupported database scheme: OREVO requires a MySQL DATABASE_URL (mysql+pymysql://...), not PostgreSQL."
            return f"mysql+pymysql://unconfigured:unconfigured@127.0.0.1:3306/{default_db}?charset=utf8mb4"
        os.environ.pop("OREVO_DB_SCHEME_ERROR", None)
        clean_url, _ = _normalize_mysql_url(explicit_url)
        return clean_url

    host = os.environ.get("MYSQL_HOST") or os.environ.get("DB_HOST", "127.0.0.1")
    port = os.environ.get("MYSQL_PORT") or os.environ.get("DB_PORT", "3306")
    user = quote_plus(os.environ.get("MYSQL_USER") or os.environ.get("DB_USER", "root"))
    password = quote_plus(os.environ.get("MYSQL_PASSWORD") or os.environ.get("DB_PASSWORD", ""))
    if db_name_env == "MYSQL_DB":
        database = os.environ.get("MYSQL_DB") or os.environ.get("DB_NAME", default_db)
    else:
        database = os.environ.get(db_name_env, default_db)
    return f"mysql+pymysql://{user}:{password}@{host}:{port}/{database}?charset=utf8mb4"


def _build_engine_options() -> dict:
    opts = {
        "pool_pre_ping": True,
        "pool_recycle": 280,
        "pool_size": 10,
        "max_overflow": 20,
    }
    raw_url = os.environ.get("DATABASE_URL", "")
    _, url_wants_ssl = _normalize_mysql_url(raw_url) if raw_url else ("", False)
    if url_wants_ssl or os.environ.get("MYSQL_SSL", "false").lower() == "true":
        opts["connect_args"] = {"ssl": {}}
    return opts


class BaseConfig:
    SECRET_KEY = os.environ.get("SECRET_KEY", "orevo-dev-secret-key-change-in-prod")
    WTF_CSRF_ENABLED = os.environ.get("WTF_CSRF_ENABLED", "true").lower() == "true"
    WTF_CSRF_TIME_LIMIT = 3600

    SQLALCHEMY_DATABASE_URI = _build_mysql_uri("MYSQL_DB", "orevo_db")
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = _build_engine_options()

    # Cookie & Session Security
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.environ.get("SESSION_COOKIE_SECURE", "false").lower() == "true"
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SAMESITE = "Lax"
    REMEMBER_COOKIE_DURATION = timedelta(days=14)
    PERMANENT_SESSION_LIFETIME = timedelta(days=7)

    # Uploads (supports PERSISTENT_UPLOAD_DIR for external mounted volumes in production)
    UPLOAD_FOLDER = os.environ.get("PERSISTENT_UPLOAD_DIR") or os.path.join(BASE_DIR, "app", "static", "uploads")
    MAX_CONTENT_LENGTH = 16 * 1024 * 1024  # 16 MB
    ALLOWED_IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}

    # Razorpay
    RAZORPAY_KEY_ID = os.environ.get("RAZORPAY_KEY_ID", "")
    RAZORPAY_KEY_SECRET = os.environ.get("RAZORPAY_KEY_SECRET", "")
    RAZORPAY_WEBHOOK_SECRET = os.environ.get("RAZORPAY_WEBHOOK_SECRET", "")
    RAZORPAY_PAYMENT_LINK = os.environ.get("RAZORPAY_PAYMENT_LINK", "")

    # Google Sheets
    GOOGLE_SERVICE_ACCOUNT_FILE = os.environ.get("GOOGLE_SERVICE_ACCOUNT_FILE", "")
    GOOGLE_SERVICE_ACCOUNT_JSON = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "")
    GOOGLE_SPREADSHEET_ID = os.environ.get("GOOGLE_SPREADSHEET_ID", "")
    GOOGLE_SYNC_ENABLED = os.environ.get("GOOGLE_SYNC_ENABLED", "true").lower() == "true"
    GOOGLE_SYNC_MAX_RETRIES = 5

    # Email Notifications (SMTP)
    SMTP_HOST = os.environ.get("SMTP_HOST", "")
    SMTP_PORT = int(os.environ.get("SMTP_PORT", "587") or 587)
    SMTP_USERNAME = os.environ.get("SMTP_USERNAME", "")
    SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
    SMTP_USE_TLS = os.environ.get("SMTP_USE_TLS", "true").lower() == "true"
    SMTP_USE_SSL = os.environ.get("SMTP_USE_SSL", "false").lower() == "true"
    MAIL_FROM_NAME = os.environ.get("MAIL_FROM_NAME", "OREVO")
    MAIL_FROM_EMAIL = os.environ.get("MAIL_FROM_EMAIL", "")

    # WhatsApp Business Cloud API
    WHATSAPP_ACCESS_TOKEN = os.environ.get("WHATSAPP_ACCESS_TOKEN", "")
    WHATSAPP_PHONE_NUMBER_ID = os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "")
    WHATSAPP_API_VERSION = os.environ.get("WHATSAPP_API_VERSION", "v20.0")
    WHATSAPP_USE_TEMPLATES = os.environ.get("WHATSAPP_USE_TEMPLATES", "false").lower() == "true"
    WHATSAPP_CONFIRMATION_TEMPLATE = os.environ.get("WHATSAPP_CONFIRMATION_TEMPLATE", "orevo_order_confirmed")
    WHATSAPP_STATUS_TEMPLATE = os.environ.get("WHATSAPP_STATUS_TEMPLATE", "orevo_order_status_update")
    WHATSAPP_TEMPLATE_LANG = os.environ.get("WHATSAPP_TEMPLATE_LANG", "en")

    # Mobile SMS / OTP Services (Twilio / Fast2SMS / MSG91 / WhatsApp)
    OTP_SMS_PROVIDER = os.environ.get("OTP_SMS_PROVIDER", "auto")
    TWILIO_ACCOUNT_SID = os.environ.get("TWILIO_ACCOUNT_SID", "")
    TWILIO_AUTH_TOKEN = os.environ.get("TWILIO_AUTH_TOKEN", "")
    TWILIO_FROM_NUMBER = os.environ.get("TWILIO_FROM_NUMBER", "")
    TWILIO_VERIFY_SERVICE_SID = os.environ.get("TWILIO_VERIFY_SERVICE_SID", "")
    FAST2SMS_API_KEY = os.environ.get("FAST2SMS_API_KEY", "")
    FAST2SMS_ROUTE = os.environ.get("FAST2SMS_ROUTE", "otp")
    FAST2SMS_SENDER_ID = os.environ.get("FAST2SMS_SENDER_ID", "")
    MSG91_AUTH_KEY = os.environ.get("MSG91_AUTH_KEY", "")
    MSG91_TEMPLATE_ID = os.environ.get("MSG91_TEMPLATE_ID", "")
    MSG91_SENDER_ID = os.environ.get("MSG91_SENDER_ID", "")

    # Logistics / Courier Delivery Estimation (Shiprocket)
    SHIPROCKET_EMAIL = os.environ.get("SHIPROCKET_EMAIL", "")
    SHIPROCKET_PASSWORD = os.environ.get("SHIPROCKET_PASSWORD", "")
    SHIPROCKET_API_TOKEN = os.environ.get("SHIPROCKET_API_TOKEN", "")
    SHIPROCKET_PICKUP_PINCODE = os.environ.get("SHIPROCKET_PICKUP_PINCODE", "302001")
    SHIPROCKET_PICKUP_LOCATION = os.environ.get("SHIPROCKET_PICKUP_LOCATION", "Primary")
    SHIPROCKET_WEBHOOK_SECRET = os.environ.get("SHIPROCKET_WEBHOOK_SECRET", "")

    # Optional Estimated Delivery Timeframe (leave blank if not configured)
    ESTIMATED_DELIVERY_TIMEFRAME = os.environ.get("ESTIMATED_DELIVERY_TIMEFRAME", "")

    # Optional Google OAuth 2.0 Sign-In
    GOOGLE_OAUTH_CLIENT_ID = os.environ.get("GOOGLE_OAUTH_CLIENT_ID", "")
    GOOGLE_OAUTH_CLIENT_SECRET = os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET", "")

    # Verification & Password Reset Lifetimes
    EMAIL_VERIFICATION_EXPIRY_MINUTES = int(os.environ.get("EMAIL_VERIFICATION_EXPIRY_MINUTES", "1440") or 1440)
    PASSWORD_RESET_EXPIRY_MINUTES = int(os.environ.get("PASSWORD_RESET_EXPIRY_MINUTES", "60") or 60)
    OTP_EXPIRY_MINUTES = int(os.environ.get("OTP_EXPIRY_MINUTES", "15") or 15)

    # Business Defaults
    APP_BASE_URL = os.environ.get("APP_BASE_URL", "http://127.0.0.1:5000")
    CURRENCY_SYMBOL = "₹"
    CURRENCY_CODE = "INR"
    DEFAULT_SHIPPING_FEE = 0.00
    FREE_SHIPPING_THRESHOLD = 0.00
    LOW_STOCK_THRESHOLD = 5
    STANDARD_SIZES = ["S", "M", "L", "XL", "XXL"]


class DevelopmentConfig(BaseConfig):
    DEBUG = True


class ProductionConfig(BaseConfig):
    DEBUG = False
    SESSION_COOKIE_SECURE = True
    REMEMBER_COOKIE_SECURE = True


class TestingConfig(BaseConfig):
    TESTING = True
    WTF_CSRF_ENABLED = False
    SQLALCHEMY_DATABASE_URI = _build_mysql_uri("MYSQL_TEST_DB", "orevo_test_db")
    GOOGLE_SYNC_ENABLED = False
    GOOGLE_SERVICE_ACCOUNT_JSON = ""
    RAZORPAY_PAYMENT_LINK = ""
    SMTP_HOST = ""
    SMTP_USERNAME = ""
    SMTP_PASSWORD = ""
    MAIL_FROM_EMAIL = ""
    WHATSAPP_ACCESS_TOKEN = ""
    WHATSAPP_PHONE_NUMBER_ID = ""
    ESTIMATED_DELIVERY_TIMEFRAME = ""
    GOOGLE_OAUTH_CLIENT_ID = ""
    GOOGLE_OAUTH_CLIENT_SECRET = ""


config_by_name = {
    "development": DevelopmentConfig,
    "production": ProductionConfig,
    "testing": TestingConfig,
}
