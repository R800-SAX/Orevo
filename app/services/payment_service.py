import hmac
import hashlib
import json
import uuid
import razorpay
from flask import current_app
from app.extensions import db
from app.models import Order, Payment, BusinessSetting, OrderStatusHistory
from app.models.user import utcnow
from app.utils.security import log_audit


def get_razorpay_payment_link() -> str:
    """
    Return the configured Razorpay.me / rzp.io payment link (env first, then BusinessSetting).
    Only https://razorpay.me/ and https://rzp.io/ URLs are accepted.
    """
    raw = (current_app.config.get("RAZORPAY_PAYMENT_LINK") or "").strip()
    if not raw:
        try:
            row = BusinessSetting.query.filter_by(setting_key="razorpay_payment_link").first()
            if row and row.setting_value:
                raw = row.setting_value.strip()
        except Exception:
            raw = ""
    if raw and (raw.startswith("https://razorpay.me/") or raw.startswith("https://rzp.io/")):
        return raw.rstrip("/")
    return ""


def get_razorpay_status() -> dict:
    """
    Inspect Razorpay Test & Live API credentials and hosted payment link without exposing secrets.
    Supports both rzp_test_* (Test Mode) and rzp_live_* (Live Mode).
    """
    key_id = (current_app.config.get("RAZORPAY_KEY_ID") or "").strip()
    key_secret = (current_app.config.get("RAZORPAY_KEY_SECRET") or "").strip()
    webhook_secret = (current_app.config.get("RAZORPAY_WEBHOOK_SECRET") or "").strip()
    payment_link = get_razorpay_payment_link()
    payment_link_ok = bool(payment_link)

    has_placeholder = (
        not key_id
        or not key_secret
        or "xxxxxxxx" in key_id
        or "xxxxxxxx" in key_secret
    )
    if has_placeholder:
        return {
            "configured": False,
            "mode": "unconfigured",
            "status_label": "Pending Configuration",
            "webhook_configured": False,
            "key_id_masked": None,
            "payment_link": payment_link or None,
            "payment_link_configured": payment_link_ok,
            "checkout_flow": "payment_link" if payment_link_ok else "unconfigured",
            "message": (
                "Razorpay.me payment link is connected for checkout (order remains pending until transaction reference verification); API keys (rzp_test_* or rzp_live_*) are Pending Configuration."
                if payment_link_ok
                else "Razorpay API credentials are not configured. Set RAZORPAY_KEY_ID (rzp_test_* or rzp_live_*) and RAZORPAY_KEY_SECRET."
            ),
        }

    is_test = key_id.startswith("rzp_test_")
    is_live = key_id.startswith("rzp_live_")
    if not (is_test or is_live):
        return {
            "configured": False,
            "mode": "invalid_key",
            "status_label": "Pending Configuration (Invalid Key)",
            "webhook_configured": False,
            "key_id_masked": f"{key_id[:9]}••••" if len(key_id) >= 9 else None,
            "payment_link": payment_link or None,
            "payment_link_configured": payment_link_ok,
            "checkout_flow": "payment_link" if payment_link_ok else "unconfigured",
            "message": "Invalid RAZORPAY_KEY_ID format. Must begin with rzp_test_ or rzp_live_.",
        }

    mode = "live" if is_live else "test"
    masked = f"{key_id[:12]}••••{key_id[-4:]}" if len(key_id) > 16 else f"{key_id[:9]}••••"
    webhook_ok = bool(webhook_secret and "xxxxxxxx" not in webhook_secret)
    return {
        "configured": True,
        "mode": mode,
        "status_label": "Live Mode Active" if is_live else "Test Mode Active",
        "webhook_configured": webhook_ok,
        "key_id_masked": masked,
        "payment_link": payment_link or None,
        "payment_link_configured": payment_link_ok,
        "checkout_flow": "api_live" if is_live else "api_test",
        "message": (
            "Razorpay Checkout is active in LIVE MODE (real payments enabled)."
            if is_live
            else "Razorpay Checkout is configured in Test Mode (no real payments are processed)."
        ),
    }


def is_razorpay_configured() -> bool:
    return get_razorpay_status()["configured"]


def get_razorpay_client():
    status = get_razorpay_status()
    if not status["configured"]:
        raise RuntimeError(status["message"])
    return razorpay.Client(
        auth=(current_app.config["RAZORPAY_KEY_ID"].strip(), current_app.config["RAZORPAY_KEY_SECRET"].strip())
    )


def create_razorpay_order(order: Order) -> dict:
    """Create a server-side Razorpay order (Test or Live mode) and store a pending Payment record."""
    if order.payment_status == "paid":
        raise ValueError("This order has already been paid.")

    status = get_razorpay_status()
    if not status["configured"]:
        raise RuntimeError(status["message"])

    mode = status["mode"]
    gateway_label = "Razorpay (Live Mode)" if mode == "live" else "Razorpay (Test Mode)"

    existing_created = Payment.query.filter_by(
        order_id=order.id, payment_method="RAZORPAY", status="created"
    ).first()
    if existing_created and existing_created.razorpay_order_id:
        return {
            "razorpay_order_id": existing_created.razorpay_order_id,
            "amount": int(round(float(order.total_amount) * 100)),
            "currency": "INR",
            "key_id": current_app.config["RAZORPAY_KEY_ID"].strip(),
            "order_number": order.order_number,
            "mode": mode,
        }

    client = get_razorpay_client()
    amount_paise = int(round(float(order.total_amount) * 100))
    rzp_order = client.order.create(
        {
            "amount": amount_paise,
            "currency": "INR",
            "receipt": order.order_number,
            "notes": {
                "orevo_order_id": str(order.id),
                "order_number": order.order_number,
                "customer_email": order.email,
                "environment": mode,
            },
        }
    )

    tx_id = f"TXN-{uuid.uuid4().hex[:12].upper()}"
    payment = Payment(
        order_id=order.id,
        transaction_id=tx_id,
        razorpay_order_id=rzp_order["id"],
        payment_method="RAZORPAY",
        payment_gateway=gateway_label,
        amount=order.total_amount,
        currency="INR",
        status="created",
        gateway_response=json.dumps(rzp_order),
    )
    db.session.add(payment)
    log_audit("razorpay_order_created", "payment", tx_id, f"Razorpay {mode.upper()} order {rzp_order['id']} for {order.order_number}")
    db.session.commit()

    return {
        "razorpay_order_id": rzp_order["id"],
        "amount": amount_paise,
        "currency": "INR",
        "key_id": current_app.config["RAZORPAY_KEY_ID"].strip(),
        "order_number": order.order_number,
        "mode": mode,
    }


def verify_razorpay_signature(razorpay_order_id: str, razorpay_payment_id: str, razorpay_signature: str) -> bool:
    status = get_razorpay_status()
    if not status["configured"]:
        return False
    secret = (current_app.config.get("RAZORPAY_KEY_SECRET") or "").strip()
    payload = f"{razorpay_order_id}|{razorpay_payment_id}".encode("utf-8")
    expected = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, razorpay_signature or "")


def verify_and_capture_payment(
    order: Order,
    razorpay_order_id: str,
    razorpay_payment_id: str,
    razorpay_signature: str,
) -> Payment:
    """
    Verify Razorpay HMAC SHA-256 signature server-side, prevent duplicate processing,
    and update Payment + Order statuses atomically under row lock.
    """
    locked_order = Order.query.filter_by(id=order.id).with_for_update().first()
    if locked_order:
        order = locked_order

    if order.payment_status == "paid":
        raise ValueError("Duplicate payment blocked: order is already marked as paid.")

    duplicate = Payment.query.filter_by(razorpay_payment_id=razorpay_payment_id).first()
    if duplicate and duplicate.status == "paid":
        raise ValueError("Duplicate payment ID detected.")

    if not verify_razorpay_signature(razorpay_order_id, razorpay_payment_id, razorpay_signature):
        failed_payment = Payment.query.filter_by(
            order_id=order.id, razorpay_order_id=razorpay_order_id
        ).first()
        if failed_payment:
            failed_payment.status = "failed"
            failed_payment.razorpay_payment_id = razorpay_payment_id
        order.payment_status = "failed"
        log_audit("payment_signature_failed", "order", order.id, f"Invalid signature for {order.order_number}")
        db.session.commit()
        raise ValueError("Payment signature verification failed.")

    status = get_razorpay_status()
    gateway_label = "Razorpay (Live Mode)" if status.get("mode") == "live" else "Razorpay (Test Mode)"

    payment = Payment.query.filter_by(
        order_id=order.id, razorpay_order_id=razorpay_order_id
    ).first()
    if not payment:
        payment = Payment(
            order_id=order.id,
            transaction_id=f"TXN-{uuid.uuid4().hex[:12].upper()}",
            razorpay_order_id=razorpay_order_id,
            payment_method="RAZORPAY",
            payment_gateway=gateway_label,
            amount=order.total_amount,
            currency="INR",
        )
        db.session.add(payment)

    payment.razorpay_payment_id = razorpay_payment_id
    payment.razorpay_signature = razorpay_signature
    payment.status = "paid"
    payment.paid_at = utcnow()

    order.payment_status = "paid"
    old_status = order.order_status
    if order.order_status == "pending":
        order.order_status = "confirmed"
    db.session.add(
        OrderStatusHistory(
            order_id=order.id,
            old_status=old_status,
            new_status=order.order_status,
            payment_status="paid",
            note=f"Razorpay signature verified ({razorpay_payment_id})",
        )
    )

    log_audit("payment_verified", "payment", payment.transaction_id, f"Verified payment {razorpay_payment_id} ({status.get('mode')}) for {order.order_number}")
    db.session.commit()
    return payment


def record_payment_link_reference(order: Order, reference_id: str, note: str = "") -> Payment:
    """
    Record a customer-submitted Razorpay.me / UPI transaction reference for admin verification.
    Never marks order.payment_status as 'paid' automatically.
    """
    if order.payment_method != "RAZORPAY":
        raise ValueError("Transaction references are only accepted for Razorpay orders.")
    if order.payment_status == "paid":
        raise ValueError("This order is already marked as paid.")

    payment_link = get_razorpay_payment_link()
    if not payment_link:
        raise RuntimeError("Razorpay.me payment link is not configured.")

    cleaned_ref = (reference_id or "").strip()
    if len(cleaned_ref) < 4 or len(cleaned_ref) > 100:
        raise ValueError("Please enter a valid Razorpay Payment ID or UPI UTR reference (4–100 characters).")

    duplicate = Payment.query.filter(
        Payment.razorpay_payment_id == cleaned_ref,
        Payment.order_id != order.id,
    ).first()
    if duplicate:
        raise ValueError("This payment reference ID is already linked to another order.")

    payment = Payment.query.filter_by(
        order_id=order.id, payment_method="RAZORPAY", payment_gateway="Razorpay.me"
    ).first()
    if not payment:
        payment = Payment(
            order_id=order.id,
            transaction_id=f"RZPL-{uuid.uuid4().hex[:10].upper()}",
            payment_method="RAZORPAY",
            payment_gateway="Razorpay.me",
            amount=order.total_amount,
            currency="INR",
        )
        db.session.add(payment)

    payment.razorpay_payment_id = cleaned_ref
    payment.status = "pending"
    payment.gateway_response = json.dumps(
        {
            "payment_link": payment_link,
            "reference_id": cleaned_ref,
            "note": (note or "").strip()[:200],
            "verification": "awaiting_admin_review",
        }
    )
    order.payment_status = "pending"

    log_audit(
        "payment_reference_submitted",
        "payment",
        payment.transaction_id,
        f"Razorpay.me reference '{cleaned_ref}' submitted for {order.order_number} (awaiting verification)",
    )
    db.session.commit()
    return payment


def verify_webhook_signature(raw_body: bytes, signature: str) -> bool:
    secret = (current_app.config.get("RAZORPAY_WEBHOOK_SECRET") or "").strip()
    if not secret or "xxxxxxxx" in secret or not signature:
        return False
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def handle_webhook_event(event_payload: dict) -> dict:
    event = event_payload.get("event", "")
    entity = (event_payload.get("payload") or {}).get("payment", {}).get("entity", {})
    rzp_order_id = entity.get("order_id")
    rzp_payment_id = entity.get("id")

    if not rzp_order_id:
        return {"handled": False, "reason": "No order_id in webhook payload."}

    payment = Payment.query.filter_by(razorpay_order_id=rzp_order_id).first()
    if not payment:
        return {"handled": False, "reason": f"Payment record for {rzp_order_id} not found."}

    order = payment.order
    if event in ("payment.captured", "order.paid"):
        if payment.status != "paid":
            payment.razorpay_payment_id = rzp_payment_id or payment.razorpay_payment_id
            payment.status = "paid"
            payment.paid_at = utcnow()
            payment.gateway_response = json.dumps(event_payload)
            if order:
                old_status = order.order_status
                order.payment_status = "paid"
                if order.order_status == "pending":
                    order.order_status = "confirmed"
                db.session.add(
                    OrderStatusHistory(
                        order_id=order.id,
                        old_status=old_status,
                        new_status=order.order_status,
                        payment_status="paid",
                        note=f"Razorpay webhook {event} ({rzp_payment_id or rzp_order_id})",
                    )
                )
            db.session.commit()
            return {"handled": True, "status": "paid", "order_id": order.id if order else None}
        return {"handled": True, "status": "already_paid", "order_id": order.id if order else None}

    if event == "payment.failed":
        if payment.status != "paid":
            payment.razorpay_payment_id = rzp_payment_id or payment.razorpay_payment_id
            payment.status = "failed"
            payment.gateway_response = json.dumps(event_payload)
            if order:
                order.payment_status = "failed"
            db.session.commit()
            return {"handled": True, "status": "failed", "order_id": order.id if order else None}

    if event == "refund.processed":
        payment.status = "refunded"
        payment.refunded_at = utcnow()
        payment.gateway_response = json.dumps(event_payload)
        if order:
            order.payment_status = "refunded"
            order.order_status = "refunded"
        db.session.commit()
        return {"handled": True, "status": "refunded", "order_id": order.id if order else None}

    return {"handled": False, "reason": f"Ignored event {event}"}
