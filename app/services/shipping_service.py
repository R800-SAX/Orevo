import threading
import time
from datetime import datetime
import requests
from flask import current_app
from app.models import Product
from app.utils.security import is_valid_pin_code

_TOKEN_LOCK = threading.Lock()
_SHIPROCKET_TOKEN_CACHE = {
    "token": None,
    "expires_at": 0.0,
}


def get_shiprocket_status() -> dict:
    """Return safe Shiprocket Delivery Serviceability configuration status (never exposes secrets)."""
    static_token = (current_app.config.get("SHIPROCKET_API_TOKEN") or "").strip()
    email = (current_app.config.get("SHIPROCKET_EMAIL") or "").strip()
    password = (current_app.config.get("SHIPROCKET_PASSWORD") or "").strip()
    pickup_pin = (current_app.config.get("SHIPROCKET_PICKUP_PINCODE") or "302001").strip()

    configured = bool(static_token or (email and password))
    return {
        "configured": configured,
        "provider": "Shiprocket",
        "status_label": "Configured" if configured else "Pending Configuration",
        "pickup_pincode": pickup_pin,
        "auth_mode": "token" if static_token else ("credentials" if (email and password) else None),
        "message": (
            f"Shiprocket courier serviceability API active (Pickup PIN: {pickup_pin})."
            if configured
            else "Shiprocket credentials are not configured. Set SHIPROCKET_EMAIL and SHIPROCKET_PASSWORD (or SHIPROCKET_API_TOKEN) in .env."
        ),
    }


def _get_shiprocket_bearer_token() -> str:
    static_token = (current_app.config.get("SHIPROCKET_API_TOKEN") or "").strip()
    if static_token:
        return static_token

    email = (current_app.config.get("SHIPROCKET_EMAIL") or "").strip()
    password = (current_app.config.get("SHIPROCKET_PASSWORD") or "").strip()
    if not (email and password):
        raise RuntimeError("Delivery estimate temporarily unavailable. Please try again later.")

    now = time.time()
    with _TOKEN_LOCK:
        if _SHIPROCKET_TOKEN_CACHE["token"] and now < _SHIPROCKET_TOKEN_CACHE["expires_at"]:
            return _SHIPROCKET_TOKEN_CACHE["token"]

        resp = requests.post(
            "https://apiv2.shiprocket.in/v1/external/auth/login",
            json={"email": email, "password": password},
            timeout=10,
        )
        if resp.status_code >= 400:
            raise RuntimeError("Delivery estimate temporarily unavailable. Please try again later.")

        data = resp.json() if resp.content else {}
        token = (data.get("token") or "").strip()
        if not token:
            raise RuntimeError("Delivery estimate temporarily unavailable. Please try again later.")

        _SHIPROCKET_TOKEN_CACHE["token"] = token
        # Cache for 8 days (Shiprocket tokens remain valid for 10 days)
        _SHIPROCKET_TOKEN_CACHE["expires_at"] = now + (8 * 24 * 3600)
        return token


def _estimate_product_weight_kg(product: Product) -> float:
    text = f"{product.name or ''} {product.category.name if product.category else ''} {product.fabric_details or ''}".lower()
    if any(k in text for k in ("hoodie", "sweatshirt", "jacket", "fleece")):
        return 0.65
    if any(k in text for k in ("oversized", "heavyweight", "260 gsm", "280 gsm")):
        return 0.35
    return 0.25


def _format_expected_delivery_text(etd_raw: str, etd_days=None) -> str:
    s = (etd_raw or "").strip()
    if s:
        for fmt in ("%b %d, %Y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d-%m-%Y", "%d %b %Y"):
            try:
                dt = datetime.strptime(s, fmt)
                return f"Expected delivery by {dt.day} {dt.strftime('%B')}"
            except ValueError:
                continue
        return f"Expected delivery by {s}"

    if etd_days not in (None, ""):
        try:
            days = int(etd_days)
            if days > 0:
                unit = "day" if days == 1 else "days"
                return f"Estimated delivery in {days} {unit}"
        except (TypeError, ValueError):
            pass

    return "Delivery estimate available upon dispatch"


def check_product_delivery_availability(product: Product, pin_code: str) -> dict:
    """
    Query Shiprocket Courier Serviceability API using warehouse pickup PIN,
    customer 6-digit PIN code, and product shipment parameters (weight & value).
    Never invents random or hardcoded delivery dates.
    """
    clean_pin = (pin_code or "").strip()
    if not is_valid_pin_code(clean_pin):
        raise ValueError("Please enter a valid 6-digit Indian PIN code.")

    status = get_shiprocket_status()
    if not status["configured"]:
        raise RuntimeError("Delivery estimate temporarily unavailable. Please try again later.")

    pickup_pin = status["pickup_pincode"]
    weight_kg = _estimate_product_weight_kg(product)
    declared_value = float(product.effective_price)

    try:
        token = _get_shiprocket_bearer_token()
        resp = requests.get(
            "https://apiv2.shiprocket.in/v1/external/courier/serviceability/",
            params={
                "pickup_postcode": pickup_pin,
                "delivery_postcode": clean_pin,
                "weight": weight_kg,
                "cod": 1 if clean_pin.startswith("302") else 0,
                "declared_value": round(declared_value, 2),
            },
            headers={"Authorization": f"Bearer {token}"},
            timeout=10,
        )
    except RuntimeError:
        raise
    except Exception:
        raise RuntimeError("Delivery estimate temporarily unavailable. Please try again later.")

    if resp.status_code == 401:
        with _TOKEN_LOCK:
            _SHIPROCKET_TOKEN_CACHE["token"] = None
            _SHIPROCKET_TOKEN_CACHE["expires_at"] = 0.0
        raise RuntimeError("Delivery estimate temporarily unavailable. Please try again later.")

    if resp.status_code >= 500:
        raise RuntimeError("Delivery estimate temporarily unavailable. Please try again later.")

    try:
        body = resp.json() if resp.content else {}
    except Exception:
        raise RuntimeError("Delivery estimate temporarily unavailable. Please try again later.")

    if resp.status_code >= 400:
        msg = str(body.get("message") or "").lower()
        if any(k in msg for k in ("pincode", "postcode", "not serviceable", "invalid")):
            return {
                "available": False,
                "pin_code": clean_pin,
                "product_id": product.id,
                "message": "Sorry, delivery is currently unavailable at this PIN code.",
            }
        raise RuntimeError("Delivery estimate temporarily unavailable. Please try again later.")

    data_node = body.get("data") if isinstance(body.get("data"), dict) else {}
    couriers = data_node.get("available_courier_companies") or []
    if not couriers:
        return {
            "available": False,
            "pin_code": clean_pin,
            "product_id": product.id,
            "message": "Sorry, delivery is currently unavailable at this PIN code.",
        }

    # Prefer Shiprocket's recommended courier or shortest estimated delivery days
    rec_id = data_node.get("recommended_courier_company_id")
    chosen = next((c for c in couriers if rec_id and c.get("courier_company_id") == rec_id), None)
    if not chosen:
        def _sort_days(c):
            try:
                return int(c.get("estimated_delivery_days") or 999)
            except (TypeError, ValueError):
                return 999
        chosen = min(couriers, key=_sort_days)

    eta_text = _format_expected_delivery_text(
        etd_raw=chosen.get("etd"),
        etd_days=chosen.get("estimated_delivery_days"),
    )
    city = (chosen.get("city") or "").strip()
    state = (chosen.get("state") or "").strip()
    location_label = ", ".join([p for p in (city, state) if p])

    return {
        "available": True,
        "pin_code": clean_pin,
        "product_id": product.id,
        "product_name": product.name,
        "weight_kg": weight_kg,
        "courier_name": chosen.get("courier_name"),
        "estimated_delivery_date": chosen.get("etd"),
        "estimated_days": chosen.get("estimated_delivery_days"),
        "expected_delivery_text": eta_text,
        "location": location_label or None,
        "cod_available": bool(clean_pin.startswith("302") and chosen.get("cod")),
        "message": eta_text,
    }
