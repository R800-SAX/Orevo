import hmac
import hashlib
import json
from app.models import Product, ProductVariant, Order, Payment, InventoryTransaction
from app.extensions import db


def test_cart_coupon_and_cod_order_with_inventory_and_cancel_restore(app, client, admin_client):
    with app.app_context():
        product = Product.query.filter_by(sku="ORV-OS-001").first()
        variant = ProductVariant.query.filter_by(product_id=product.id, size="L").first()
        initial_stock = variant.stock_quantity
        product_id = product.id
        variant_id = variant.id

    # Add to cart
    add_res = client.post("/api/cart/add", json={"product_id": product_id, "size": "L", "quantity": 2})
    assert add_res.status_code == 200
    cart = add_res.get_json()["cart"]
    assert cart["item_count"] == 2
    item_id = cart["items"][0]["id"]

    # Oversell guard
    over = client.put(f"/api/cart/update/{item_id}", json={"quantity": initial_stock + 50})
    assert over.status_code == 400

    # Apply coupon OREVO10
    coup = client.post("/api/coupons/apply", json={"code": "OREVO10"})
    assert coup.status_code == 200
    assert coup.get_json()["discount_amount"] > 0

    # Place COD Order
    order_res = client.post(
        "/api/orders/create",
        json={
            "full_name": "Kabir Verma",
            "email": "kabir@example.com",
            "phone": "+91 9822233445",
            "address": "18 MI Road, C-Scheme",
            "city": "Jaipur",
            "state": "Rajasthan",
            "pin_code": "302001",
            "payment_method": "COD",
        },
    )
    assert order_res.status_code == 201
    order = order_res.get_json()["order"]
    assert order["payment_method"] == "COD"
    assert order["order_status"] == "confirmed"

    # Verify inventory deducted & transaction recorded
    with app.app_context():
        v_after = db.session.get(ProductVariant, variant_id)
        assert v_after.stock_quantity == initial_stock - 2
        tx = InventoryTransaction.query.filter_by(order_id=order["id"], change_type="sale").first()
        assert tx is not None
        assert tx.quantity_change == -2

    # Admin cancels order -> stock restored idempotently
    cancel_res = admin_client.put(f"/api/admin/orders/{order['id']}/status", json={"order_status": "cancelled"})
    assert cancel_res.status_code == 200

    with app.app_context():
        v_restored = db.session.get(ProductVariant, variant_id)
        assert v_restored.stock_quantity == initial_stock


def test_razorpay_signature_verification_and_webhook_and_duplicate_block(app, client, monkeypatch):
    # Mock razorpay client order creation
    class FakeRazorpayOrderApi:
        def create(self, payload):
            return {"id": "order_rzp_test_999", "amount": payload["amount"], "currency": "INR", "status": "created"}

    class FakeRazorpayClient:
        order = FakeRazorpayOrderApi()

    monkeypatch.setattr("app.services.payment_service.get_razorpay_client", lambda: FakeRazorpayClient())

    with app.app_context():
        product = Product.query.filter_by(sku="ORV-OS-002").first()
        pid = product.id

    client.post("/api/cart/add", json={"product_id": pid, "size": "M", "quantity": 1})
    order_res = client.post(
        "/api/orders/create",
        json={
            "full_name": "Neha Kapoor",
            "email": "neha@example.com",
            "phone": "+91 9876543210",
            "address": "12 Indiranagar 100ft Rd",
            "city": "Bengaluru",
            "state": "Karnataka",
            "pin_code": "560038",
            "payment_method": "RAZORPAY",
        },
    )
    assert order_res.status_code == 201
    order_id = order_res.get_json()["order"]["id"]

    # Create server-side Razorpay order
    rzp_create = client.post("/api/payments/create-order", json={"order_id": order_id})
    assert rzp_create.status_code == 200
    rzp_order_id = rzp_create.get_json()["payment_order"]["razorpay_order_id"]
    assert rzp_order_id == "order_rzp_test_999"

    # Bad signature must fail
    bad_verify = client.post(
        "/api/payments/verify",
        json={
            "order_id": order_id,
            "razorpay_order_id": rzp_order_id,
            "razorpay_payment_id": "pay_bad_001",
            "razorpay_signature": "forged_signature",
        },
    )
    assert bad_verify.status_code == 400

    # Valid HMAC SHA-256 signature must succeed
    secret = app.config["RAZORPAY_KEY_SECRET"].encode("utf-8")
    pay_id = "pay_valid_001"
    valid_sig = hmac.new(secret, f"{rzp_order_id}|{pay_id}".encode("utf-8"), hashlib.sha256).hexdigest()

    good_verify = client.post(
        "/api/payments/verify",
        json={
            "order_id": order_id,
            "razorpay_order_id": rzp_order_id,
            "razorpay_payment_id": pay_id,
            "razorpay_signature": valid_sig,
        },
    )
    assert good_verify.status_code == 200
    assert good_verify.get_json()["order"]["payment_status"] == "paid"

    # Duplicate payment attempt must be blocked
    dup_verify = client.post(
        "/api/payments/verify",
        json={
            "order_id": order_id,
            "razorpay_order_id": rzp_order_id,
            "razorpay_payment_id": pay_id,
            "razorpay_signature": valid_sig,
        },
    )
    assert dup_verify.status_code == 400

    # Webhook signature verification
    webhook_body = json.dumps(
        {
            "event": "refund.processed",
            "payload": {"payment": {"entity": {"id": pay_id, "order_id": rzp_order_id}}},
        }
    ).encode("utf-8")
    wh_sig = hmac.new(
        app.config["RAZORPAY_WEBHOOK_SECRET"].encode("utf-8"),
        webhook_body,
        hashlib.sha256,
    ).hexdigest()

    wh_res = client.post(
        "/api/payments/webhook",
        data=webhook_body,
        content_type="application/json",
        headers={"X-Razorpay-Signature": wh_sig},
    )
    assert wh_res.status_code == 200
    assert wh_res.get_json()["result"]["status"] == "refunded"


def test_razorpay_test_mode_guard_and_pending_configuration(app, client):
    # With test keys active in fixture -> Test Mode Active
    st = client.get("/api/payments/status")
    assert st.status_code == 200
    assert st.get_json()["razorpay"]["status_label"] == "Test Mode Active"
    assert st.get_json()["razorpay"]["mode"] == "test"

    # Live Mode keys must also be supported cleanly alongside Test Mode
    orig_key = app.config["RAZORPAY_KEY_ID"]
    try:
        app.config["RAZORPAY_KEY_ID"] = "rzp_live_valid_1234567890"
        live_check = client.get("/api/payments/status")
        assert live_check.status_code == 200
        assert live_check.get_json()["razorpay"]["configured"] is True
        assert live_check.get_json()["razorpay"]["mode"] == "live"
        assert live_check.get_json()["razorpay"]["status_label"] == "Live Mode Active"

        # Invalid key prefix must be rejected as Pending Configuration
        app.config["RAZORPAY_KEY_ID"] = "bad_prefix_key"
        bad_check = client.get("/api/payments/status")
        assert bad_check.status_code == 200
        assert bad_check.get_json()["razorpay"]["configured"] is False
        assert bad_check.get_json()["razorpay"]["mode"] == "invalid_key"

        # Unconfigured keys must report Pending Configuration
        app.config["RAZORPAY_KEY_ID"] = ""
        pending_check = client.get("/api/payments/status")
        assert pending_check.status_code == 200
        assert pending_check.get_json()["razorpay"]["configured"] is False
        assert pending_check.get_json()["razorpay"]["status_label"] == "Pending Configuration"
    finally:
        app.config["RAZORPAY_KEY_ID"] = orig_key


def test_razorpay_me_payment_link_and_reference_verification(app, client, admin_client):
    orig_key = app.config.get("RAZORPAY_KEY_ID")
    orig_link = app.config.get("RAZORPAY_PAYMENT_LINK")
    try:
        # Simulate API keys unconfigured while Razorpay.me payment link is active
        app.config["RAZORPAY_KEY_ID"] = ""
        app.config["RAZORPAY_PAYMENT_LINK"] = "https://razorpay.me/@rajyawardhanorevo"

        st = client.get("/api/payments/status")
        assert st.status_code == 200
        rzp = st.get_json()["razorpay"]
        assert rzp["configured"] is False
        assert rzp["status_label"] == "Pending Configuration"
        assert rzp["payment_link_configured"] is True
        assert rzp["payment_link"] == "https://razorpay.me/@rajyawardhanorevo"
        assert rzp["checkout_flow"] == "payment_link"

        with app.app_context():
            product = Product.query.filter_by(sku="ORV-OS-001").first()
            pid = product.id

        # Customer adds item to cart & creates RAZORPAY order
        add_res = client.post("/api/cart/add", json={"product_id": pid, "size": "L", "quantity": 1})
        assert add_res.status_code == 200

        order_res = client.post(
            "/api/orders/create",
            json={
                "full_name": "Rohan Link Buyer",
                "email": "rohan.link@example.com",
                "phone": "+91 9811112222",
                "address": "22 Bandra West",
                "city": "Mumbai",
                "state": "Maharashtra",
                "pin_code": "400050",
                "payment_method": "RAZORPAY",
            },
        )
        assert order_res.status_code == 201
        order = order_res.get_json()["order"]
        assert order["payment_status"] == "pending"

        # Confirmation page renders the Razorpay.me link
        conf = client.get(f"/order-confirmation/{order['order_number']}")
        assert conf.status_code == 200
        assert b"https://razorpay.me/@rajyawardhanorevo" in conf.data

        # Customer submits Razorpay.me / UPI reference -> payment_status must stay 'pending'
        ref_res = client.post(
            "/api/payments/submit-reference",
            json={
                "order_number": order["order_number"],
                "payment_reference": "pay_RZPME_REF_998877",
                "note": "Paid via UPI on razorpay.me",
            },
        )
        assert ref_res.status_code == 200
        ref_data = ref_res.get_json()
        assert ref_data["order"]["payment_status"] == "pending"
        assert ref_data["payment"]["status"] == "pending"
        assert ref_data["payment"]["payment_gateway"] == "Razorpay.me"
        assert ref_data["payment"]["razorpay_payment_id"] == "pay_RZPME_REF_998877"

        # Admin verifies payment and marks order confirmed + paid
        adm_res = admin_client.put(
            f"/api/admin/orders/{order['id']}/status",
            json={"order_status": "confirmed", "payment_status": "paid"},
        )
        assert adm_res.status_code == 200
        adm_order = adm_res.get_json()["order"]
        assert adm_order["order_status"] == "confirmed"
        assert adm_order["payment_status"] == "paid"
        assert adm_order["payments"][-1]["status"] == "paid"
    finally:
        app.config["RAZORPAY_KEY_ID"] = orig_key
        app.config["RAZORPAY_PAYMENT_LINK"] = orig_link
