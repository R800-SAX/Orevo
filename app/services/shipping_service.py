import json
import threading
import time
from datetime import datetime
import requests
from flask import current_app
from app.extensions import db
from app.models import Product, Order, OrderStatusHistory, Shipment
from app.models.user import utcnow
from app.utils.security import is_valid_pin_code, log_audit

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


def _sr_headers() -> dict:
    token = _get_shiprocket_bearer_token()
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def _order_total_weight_kg(order: Order) -> float:
    total = 0.0
    for item in order.items:
        item_w = _estimate_product_weight_kg(item.product) if item.product else 0.35
        total += item_w * max(1, int(item.quantity or 1))
    return round(max(0.25, total), 2)


def _sr_request(method: str, path: str, json_payload: dict = None, params: dict = None) -> dict:
    st = get_shiprocket_status()
    if not st["configured"]:
        raise RuntimeError(st["message"])
    url = f"https://apiv2.shiprocket.in/v1/external/{path.lstrip('/')}"
    resp = requests.request(
        method=method.upper(),
        url=url,
        headers=_sr_headers(),
        json=json_payload,
        params=params,
        timeout=15,
    )
    if resp.status_code == 401:
        with _TOKEN_LOCK:
            _SHIPROCKET_TOKEN_CACHE["token"] = None
            _SHIPROCKET_TOKEN_CACHE["expires_at"] = 0.0
        resp = requests.request(
            method=method.upper(),
            url=url,
            headers=_sr_headers(),
            json=json_payload,
            params=params,
            timeout=15,
        )
    data = resp.json() if resp.content else {}
    if resp.status_code >= 400:
        msg = data.get("message") or data.get("errors") or resp.text[:250]
        raise RuntimeError(f"Shiprocket API error ({resp.status_code}): {msg}")
    return data


def create_shiprocket_shipment(order: Order, admin_user_id: int = None) -> Shipment:
    """Create a forward shipment order in Shiprocket and persist Shipment record in MySQL."""
    if not order:
        raise ValueError("Order not found.")
    if order.order_status in ("cancelled", "refunded"):
        raise ValueError("Cannot create shipment for a cancelled or refunded order.")

    existing = Shipment.query.filter(
        Shipment.order_id == order.id,
        Shipment.is_return.is_(False),
        Shipment.shipment_status != "cancelled",
    ).first()
    if existing and existing.shiprocket_shipment_id:
        return existing

    pickup_location = (current_app.config.get("SHIPROCKET_PICKUP_LOCATION") or "Primary").strip()
    order_dt = order.created_at.strftime("%Y-%m-%d %H:%M") if order.created_at else utcnow().strftime("%Y-%m-%d %H:%M")
    order_items = [
        {
            "name": item.product_name[:120],
            "sku": item.sku[:45],
            "units": int(item.quantity or 1),
            "selling_price": float(item.unit_price),
        }
        for item in order.items
    ]
    payload = {
        "order_id": order.order_number,
        "order_date": order_dt,
        "pickup_location": pickup_location,
        "billing_customer_name": order.full_name,
        "billing_last_name": "",
        "billing_address": order.shipping_address,
        "billing_city": order.city,
        "billing_pincode": order.pin_code,
        "billing_state": order.state,
        "billing_country": "India",
        "billing_email": order.email,
        "billing_phone": order.phone,
        "shipping_is_billing": True,
        "order_items": order_items,
        "payment_method": "COD" if order.payment_method == "COD" else "Prepaid",
        "sub_total": float(order.total_amount),
        "length": 30,
        "breadth": 25,
        "height": 4,
        "weight": _order_total_weight_kg(order),
    }

    res = _sr_request("POST", "/orders/create/adhoc", json_payload=payload)
    sr_order_id = str(res.get("order_id") or "")
    sr_shipment_id = str(res.get("shipment_id") or "")
    if not sr_shipment_id:
        raise RuntimeError(f"Shiprocket did not return a shipment_id: {res}")

    shipment = existing or Shipment(order_id=order.id, is_return=False)
    shipment.shiprocket_order_id = sr_order_id or shipment.shiprocket_order_id
    shipment.shiprocket_shipment_id = sr_shipment_id
    shipment.shipment_status = "created"
    shipment.awb_code = res.get("awb_code") or shipment.awb_code
    shipment.courier_name = res.get("courier_name") or shipment.courier_name
    shipment.tracking_payload_json = json.dumps(res)
    if not existing:
        db.session.add(shipment)

    db.session.add(
        OrderStatusHistory(
            order_id=order.id,
            old_status=order.order_status,
            new_status=order.order_status,
            payment_status=order.payment_status,
            note=f"Shiprocket shipment created (ID: {sr_shipment_id})",
            changed_by=admin_user_id,
        )
    )
    log_audit("shiprocket_shipment_created", "order", order.id, f"Shipment {sr_shipment_id} for {order.order_number}", user_id=admin_user_id)
    db.session.commit()
    return shipment


def auto_create_shipment_for_confirmed_order(order: Order):
    """Non-blocking hook to create Shiprocket shipment when order is confirmed & Shiprocket is configured."""
    if not get_shiprocket_status().get("configured"):
        return None
    if order.order_status in ("cancelled", "refunded"):
        return None
    try:
        return create_shiprocket_shipment(order)
    except Exception as exc:
        current_app.logger.warning(f"Non-blocking Shiprocket auto-create error for {order.order_number}: {exc}")
        return None


def generate_shiprocket_awb(shipment: Shipment, courier_id: int = None, admin_user_id: int = None) -> Shipment:
    """Assign courier & generate AWB tracking number via Shiprocket."""
    if not shipment or not shipment.shiprocket_shipment_id:
        raise ValueError("Create a Shiprocket shipment first before generating AWB.")
    if shipment.shipment_status == "cancelled":
        raise ValueError("Cannot assign AWB to a cancelled shipment.")

    payload = {"shipment_id": shipment.shiprocket_shipment_id}
    if courier_id:
        payload["courier_id"] = int(courier_id)

    res = _sr_request("POST", "/courier/assign/awb", json_payload=payload)
    assigned = (res.get("response") or {}).get("data") if isinstance(res.get("response"), dict) else res
    if not isinstance(assigned, dict):
        assigned = res

    awb = str(assigned.get("awb_code") or "").strip()
    if not awb:
        raise RuntimeError(f"Shiprocket did not return an AWB code: {res}")

    shipment.awb_code = awb
    shipment.courier_company_id = assigned.get("courier_company_id") or shipment.courier_company_id
    shipment.courier_name = assigned.get("courier_name") or shipment.courier_name
    shipment.pickup_scheduled_date = str(assigned.get("pickup_scheduled_date") or "") or shipment.pickup_scheduled_date
    shipment.tracking_url = f"https://shiprocket.co/tracking/{awb}"
    shipment.shipment_status = "awb_assigned"
    shipment.tracking_payload_json = json.dumps(res)

    order = shipment.order
    if order and order.order_status in ("pending", "confirmed", "processing"):
        old_st = order.order_status
        order.order_status = "ready_to_ship"
        db.session.add(
            OrderStatusHistory(
                order_id=order.id,
                old_status=old_st,
                new_status="ready_to_ship",
                payment_status=order.payment_status,
                note=f"AWB assigned: {awb} ({shipment.courier_name or 'Courier'})",
                changed_by=admin_user_id,
            )
        )

    log_audit("shiprocket_awb_assigned", "shipment", shipment.id, f"AWB {awb}", user_id=admin_user_id)
    db.session.commit()
    return shipment


def generate_shiprocket_label(shipment: Shipment, admin_user_id: int = None) -> Shipment:
    """Generate printable shipping label PDF URL via Shiprocket."""
    if not shipment or not shipment.shiprocket_shipment_id:
        raise ValueError("Shipment ID missing.")
    try:
        sid_val = int(shipment.shiprocket_shipment_id)
    except (TypeError, ValueError):
        sid_val = shipment.shiprocket_shipment_id

    res = _sr_request("POST", "/courier/generate/label", json_payload={"shipment_id": [sid_val]})
    label_url = res.get("label_url") or res.get("response", {}).get("label_url")
    if not label_url:
        raise RuntimeError(f"Shiprocket did not return label_url: {res}")

    shipment.label_url = str(label_url).strip()
    if res.get("manifest_url"):
        shipment.manifest_url = str(res["manifest_url"]).strip()
    log_audit("shiprocket_label_generated", "shipment", shipment.id, f"Label URL generated for {shipment.awb_code or shipment.shiprocket_shipment_id}", user_id=admin_user_id)
    db.session.commit()
    return shipment


def _apply_tracking_status_to_order(shipment: Shipment, raw_status: str, checkpoint: str = None, tracking_url: str = None, admin_user_id: int = None):
    norm = (raw_status or "").strip().lower()
    if tracking_url:
        shipment.tracking_url = tracking_url
    if checkpoint:
        shipment.last_checkpoint = checkpoint[:255]
    if norm:
        shipment.shipment_status = norm[:60]

    order = shipment.order
    if not order or shipment.is_return:
        db.session.commit()
        return

    target_order_status = None
    if any(k in norm for k in ("delivered",)):
        target_order_status = "delivered"
    elif any(k in norm for k in ("shipped", "in transit", "transit", "out for delivery", "picked up", "dispatched")):
        target_order_status = "shipped"
    elif any(k in norm for k in ("cancel", "rto delivered")):
        target_order_status = "cancelled"

    if target_order_status and target_order_status != order.order_status:
        from app.services.order_service import update_order_status
        note_txt = f"Courier tracking update ({shipment.awb_code or shipment.shiprocket_shipment_id}): {raw_status}"
        if checkpoint:
            note_txt += f" — {checkpoint}"
        update_order_status(
            order,
            new_status=target_order_status,
            admin_user_id=admin_user_id,
            note=note_txt[:250],
        )
    else:
        db.session.commit()


def sync_shiprocket_tracking(shipment: Shipment, admin_user_id: int = None) -> Shipment:
    """Fetch live Shiprocket tracking status & checkpoints and update Order + notifications."""
    if not shipment or (not shipment.awb_code and not shipment.shiprocket_shipment_id):
        raise ValueError("Shipment needs an AWB code or Shiprocket shipment ID to track.")

    if shipment.awb_code:
        res = _sr_request("GET", f"/courier/track/awb/{shipment.awb_code}")
    else:
        res = _sr_request("GET", f"/courier/track/shipment/{shipment.shiprocket_shipment_id}")

    td = res.get("tracking_data") if isinstance(res.get("tracking_data"), dict) else res
    tracks = td.get("shipment_track") or []
    activities = td.get("shipment_track_activities") or []
    cur_status = (
        (tracks[0].get("current_status") if tracks and isinstance(tracks[0], dict) else None)
        or td.get("current_status")
        or shipment.shipment_status
    )
    checkpoint = None
    if activities and isinstance(activities[0], dict):
        act = activities[0]
        checkpoint = " · ".join([p for p in (act.get("activity"), act.get("location"), act.get("date")) if p])

    shipment.tracking_payload_json = json.dumps(res)
    track_url = td.get("track_url") or shipment.tracking_url
    _apply_tracking_status_to_order(shipment, cur_status, checkpoint=checkpoint, tracking_url=track_url, admin_user_id=admin_user_id)
    return shipment


def process_shiprocket_webhook(payload: dict) -> dict:
    """Process inbound Shiprocket tracking webhook updates idempotently."""
    awb = str(payload.get("awb") or payload.get("awb_code") or "").strip()
    sr_sid = str(payload.get("shipment_id") or "").strip()
    sr_oid = str(payload.get("order_id") or "").strip()

    shipment = None
    if awb:
        shipment = Shipment.query.filter_by(awb_code=awb).first()
    if not shipment and sr_sid:
        shipment = Shipment.query.filter_by(shiprocket_shipment_id=sr_sid).first()
    if not shipment and sr_oid:
        shipment = Shipment.query.filter_by(shiprocket_order_id=sr_oid).first()
    if not shipment:
        return {"handled": False, "reason": "Matching shipment not found."}

    raw_status = str(payload.get("current_status") or payload.get("shipment_status") or "").strip()
    scans = payload.get("scans") or []
    checkpoint = None
    if scans and isinstance(scans[0], dict):
        checkpoint = " · ".join([p for p in (scans[0].get("activity"), scans[0].get("location")) if p])
    elif payload.get("etd"):
        checkpoint = f"ETA: {payload.get('etd')}"

    shipment.tracking_payload_json = json.dumps(payload)
    _apply_tracking_status_to_order(shipment, raw_status, checkpoint=checkpoint)
    return {"handled": True, "shipment_id": shipment.id, "order_id": shipment.order_id, "status": shipment.shipment_status}


def cancel_shiprocket_shipment(shipment: Shipment, admin_user_id: int = None) -> Shipment:
    """Cancel a forward/return shipment in Shiprocket."""
    if not shipment:
        raise ValueError("Shipment not found.")
    if shipment.shipment_status == "cancelled":
        return shipment

    if shipment.shiprocket_order_id:
        try:
            oid_val = int(shipment.shiprocket_order_id)
        except (TypeError, ValueError):
            oid_val = shipment.shiprocket_order_id
        _sr_request("POST", "/orders/cancel", json_payload={"ids": [oid_val]})

    shipment.shipment_status = "cancelled"
    if shipment.order:
        db.session.add(
            OrderStatusHistory(
                order_id=shipment.order.id,
                old_status=shipment.order.order_status,
                new_status=shipment.order.order_status,
                payment_status=shipment.order.payment_status,
                note=f"Shiprocket shipment cancelled ({shipment.awb_code or shipment.shiprocket_order_id})",
                changed_by=admin_user_id,
            )
        )
    log_audit("shiprocket_shipment_cancelled", "shipment", shipment.id, f"Cancelled shipment {shipment.id}", user_id=admin_user_id)
    db.session.commit()
    return shipment


def create_shiprocket_return(order: Order, reason: str = "Customer requested return", admin_user_id: int = None) -> Shipment:
    """Create a Shiprocket reverse-pickup return shipment for an order."""
    if not order:
        raise ValueError("Order not found.")

    forward = Shipment.query.filter_by(order_id=order.id, is_return=False).first()
    pickup_location = (current_app.config.get("SHIPROCKET_PICKUP_LOCATION") or "Primary").strip()
    ret_order_num = f"RET-{order.order_number}"
    payload = {
        "order_id": ret_order_num,
        "order_date": utcnow().strftime("%Y-%m-%d"),
        "pickup_customer_name": order.full_name,
        "pickup_address": order.shipping_address,
        "pickup_city": order.city,
        "pickup_state": order.state,
        "pickup_country": "India",
        "pickup_pincode": order.pin_code,
        "pickup_email": order.email,
        "pickup_phone": order.phone,
        "shipping_customer_name": "OREVO Returns Studio",
        "shipping_address": pickup_location,
        "shipping_city": "Jaipur",
        "shipping_country": "India",
        "shipping_pincode": get_shiprocket_status()["pickup_pincode"],
        "shipping_state": "Rajasthan",
        "shipping_phone": "+918000495747",
        "order_items": [
            {
                "name": item.product_name[:120],
                "sku": item.sku[:45],
                "units": int(item.quantity or 1),
                "selling_price": float(item.unit_price),
            }
            for item in order.items
        ],
        "payment_method": "Prepaid",
        "sub_total": float(order.total_amount),
        "length": 30,
        "breadth": 25,
        "height": 4,
        "weight": _order_total_weight_kg(order),
    }

    res = _sr_request("POST", "/orders/create/return", json_payload=payload)
    sr_oid = str(res.get("order_id") or "")
    sr_sid = str(res.get("shipment_id") or "")
    ret_ship = Shipment(
        order_id=order.id,
        shiprocket_order_id=sr_oid or None,
        shiprocket_shipment_id=sr_sid or None,
        awb_code=res.get("awb_code"),
        courier_name=res.get("courier_name"),
        shipment_status="return_initiated",
        is_return=True,
        tracking_payload_json=json.dumps(res),
        notes=reason[:250] if reason else "Customer requested return",
    )
    db.session.add(ret_ship)
    db.session.add(
        OrderStatusHistory(
            order_id=order.id,
            old_status=order.order_status,
            new_status=order.order_status,
            payment_status=order.payment_status,
            note=f"Return shipment initiated ({sr_sid or sr_oid or ret_order_num}): {reason}",
            changed_by=admin_user_id,
        )
    )
    log_audit("shiprocket_return_created", "order", order.id, f"Return shipment for {order.order_number}", user_id=admin_user_id)
    db.session.commit()
    return ret_ship
