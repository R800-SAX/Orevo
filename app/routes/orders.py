from decimal import Decimal
from flask import Blueprint, request, jsonify
from flask_login import current_user, login_required
from app.extensions import db
from app.models import Order, ContactMessage, NewsletterSubscriber, CustomOrder
from app.routes.cart import get_or_create_cart, serialize_cart
from app.services.order_service import create_order_from_cart, validate_and_calculate_coupon
from app.utils.security import is_valid_email, is_valid_phone, is_valid_pin_code, rate_limit

orders_bp = Blueprint("orders", __name__, url_prefix="/api")


def _serialize_customer_order(order: Order) -> dict:
    data = order.to_dict(include_details=True)
    if order.custom_order_ref:
        co = CustomOrder.query.filter_by(reference_number=order.custom_order_ref).first()
        if co:
            data["linked_custom_order"] = co.to_dict(public_safe=True)
    return data


@orders_bp.route("/orders/create", methods=["POST"])
@rate_limit(max_calls=20, window_seconds=60)
def create_order():
    data = request.get_json(silent=True) or {}
    full_name = (data.get("full_name") or "").strip()
    email = (data.get("email") or "").strip().lower()
    phone = (data.get("phone") or "").strip()
    address = (data.get("address") or data.get("shipping_address") or "").strip()
    city = (data.get("city") or "").strip()
    state = (data.get("state") or "").strip()
    pin_code = (data.get("pin_code") or "").strip()
    payment_method = (data.get("payment_method") or "COD").strip().upper()
    coupon_code = (data.get("coupon_code") or "").strip() or None
    notes = (data.get("notes") or "").strip() or None
    whatsapp_consent = bool(data.get("whatsapp_consent"))
    whatsapp_number = (data.get("whatsapp_number") or "").strip() or None
    custom_order_ref = (data.get("custom_order_ref") or "").strip() or None
    customization_details = (data.get("customization_details") or "").strip() or None

    if len(full_name) < 2:
        return jsonify({"error": "Full name is required."}), 400
    if not is_valid_email(email):
        return jsonify({"error": "Valid email address is required."}), 400
    if not is_valid_phone(phone):
        return jsonify({"error": "Valid 10-digit phone number is required."}), 400
    if whatsapp_number and not is_valid_phone(whatsapp_number):
        return jsonify({"error": "Please enter a valid 10-digit WhatsApp number."}), 400
    if len(address) < 5:
        return jsonify({"error": "Complete street shipping address is required."}), 400
    if len(city) < 2 or len(state) < 2:
        return jsonify({"error": "City and State are required."}), 400
    if not is_valid_pin_code(pin_code):
        return jsonify({"error": "Valid 6-digit Indian PIN code is required."}), 400

    cart, _ = get_or_create_cart(create_if_missing=False)
    if not cart or not cart.items:
        return jsonify({"error": "Your shopping bag is empty."}), 400

    try:
        order = create_order_from_cart(
            cart=cart,
            shipping_data={
                "full_name": full_name,
                "email": email,
                "phone": phone,
                "whatsapp_number": whatsapp_number or phone,
                "whatsapp_consent": whatsapp_consent,
                "shipping_address": address,
                "city": city,
                "state": state,
                "pin_code": pin_code,
                "custom_order_ref": custom_order_ref,
                "customization_details": customization_details,
            },
            payment_method=payment_method,
            user=current_user,
            coupon_code=coupon_code,
            notes=notes,
        )
    except ValueError as exc:
        db.session.rollback()
        return jsonify({"error": str(exc)}), 400

    return jsonify({"message": "Order placed successfully.", "order": order.to_dict()}), 201


@orders_bp.route("/orders", methods=["GET"])
@login_required
def list_my_orders():
    orders = (
        Order.query.filter_by(user_id=current_user.id)
        .order_by(Order.created_at.desc())
        .all()
    )
    return jsonify({"orders": [_serialize_customer_order(o) for o in orders]}), 200


@orders_bp.route("/orders/<int:order_id>", methods=["GET"])
@login_required
def get_my_order(order_id):
    order = db.session.get(Order, order_id)
    if not order:
        return jsonify({"error": "Order not found."}), 404
    if not current_user.is_admin and order.user_id != current_user.id:
        return jsonify({"error": "Unauthorized access to order."}), 403
    return jsonify({"order": _serialize_customer_order(order)}), 200


@orders_bp.route("/orders/by-number/<string:order_number>", methods=["GET"])
@login_required
def get_my_order_by_number(order_number):
    order = Order.query.filter_by(order_number=order_number.strip().upper()).first()
    if not order:
        return jsonify({"error": "Order not found."}), 404
    if not current_user.is_admin and order.user_id != current_user.id:
        return jsonify({"error": "Unauthorized access to order."}), 403
    return jsonify({"order": _serialize_customer_order(order)}), 200


@orders_bp.route("/orders/track", methods=["POST"])
@rate_limit(max_calls=30, window_seconds=60)
def track_order():
    data = request.get_json(silent=True) or {}
    order_number = (data.get("order_number") or "").strip().upper()
    email = (data.get("email") or "").strip().lower()

    if not order_number or not email:
        return jsonify({"error": "Order ID and email are required to track your order."}), 400

    order = Order.query.filter_by(order_number=order_number, email=email).first()
    if not order:
        return jsonify({"error": "No matching order found for that Order ID and email."}), 404

    return jsonify({"order": order.to_dict(include_details=True)}), 200


@orders_bp.route("/coupons/apply", methods=["POST"])
def apply_coupon():
    data = request.get_json(silent=True) or {}
    code = (data.get("code") or "").strip().upper()

    cart, _ = get_or_create_cart(create_if_missing=False)
    if not cart or not cart.items:
        return jsonify({"error": "Add items to your bag before applying a coupon."}), 400

    if not code:
        cart.coupon_id = None
        db.session.commit()
        return jsonify({"message": "Coupon removed.", "cart": serialize_cart(cart)}), 200

    subtotal = sum((Decimal(str(i.to_dict()["line_total"])) for i in cart.items), Decimal("0.00"))
    try:
        coupon, discount = validate_and_calculate_coupon(code, subtotal)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    cart.coupon_id = coupon.id
    db.session.commit()
    return jsonify(
        {
            "message": f"Coupon {coupon.code} applied (saved ₹{discount:.2f}).",
            "discount_amount": float(discount),
            "cart": serialize_cart(cart),
        }
    ), 200


@orders_bp.route("/contact", methods=["POST"])
@rate_limit(max_calls=15, window_seconds=60)
def submit_contact():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    email = (data.get("email") or "").strip().lower()
    phone = (data.get("phone") or "").strip() or None
    subject = (data.get("subject") or "General Inquiry").strip()
    message = (data.get("message") or "").strip()

    if len(name) < 2:
        return jsonify({"error": "Name is required."}), 400
    if not is_valid_email(email):
        return jsonify({"error": "Valid email is required."}), 400
    if len(message) < 10:
        return jsonify({"error": "Message must be at least 10 characters."}), 400

    msg = ContactMessage(
        name=name,
        email=email,
        phone=phone,
        subject=subject,
        message=message,
    )
    db.session.add(msg)
    db.session.commit()
    return jsonify({"message": "Thank you for reaching out. Our OREVO studio team will respond shortly."}), 201


@orders_bp.route("/newsletter/subscribe", methods=["POST"])
@rate_limit(max_calls=20, window_seconds=60)
def subscribe_newsletter():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip().lower()

    if not is_valid_email(email):
        return jsonify({"error": "Please enter a valid email address."}), 400

    existing = NewsletterSubscriber.query.filter_by(email=email).first()
    if existing:
        if not existing.is_active:
            existing.is_active = True
            db.session.commit()
        return jsonify({"message": "You are already on the OREVO priority drop list."}), 200

    db.session.add(NewsletterSubscriber(email=email, is_active=True))
    db.session.commit()
    return jsonify({"message": "Welcome to OREVO. You now have first access to upcoming drops."}), 201
