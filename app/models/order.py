from decimal import Decimal
from app.extensions import db
from app.models.user import utcnow

ORDER_STATUS_LABELS = {
    "pending": "Pending Payment",
    "confirmed": "Order Confirmed",
    "processing": "Processing",
    "customization_in_progress": "Customization in Progress",
    "ready_to_ship": "Ready to Ship",
    "shipped": "Shipped",
    "delivered": "Delivered",
    "cancelled": "Cancelled",
    "refunded": "Refunded",
}
ORDER_STATUSES = list(ORDER_STATUS_LABELS.keys())


class Coupon(db.Model):
    __tablename__ = "coupons"

    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(50), unique=True, nullable=False, index=True)
    description = db.Column(db.String(255), nullable=True)
    discount_type = db.Column(db.String(20), nullable=False, default="percent")  # percent, flat
    discount_value = db.Column(db.Numeric(12, 2), nullable=False)
    min_order_amount = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    max_discount_amount = db.Column(db.Numeric(12, 2), nullable=True)
    usage_limit = db.Column(db.Integer, nullable=True)
    used_count = db.Column(db.Integer, nullable=False, default=0)
    valid_from = db.Column(db.DateTime, nullable=True)
    valid_until = db.Column(db.DateTime, nullable=True)
    is_active = db.Column(db.Boolean, default=True, nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    def to_dict(self):
        return {
            "id": self.id,
            "code": self.code,
            "description": self.description,
            "discount_type": self.discount_type,
            "discount_value": float(self.discount_value),
            "min_order_amount": float(self.min_order_amount),
            "max_discount_amount": float(self.max_discount_amount) if self.max_discount_amount is not None else None,
            "usage_limit": self.usage_limit,
            "used_count": self.used_count,
            "valid_from": self.valid_from.isoformat() if self.valid_from else None,
            "valid_until": self.valid_until.isoformat() if self.valid_until else None,
            "is_active": self.is_active,
        }


class Order(db.Model):
    __tablename__ = "orders"

    id = db.Column(db.Integer, primary_key=True)
    order_number = db.Column(db.String(40), unique=True, nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    full_name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(160), nullable=False, index=True)
    phone = db.Column(db.String(24), nullable=False)
    shipping_address = db.Column(db.String(255), nullable=False)
    city = db.Column(db.String(100), nullable=False)
    state = db.Column(db.String(100), nullable=False)
    pin_code = db.Column(db.String(16), nullable=False)
    subtotal = db.Column(db.Numeric(12, 2), nullable=False)
    discount_amount = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    shipping_charges = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    total_amount = db.Column(db.Numeric(12, 2), nullable=False)
    coupon_id = db.Column(db.Integer, db.ForeignKey("coupons.id", ondelete="SET NULL"), nullable=True)
    coupon_code = db.Column(db.String(50), nullable=True)
    payment_method = db.Column(db.String(30), nullable=False)  # COD, RAZORPAY
    payment_status = db.Column(db.String(30), nullable=False, default="pending", index=True)  # pending, paid, failed, refunded
    order_status = db.Column(db.String(40), nullable=False, default="pending", index=True)
    whatsapp_number = db.Column(db.String(24), nullable=True)
    whatsapp_consent = db.Column(db.Boolean, nullable=False, default=False)
    custom_order_ref = db.Column(db.String(40), nullable=True, index=True)
    estimated_delivery = db.Column(db.String(120), nullable=True)
    notes = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False, index=True)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    user = db.relationship("User", back_populates="orders")
    coupon = db.relationship("Coupon")
    items = db.relationship("OrderItem", back_populates="order", cascade="all, delete-orphan")
    payments = db.relationship("Payment", back_populates="order", cascade="all, delete-orphan")
    status_history = db.relationship(
        "OrderStatusHistory",
        back_populates="order",
        cascade="all, delete-orphan",
        order_by="OrderStatusHistory.created_at.asc()",
    )
    notifications = db.relationship(
        "OrderNotification",
        back_populates="order",
        cascade="all, delete-orphan",
        order_by="OrderNotification.created_at.desc()",
    )
    shipments = db.relationship(
        "Shipment",
        back_populates="order",
        cascade="all, delete-orphan",
        order_by="Shipment.created_at.desc()",
    )

    def notification_summary(self) -> dict:
        email_rows = [n for n in self.notifications if n.channel == "email"]
        wa_rows = [n for n in self.notifications if n.channel == "whatsapp"]
        failed_count = sum(1 for n in self.notifications if n.status == "failed")
        return {
            "email_status": email_rows[0].status if email_rows else "none",
            "whatsapp_status": wa_rows[0].status if wa_rows else ("none" if self.whatsapp_consent else "no_consent"),
            "failed_count": failed_count,
            "total_count": len(self.notifications),
        }

    def to_dict(self, include_details: bool = False):
        data = {
            "id": self.id,
            "order_number": self.order_number,
            "user_id": self.user_id,
            "full_name": self.full_name,
            "email": self.email,
            "phone": self.phone,
            "whatsapp_number": self.whatsapp_number,
            "whatsapp_consent": self.whatsapp_consent,
            "shipping_address": self.shipping_address,
            "city": self.city,
            "state": self.state,
            "pin_code": self.pin_code,
            "subtotal": float(self.subtotal),
            "discount_amount": float(self.discount_amount),
            "shipping_charges": float(self.shipping_charges),
            "total_amount": float(self.total_amount),
            "coupon_code": self.coupon_code,
            "payment_method": self.payment_method,
            "payment_status": self.payment_status,
            "order_status": self.order_status,
            "order_status_label": ORDER_STATUS_LABELS.get(self.order_status, self.order_status.replace("_", " ").title()),
            "custom_order_ref": self.custom_order_ref,
            "estimated_delivery": self.estimated_delivery,
            "notes": self.notes,
            "items": [item.to_dict() for item in self.items],
            "payments": [p.to_dict() for p in self.payments],
            "latest_shipment": self.shipments[0].to_dict() if self.shipments else None,
            "notification_summary": self.notification_summary(),
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
        if include_details:
            data["status_history"] = [h.to_dict() for h in self.status_history]
            data["notifications"] = [n.to_dict() for n in self.notifications]
            data["shipments"] = [s.to_dict() for s in self.shipments]
        return data


class OrderItem(db.Model):
    __tablename__ = "order_items"

    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, index=True)
    product_id = db.Column(db.Integer, db.ForeignKey("products.id", ondelete="SET NULL"), nullable=True)
    variant_id = db.Column(db.Integer, db.ForeignKey("product_variants.id", ondelete="SET NULL"), nullable=True)
    product_name = db.Column(db.String(180), nullable=False)
    sku = db.Column(db.String(100), nullable=False)
    size = db.Column(db.String(16), nullable=False)
    color = db.Column(db.String(60), nullable=True)
    design_name = db.Column(db.String(180), nullable=True)
    customization_details = db.Column(db.Text, nullable=True)
    custom_design_url = db.Column(db.String(500), nullable=True)
    custom_order_id = db.Column(db.Integer, db.ForeignKey("custom_orders.id", ondelete="SET NULL"), nullable=True)
    quantity = db.Column(db.Integer, nullable=False)
    unit_price = db.Column(db.Numeric(12, 2), nullable=False)
    cost_price = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    line_total = db.Column(db.Numeric(12, 2), nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    order = db.relationship("Order", back_populates="items")
    product = db.relationship("Product")
    variant = db.relationship("ProductVariant")

    def to_dict(self):
        return {
            "id": self.id,
            "order_id": self.order_id,
            "product_id": self.product_id,
            "variant_id": self.variant_id,
            "product_name": self.product_name,
            "sku": self.sku,
            "size": self.size,
            "color": self.color,
            "design_name": self.design_name,
            "customization_details": self.customization_details,
            "custom_design_url": self.custom_design_url,
            "custom_order_id": self.custom_order_id,
            "quantity": self.quantity,
            "unit_price": float(self.unit_price),
            "cost_price": float(self.cost_price),
            "line_total": float(self.line_total),
            "image_url": self.product.primary_image_url if self.product else None,
        }


class Payment(db.Model):
    __tablename__ = "payments"

    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, index=True)
    transaction_id = db.Column(db.String(120), unique=True, nullable=False, index=True)
    razorpay_order_id = db.Column(db.String(120), unique=True, nullable=True, index=True)
    razorpay_payment_id = db.Column(db.String(120), unique=True, nullable=True, index=True)
    razorpay_signature = db.Column(db.String(255), nullable=True)
    payment_method = db.Column(db.String(40), nullable=False)  # COD, RAZORPAY
    payment_gateway = db.Column(db.String(40), nullable=False, default="Razorpay")
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    currency = db.Column(db.String(10), nullable=False, default="INR")
    status = db.Column(db.String(30), nullable=False, default="created", index=True)  # created, paid, failed, refunded
    gateway_response = db.Column(db.Text, nullable=True)
    paid_at = db.Column(db.DateTime, nullable=True)
    refunded_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False, index=True)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    order = db.relationship("Order", back_populates="payments")

    def to_dict(self):
        return {
            "id": self.id,
            "order_id": self.order_id,
            "order_number": self.order.order_number if self.order else None,
            "transaction_id": self.transaction_id,
            "razorpay_order_id": self.razorpay_order_id,
            "razorpay_payment_id": self.razorpay_payment_id,
            "payment_method": self.payment_method,
            "payment_gateway": self.payment_gateway,
            "amount": float(self.amount),
            "currency": self.currency,
            "status": self.status,
            "paid_at": self.paid_at.isoformat() if self.paid_at else None,
            "refunded_at": self.refunded_at.isoformat() if self.refunded_at else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class CouponUsage(db.Model):
    __tablename__ = "coupon_usage"

    id = db.Column(db.Integer, primary_key=True)
    coupon_id = db.Column(db.Integer, db.ForeignKey("coupons.id", ondelete="CASCADE"), nullable=False, index=True)
    order_id = db.Column(db.Integer, db.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    discount_applied = db.Column(db.Numeric(12, 2), nullable=False)
    used_at = db.Column(db.DateTime, default=utcnow, nullable=False)


class OrderStatusHistory(db.Model):
    __tablename__ = "order_status_history"

    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, index=True)
    old_status = db.Column(db.String(40), nullable=True)
    new_status = db.Column(db.String(40), nullable=False)
    payment_status = db.Column(db.String(30), nullable=True)
    note = db.Column(db.String(255), nullable=True)
    changed_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False, index=True)

    order = db.relationship("Order", back_populates="status_history")

    def to_dict(self):
        return {
            "id": self.id,
            "order_id": self.order_id,
            "old_status": self.old_status,
            "new_status": self.new_status,
            "new_status_label": ORDER_STATUS_LABELS.get(self.new_status, self.new_status.replace("_", " ").title()),
            "payment_status": self.payment_status,
            "note": self.note,
            "changed_by": self.changed_by,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class OrderNotification(db.Model):
    __tablename__ = "order_notifications"
    __table_args__ = (
        db.UniqueConstraint("event_key", "channel", name="uq_order_notif_event_channel"),
    )

    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, index=True)
    channel = db.Column(db.String(20), nullable=False, index=True)  # email, whatsapp
    event_type = db.Column(db.String(40), nullable=False)  # payment_confirmed, status_update
    event_key = db.Column(db.String(140), nullable=False, index=True)
    recipient = db.Column(db.String(180), nullable=False)
    subject = db.Column(db.String(255), nullable=True)
    payload_json = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(30), nullable=False, default="pending", index=True)  # pending, sent, failed, skipped
    provider = db.Column(db.String(50), nullable=False, default="smtp")  # smtp, whatsapp_cloud_api
    provider_message_id = db.Column(db.String(180), nullable=True)
    error_message = db.Column(db.Text, nullable=True)
    attempt_count = db.Column(db.Integer, nullable=False, default=0)
    max_attempts = db.Column(db.Integer, nullable=False, default=3)
    last_attempt_at = db.Column(db.DateTime, nullable=True)
    sent_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False, index=True)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    order = db.relationship("Order", back_populates="notifications")

    def to_dict(self):
        return {
            "id": self.id,
            "order_id": self.order_id,
            "channel": self.channel,
            "event_type": self.event_type,
            "event_key": self.event_key,
            "recipient": self.recipient,
            "subject": self.subject,
            "status": self.status,
            "provider": self.provider,
            "provider_message_id": self.provider_message_id,
            "error_message": self.error_message,
            "attempt_count": self.attempt_count,
            "max_attempts": self.max_attempts,
            "last_attempt_at": self.last_attempt_at.isoformat() if self.last_attempt_at else None,
            "sent_at": self.sent_at.isoformat() if self.sent_at else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class Shipment(db.Model):
    __tablename__ = "shipments"

    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, index=True)
    shiprocket_order_id = db.Column(db.String(80), nullable=True, index=True)
    shiprocket_shipment_id = db.Column(db.String(80), nullable=True, index=True)
    awb_code = db.Column(db.String(100), nullable=True, index=True)
    courier_company_id = db.Column(db.Integer, nullable=True)
    courier_name = db.Column(db.String(120), nullable=True)
    shipment_status = db.Column(db.String(60), nullable=False, default="created", index=True)
    is_return = db.Column(db.Boolean, nullable=False, default=False)
    label_url = db.Column(db.String(500), nullable=True)
    manifest_url = db.Column(db.String(500), nullable=True)
    tracking_url = db.Column(db.String(500), nullable=True)
    pickup_scheduled_date = db.Column(db.String(60), nullable=True)
    last_checkpoint = db.Column(db.String(255), nullable=True)
    tracking_payload_json = db.Column(db.Text, nullable=True)
    notes = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    order = db.relationship("Order", back_populates="shipments")

    def to_dict(self):
        return {
            "id": self.id,
            "order_id": self.order_id,
            "order_number": self.order.order_number if self.order else None,
            "shiprocket_order_id": self.shiprocket_order_id,
            "shiprocket_shipment_id": self.shiprocket_shipment_id,
            "awb_code": self.awb_code,
            "courier_company_id": self.courier_company_id,
            "courier_name": self.courier_name,
            "shipment_status": self.shipment_status,
            "is_return": self.is_return,
            "label_url": self.label_url,
            "manifest_url": self.manifest_url,
            "tracking_url": self.tracking_url,
            "pickup_scheduled_date": self.pickup_scheduled_date,
            "last_checkpoint": self.last_checkpoint,
            "notes": self.notes,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
