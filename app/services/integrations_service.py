import time
from sqlalchemy import text
from sqlalchemy.engine.url import make_url
from flask import current_app
from app.extensions import db
from app.services.payment_service import get_razorpay_status
from app.services.google_sheets_service import get_sync_status_summary
from app.services.notification_service import get_email_integration_status, get_whatsapp_integration_status
from app.services.auth_service import get_google_oauth_status
from app.services.otp_service import get_otp_services_status
from app.services.shipping_service import get_shiprocket_status


def get_mysql_status() -> dict:
    """
    Verify live MySQL connectivity via SQLAlchemy and return safe diagnostic metadata
    (never exposes password).
    """
    uri = current_app.config.get("SQLALCHEMY_DATABASE_URI", "")
    parsed = make_url(uri)
    safe_info = {
        "driver": parsed.drivername,
        "host": parsed.host or "127.0.0.1",
        "port": parsed.port or 3306,
        "database": parsed.database,
        "username": parsed.username,
    }

    start = time.perf_counter()
    try:
        version = db.session.execute(text("SELECT VERSION()")).scalar()
        active_db = db.session.execute(text("SELECT DATABASE()")).scalar()
        tables = db.session.execute(text("SHOW TABLES")).fetchall()
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return {
            **safe_info,
            "connected": True,
            "status_label": "Connected",
            "version": version,
            "active_database": active_db,
            "table_count": len(tables),
            "latency_ms": latency_ms,
            "message": f"Connected to MySQL {version} ({active_db}, {len(tables)} tables).",
        }
    except Exception as exc:
        db.session.rollback()
        return {
            **safe_info,
            "connected": False,
            "status_label": "Pending Configuration",
            "version": None,
            "active_database": None,
            "table_count": 0,
            "latency_ms": None,
            "message": f"MySQL connection unavailable: {exc}",
        }


def get_all_integrations_status() -> dict:
    return {
        "mysql": get_mysql_status(),
        "razorpay": get_razorpay_status(),
        "google_sheets": get_sync_status_summary(),
        "email": get_email_integration_status(),
        "whatsapp": get_whatsapp_integration_status(),
        "otp_services": get_otp_services_status(),
        "shipping": get_shiprocket_status(),
        "google_oauth": get_google_oauth_status(),
    }
