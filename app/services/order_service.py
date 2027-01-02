import uuid
from decimal import Decimal, ROUND_HALF_UP
from flask import current_app
from app.extensions import db
from app.models import (
    Order,
    OrderItem,
    OrderStatusHistory,
    Payment,
    Coupon,
    CouponUsage,
    Product,
    ProductVariant,
    BusinessSetting,
    CustomOrder,
    ORDER_STATUSES,
)
from app.models.user import utcnow
from app.services.inventory_service import deduct_stock_for_items, restore_stock_for_order
from app.services.notification_service import (
    infer_product_color,
    dispatch_payment_confirmed_notifications,
    dispatch_order_status_notifications,
    record_customer_notification,
)
from app.utils.security import log_audit


def _money(val) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def get_shipping_config() -> tuple[Decimal, Decimal]:
    fee_setting = BusinessSetting.query.filter_by(setting_key="shipping_fee").first()
    threshold_setting = BusinessSetting.query.filter_by(setting_key="free_shipping_threshold").first()
    fee = _money(fee_setting.setting_value) if fee_setting and fee_setting.setting_value else _money(current_app.config.get("DEFAULT_SHIPPING_FEE", 0))
    threshold = _money(threshold_setting.setting_value) if threshold_setting and threshold_setting.setting_value else _money(current_app.config.get("FREE_SHIPPING_THRESHOLD", 0))
    return fee, threshold


def calculate_shipping(subtotal: Decimal) -> Decimal:
    if subtotal <= 0:
        return Decimal("0.00")
    fee, threshold = get_shipping_config()
    if fee <= 0:
        return Decimal("0.00")
    return Decimal("0.00") if subtotal >= threshold else fee


def validate_and_calculate_coupon(code: str, subtotal: Decimal):
    if not code:
        return None, Decimal("0.00")
    coupon = Coupon.query.filter_by(code=code.strip().upper()).first()
    if not coupon or not coupon.is_active:
        raise ValueError("Invalid or inactive coupon code.")

    now = utcnow()
    if coupon.valid_from and now < coupon.valid_from:
        raise ValueError("This coupon is not active yet.")
    if coupon.valid_until and now > coupon.valid_until:
        raise ValueError("This coupon has expired.")
    if coupon.usage_limit is not None and coupon.used_count >= coupon.usage_limit:
        raise ValueError("This coupon has reached its usage limit.")
    if subtotal < _money(coupon.min_order_amount):
        raise ValueError(f"Minimum order amount of ₹{coupon.min_order_amount} required for this coupon.")

    if coupon.discount_type == "percent":
        discount = _money(subtotal * (_money(coupon.discount_value) / Decimal("100")))
        if coupon.max_discount_amount is not None:
            discount = min(discount, _money(coupon.max_discount_amount))
    else:
        discount = min(_money(coupon.discount_value), subtotal)

    return coupon, discount


def generate_order_number() -> str:
    date_part = utcnow().strftime("%Y%m%d")
    suffix = uuid.uuid4().hex[:6].upper()
    return f"ORV-{date_part}-{suffix}"


def _trigger_sheets_sync(order: Order):
    try:
        from app.services.google_sheets_service import enqueue_sync_task, process_sync_queue
        enqueue_sync_task("order", order.id, action="upsert")
        if order.user_id:
            enqueue_sync_task("customer", order.user_id, action="upsert")
        for item in order.items:
            if item.product_id:
                enqueue_sync_task("product", item.product_id, action="upsert")
        for payment in order.payments:
            enqueue_sync_task("payment", payment.id, action="upsert")
        enqueue_sync_task("summary", "global", action="refresh_summary")
        process_sync_queue(limit=20)
    except Exception as exc:
        current_app.logger.warning(f"Non-blocking Google Sheets sync error: {exc}")


def create_order_from_cart(
    cart,
    shipping_data: dict,
    payment_method: str,
    user=None,
    coupon_code: str = None,
    notes: str = None,
) -> Order:
    if not cart or not cart.items:
        raise ValueError("Your shopping bag is empty.")

    method = (payment_method or "COD").strip().upper()
    if method not in ("COD", "RAZORPAY"):
        raise ValueError("Payment method must be COD or RAZORPAY.")
    if method == "COD":
        city_val = (shipping_data.get("city") or "").strip().lower()
        if "jaipur" not in city_val:
            raise ValueError("Cash on Delivery (COD) is available only for Jaipur. Please select Razorpay for other cities.")

    # Compute line items and validate product availability
    items_payload = []
    subtotal = Decimal("0.00")
    for c_item in cart.items:
        product = db.session.get(Product, c_item.product_id)
        variant = db.session.get(ProductVariant, c_item.variant_id)
        if not product or product.status != "active" or not variant:
            raise ValueError("One or more items in your bag are no longer available.")
        unit_price = _money(product.effective_price)
        line_total = _money(unit_price * c_item.quantity)
        subtotal += line_total
        items_payload.append(
            {
                "product": product,
                "variant": variant,
                "variant_id": variant.id,
                "quantity": int(c_item.quantity),
                "unit_price": unit_price,
                "cost_price": _money(product.cost_price),
                "line_total": line_total,
                "color": c_item.selected_color or product.color or infer_product_color(product.name),
                "design_name": product.name,
                "customization_details": c_item.customization_details,
                "custom_design_url": c_item.custom_design_url,
                "custom_order_id": c_item.custom_order_id,
            }
        )

    effective_coupon_code = coupon_code or (cart.coupon.code if cart.coupon else None)
    coupon, discount_amount = validate_and_calculate_coupon(effective_coupon_code, subtotal)
    shipping_charges = calculate_shipping(subtotal - discount_amount)
    total_amount = _money(max(Decimal("0.00"), subtotal - discount_amount + shipping_charges))

    custom_order_ref = (shipping_data.get("custom_order_ref") or "").strip().upper() or None
    linked_custom = CustomOrder.query.filter_by(reference_number=custom_order_ref).first() if custom_order_ref else None
    checkout_custom_note = (shipping_data.get("customization_details") or "").strip() or None

    if items_payload:
        if linked_custom:
            if not items_payload[0]["customization_details"]:
                items_payload[0]["customization_details"] = (
                    f"{linked_custom.tshirt_type} / {linked_custom.tshirt_color} ({linked_custom.print_placement})"
                    + (f" — {linked_custom.custom_instructions}" if linked_custom.custom_instructions else "")
                )
            if not items_payload[0]["custom_design_url"]:
                items_payload[0]["custom_design_url"] = linked_custom.front_preview_url or linked_custom.back_preview_url
            if not items_payload[0]["custom_order_id"]:
                items_payload[0]["custom_order_id"] = linked_custom.id
        elif checkout_custom_note and not items_payload[0]["customization_details"]:
            items_payload[0]["customization_details"] = checkout_custom_note

    est_setting = BusinessSetting.query.filter_by(setting_key="estimated_delivery_timeframe").first()
    est_delivery = (
        (est_setting.setting_value or "").strip()
        if est_setting and est_setting.setting_value
        else (current_app.config.get("ESTIMATED_DELIVERY_TIMEFRAME") or "").strip()
    ) or None

    whatsapp_consent = bool(shipping_data.get("whatsapp_consent"))
    whatsapp_number = (shipping_data.get("whatsapp_number") or shipping_data["phone"]).strip() if whatsapp_consent or shipping_data.get("whatsapp_number") else None

    order_number = generate_order_number()
    order = Order(
        order_number=order_number,
        user_id=user.id if user and getattr(user, "is_authenticated", False) else None,
        full_name=shipping_data["full_name"].strip(),
        email=shipping_data["email"].strip().lower(),
        phone=shipping_data["phone"].strip(),
        whatsapp_number=whatsapp_number,
        whatsapp_consent=whatsapp_consent,
        shipping_address=shipping_data["shipping_address"].strip(),
        city=shipping_data["city"].strip(),
        state=shipping_data["state"].strip(),
        pin_code=shipping_data["pin_code"].strip(),
        subtotal=subtotal,
        discount_amount=discount_amount,
        shipping_charges=shipping_charges,
        total_amount=total_amount,
        coupon_id=coupon.id if coupon else None,
        coupon_code=coupon.code if coupon else None,
        payment_method=method,
        payment_status="pending",
        order_status="confirmed" if method == "COD" else "pending",
        custom_order_ref=linked_custom.reference_number if linked_custom else custom_order_ref,
        estimated_delivery=est_delivery,
        notes=(notes or "").strip() or None,
    )
    db.session.add(order)
    db.session.flush()

    # Atomically deduct inventory with FOR UPDATE locks
    deduct_stock_for_items(
        order_id=order.id,
        items=items_payload,
        user_id=order.user_id,
    )

    for entry in items_payload:
        db.session.add(
            OrderItem(
                order_id=order.id,
                product_id=entry["product"].id,
                variant_id=entry["variant"].id,
                product_name=entry["product"].name,
                sku=entry["variant"].sku,
                size=entry["variant"].size,
                color=entry["color"],
                design_name=entry["design_name"],
                customization_details=entry["customization_details"],
                custom_design_url=entry["custom_design_url"],
                custom_order_id=entry["custom_order_id"],
                quantity=entry["quantity"],
                unit_price=entry["unit_price"],
                cost_price=entry["cost_price"],
                line_total=entry["line_total"],
            )
        )

    db.session.add(
        OrderStatusHistory(
            order_id=order.id,
            old_status=None,
            new_status=order.order_status,
            payment_status=order.payment_status,
            note=f"Order placed ({method})",
            changed_by=order.user_id,
        )
    )

    if coupon:
        coupon.used_count += 1
        db.session.add(
            CouponUsage(
                coupon_id=coupon.id,
                order_id=order.id,
                user_id=order.user_id,
                discount_applied=discount_amount,
            )
        )

    if method == "COD":
        db.session.add(
            Payment(
                order_id=order.id,
                transaction_id=f"COD-{order.order_number}",
                payment_method="COD",
                payment_gateway="Cash on Delivery",
                amount=total_amount,
                currency="INR",
                status="pending",
            )
        )

    # Clear cart items and coupon
    for c_item in list(cart.items):
        db.session.delete(c_item)
    cart.coupon_id = None

    log_audit("order_created", "order", order.id, f"Order {order.order_number} ({method}) total ₹{total_amount}", user_id=order.user_id)
    db.session.commit()

    if order.user_id:
        try:
            record_customer_notification(
                user_id=order.user_id,
                notification_type="order_confirmed" if method == "COD" else "order_placed",
                title=f"Order Placed · {order.order_number}",
                message=f"Your order {order.order_number} (₹{float(order.total_amount):,.2f}) was received.",
                order_id=order.id,
                action_url=f"/account#orders?order={order.order_number}",
            )
        except Exception as exc:
            current_app.logger.warning(f"Customer in-app notification error: {exc}")

    _trigger_sheets_sync(order)
    if method == "COD":
        try:
            dispatch_payment_confirmed_notifications(order)
        except Exception as exc:
            current_app.logger.warning(f"COD confirmation notification error for {order.order_number}: {exc}")
        try:
            from app.services.shipping_service import auto_create_shipment_for_confirmed_order
            auto_create_shipment_for_confirmed_order(order)
        except Exception as exc:
            current_app.logger.warning(f"COD Shiprocket auto-create warning: {exc}")
    return order


def update_order_status(
    order: Order,
    new_status: str,
    payment_status: str = None,
    admin_user_id: int = None,
    note: str = None,
) -> Order:
    valid_statuses = set(ORDER_STATUSES)
    new_status = (new_status or "").strip().lower()
    if new_status not in valid_statuses:
        raise ValueError(f"Invalid order status '{new_status}'.")

    old_status = order.order_status
    old_payment_status = order.payment_status
    order.order_status = new_status

    if payment_status:
        valid_pay_statuses = {"pending", "paid", "failed", "refunded"}
        if payment_status not in valid_pay_statuses:
            raise ValueError(f"Invalid payment status '{payment_status}'.")
        order.payment_status = payment_status
        if payment_status == "paid" and not order.payments:
            db.session.add(
                Payment(
                    order_id=order.id,
                    transaction_id=f"ADM-{order.order_number}",
                    payment_method=order.payment_method,
                    payment_gateway="Razorpay.me (Admin Verified)" if order.payment_method == "RAZORPAY" else "Cash on Delivery",
                    amount=order.total_amount,
                    currency="INR",
                    status="paid",
                    paid_at=utcnow(),
                )
            )
        for p in order.payments:
            if payment_status == "paid" and p.status != "paid":
                p.status = "paid"
                p.paid_at = p.paid_at or utcnow()
            elif payment_status == "failed":
                p.status = "failed"
            elif payment_status == "pending" and p.status in ("failed",):
                p.status = "pending"
            elif payment_status == "refunded":
                p.status = "refunded"
                p.refunded_at = p.refunded_at or utcnow()

    if new_status in ("cancelled", "refunded") and old_status not in ("cancelled", "refunded"):
        restore_type = "refund_restore" if new_status == "refunded" else "cancellation_restore"
        restore_stock_for_order(order, change_type=restore_type, user_id=admin_user_id)
        if new_status == "refunded":
            order.payment_status = "refunded"
            for p in order.payments:
                p.status = "refunded"
                p.refunded_at = p.refunded_at or utcnow()

    clean_note = (note or "").strip() or None
    history_entry = None
    if new_status != old_status or order.payment_status != old_payment_status or clean_note:
        history_entry = OrderStatusHistory(
            order_id=order.id,
            old_status=old_status,
            new_status=new_status,
            payment_status=order.payment_status,
            note=clean_note or f"Status updated from {old_status} to {new_status}",
            changed_by=admin_user_id,
        )
        db.session.add(history_entry)
        db.session.flush()

    log_audit(
        "order_status_updated",
        "order",
        order.id,
        f"{order.order_number}: {old_status} -> {new_status}",
        user_id=admin_user_id,
    )
    db.session.commit()
    _trigger_sheets_sync(order)

    # Trigger automated customer notifications (non-blocking if external SMTP/WhatsApp fail)
    became_paid = order.payment_status == "paid" and old_payment_status != "paid"
    try:
        if became_paid:
            dispatch_payment_confirmed_notifications(order)
        if new_status != old_status and not (became_paid and old_status == "pending" and new_status == "confirmed"):
            dispatch_order_status_notifications(
                order,
                new_status=new_status,
                history_id=history_entry.id if history_entry else None,
                note=clean_note or "",
            )
    except Exception as exc:
        current_app.logger.warning(f"Notification dispatch error on order update {order.order_number}: {exc}")

    if new_status == "confirmed" and old_status != "confirmed":
        try:
            from app.services.shipping_service import auto_create_shipment_for_confirmed_order
            auto_create_shipment_for_confirmed_order(order)
        except Exception as exc:
            current_app.logger.warning(f"Order confirmation Shiprocket auto-create warning: {exc}")

    return order

    return order
