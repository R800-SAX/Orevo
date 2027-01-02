from flask import Blueprint, request, jsonify, current_app
from flask_login import current_user
from app.extensions import db, csrf
from app.models import Order
from app.services.payment_service import (
    get_razorpay_status,
    create_razorpay_order,
    verify_and_capture_payment,
    record_payment_link_reference,
    verify_webhook_signature,
    handle_webhook_event,
)
from app.services.inventory_service import restore_stock_for_order
from app.services.notification_service import dispatch_payment_confirmed_notifications
from app.services.shipping_service import auto_create_shipment_for_confirmed_order

payments_bp = Blueprint("payments", __name__, url_prefix="/api/payments")


def _notify_payment_confirmed(order: Order, payment=None):
    try:
        dispatch_payment_confirmed_notifications(order, payment=payment)
    except Exception as exc:
        current_app.logger.warning(f"Payment confirmation notification error: {exc}")


def _sync_after_payment(order: Order, payment=None):
    try:
        from app.services.google_sheets_service import enqueue_sync_task, process_sync_queue
        enqueue_sync_task("order", order.id, action="upsert")
        if payment:
            enqueue_sync_task("payment", payment.id, action="upsert")
        if order.user_id:
            enqueue_sync_task("customer", order.user_id, action="upsert")
        enqueue_sync_task("summary", "global", action="refresh_summary")
        process_sync_queue(limit=20)
    except Exception as exc:
        current_app.logger.warning(f"Payment sheets sync enqueue error: {exc}")


@payments_bp.route("/status", methods=["GET"])
def payment_integration_status():
    """Public-safe Razorpay Test Mode status (never exposes secrets)."""
    status = get_razorpay_status()
    return jsonify({"razorpay": status}), 200


def _resolve_order(order_id, order_number):
    """Resolve an Order by integer ID or order_number, raising ValueError on malformed ID."""
    if order_number:
        return Order.query.filter_by(order_number=order_number).first()
    if order_id not in (None, ""):
        try:
            oid = int(order_id)
        except (TypeError, ValueError):
            raise ValueError("Invalid order_id.")
        return db.session.get(Order, oid)
    return None


def _check_order_access(order: Order):
    """Prevent IDOR/tampering on registered customer orders."""
    if order.user_id:
        if not current_user.is_authenticated or (not current_user.is_admin and order.user_id != current_user.id):
            return jsonify({"error": "Unauthorized access to order."}), 403
    return None


@payments_bp.route("/create-order", methods=["POST"])
def create_payment_order():
    data = request.get_json(silent=True) or {}
    order_id = data.get("order_id")
    order_number = (data.get("order_number") or "").strip().upper()

    try:
        order = _resolve_order(order_id, order_number)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    if not order:
        return jsonify({"error": "Order not found."}), 404

    auth_err = _check_order_access(order)
    if auth_err:
        return auth_err

    try:
        payload = create_razorpay_order(order)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({"error": str(exc), "code": "RAZORPAY_NOT_CONFIGURED", "status_label": "Pending Configuration"}), 503
    except Exception as exc:
        current_app.logger.error(f"Razorpay create-order error: {exc}")
        return jsonify({"error": "Failed to initialize Razorpay order."}), 502

    return jsonify({"payment_order": payload}), 200


@payments_bp.route("/verify", methods=["POST"])
def verify_payment():
    data = request.get_json(silent=True) or {}
    order_id = data.get("order_id")
    order_number = (data.get("order_number") or "").strip().upper()
    razorpay_order_id = (data.get("razorpay_order_id") or "").strip()
    razorpay_payment_id = (data.get("razorpay_payment_id") or "").strip()
    razorpay_signature = (data.get("razorpay_signature") or "").strip()

    if not razorpay_order_id or not razorpay_payment_id or not razorpay_signature:
        return jsonify({"error": "Missing Razorpay payment verification parameters."}), 400

    try:
        order = _resolve_order(order_id, order_number)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    if not order:
        return jsonify({"error": "Order not found."}), 404

    auth_err = _check_order_access(order)
    if auth_err:
        return auth_err

    try:
        payment = verify_and_capture_payment(
            order=order,
            razorpay_order_id=razorpay_order_id,
            razorpay_payment_id=razorpay_payment_id,
            razorpay_signature=razorpay_signature,
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    _sync_after_payment(order, payment)
    _notify_payment_confirmed(order, payment=payment)
    auto_create_shipment_for_confirmed_order(order)
    return jsonify(
        {
            "message": "Payment verified successfully.",
            "order": order.to_dict(),
            "payment": payment.to_dict(),
        }
    ), 200


@payments_bp.route("/submit-reference", methods=["POST"])
def submit_payment_reference():
    """
    Save customer's Razorpay.me / UPI transaction reference for admin verification.
    Keeps payment_status='pending' until verified by an admin or gateway webhook.
    """
    data = request.get_json(silent=True) or {}
    order_id = data.get("order_id")
    order_number = (data.get("order_number") or "").strip().upper()
    reference_id = (data.get("payment_reference") or data.get("razorpay_payment_id") or "").strip()
    note = (data.get("note") or "").strip()

    try:
        order = _resolve_order(order_id, order_number)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    if not order:
        return jsonify({"error": "Order not found."}), 404

    auth_err = _check_order_access(order)
    if auth_err:
        return auth_err
    if not order.user_id and not order_number:
        return jsonify({"error": "Order number is required for guest payment reference submission."}), 400

    try:
        payment = record_payment_link_reference(order=order, reference_id=reference_id, note=note)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 503

    _sync_after_payment(order, payment)
    return jsonify(
        {
            "message": "Payment reference submitted. Our team will verify it shortly.",
            "order": order.to_dict(),
            "payment": payment.to_dict(),
        }
    ), 200


@payments_bp.route("/webhook", methods=["POST"])
@csrf.exempt
def razorpay_webhook():
    signature = request.headers.get("X-Razorpay-Signature", "")
    raw_body = request.get_data()

    if not verify_webhook_signature(raw_body, signature):
        return jsonify({"error": "Invalid webhook signature."}), 400

    payload = request.get_json(silent=True) or {}
    result = handle_webhook_event(payload)

    if result.get("handled") and result.get("order_id"):
        order = db.session.get(Order, result["order_id"])
        if order:
            if result.get("status") == "paid":
                _notify_payment_confirmed(order)
                auto_create_shipment_for_confirmed_order(order)
            elif result.get("status") == "refunded":
                restore_stock_for_order(order, change_type="refund_restore")
                db.session.commit()
            if result.get("status") != "already_paid":
                _sync_after_payment(order)

    return jsonify({"status": "ok", "result": result}), 200
