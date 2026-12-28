from app.extensions import db
from app.models import Order, Product, ProductVariant


def test_payment_verify_idor_and_malformed_id_blocked(app):
    """Ensure /api/payments/verify blocks IDOR tampering and rejects malformed order_id cleanly."""
    owner = app.test_client()
    attacker = app.test_client()

    # Register & login Customer A
    reg_a = owner.post(
        "/api/auth/register",
        json={
            "full_name": "Customer Alpha",
            "email": "alpha.sec@example.com",
            "phone": "9810011223",
            "password": "Password@123",
            "confirm_password": "Password@123",
        },
    )
    assert reg_a.status_code == 201

    with app.app_context():
        prod = Product.query.filter_by(status="active").first()
        pid = prod.id

    assert owner.post("/api/cart/add", json={"product_id": pid, "size": "M", "quantity": 1}).status_code == 200
    ord_res = owner.post(
        "/api/orders/create",
        json={
            "full_name": "Customer Alpha",
            "email": "alpha.sec@example.com",
            "phone": "9810011223",
            "address": "10 Street Block A",
            "city": "Delhi",
            "state": "Delhi",
            "pin_code": "110001",
            "payment_method": "RAZORPAY",
        },
    )
    assert ord_res.status_code == 201
    order_id = ord_res.get_json()["order"]["id"]

    # Unauthenticated caller tries to verify / fail Customer A's order -> 403, payment_status stays pending
    unauth_verify = attacker.post(
        "/api/payments/verify",
        json={
            "order_id": order_id,
            "razorpay_order_id": "order_fake",
            "razorpay_payment_id": "pay_fake",
            "razorpay_signature": "bad_sig",
        },
    )
    assert unauth_verify.status_code == 403

    # Register & login Customer B and attempt to verify Customer A's order -> 403
    reg_b = attacker.post(
        "/api/auth/register",
        json={
            "full_name": "Customer Beta",
            "email": "beta.sec@example.com",
            "phone": "9810044556",
            "password": "Password@123",
            "confirm_password": "Password@123",
        },
    )
    assert reg_b.status_code == 201

    b_verify = attacker.post(
        "/api/payments/verify",
        json={
            "order_id": order_id,
            "razorpay_order_id": "order_fake",
            "razorpay_payment_id": "pay_fake",
            "razorpay_signature": "bad_sig",
        },
    )
    assert b_verify.status_code == 403

    with app.app_context():
        ord_obj = db.session.get(Order, order_id)
        assert ord_obj.payment_status == "pending"

    # Malformed order_id returns 400 (never 500)
    bad_id = owner.post(
        "/api/payments/verify",
        json={
            "order_id": "not-an-integer",
            "razorpay_order_id": "order_x",
            "razorpay_payment_id": "pay_x",
            "razorpay_signature": "sig_x",
        },
    )
    assert bad_id.status_code == 400
    assert owner.post("/api/payments/create-order", json={"order_id": "bad"}).status_code == 400


def test_cart_wishlist_and_custom_bulk_malformed_inputs_return_400(app, client):
    with app.app_context():
        prod = Product.query.filter_by(status="active").first()
        pid = prod.id
        var = ProductVariant.query.filter_by(product_id=pid, size="M").first()
        vid = var.id

    # Cart malformed numeric fields -> 400 instead of 500
    assert client.post("/api/cart/add", json={"product_id": "abc", "size": "M", "quantity": 1}).status_code == 400
    assert client.post("/api/cart/add", json={"variant_id": "xyz", "quantity": 1}).status_code == 400
    assert client.post("/api/cart/add", json={"product_id": pid, "size": "M", "quantity": "two"}).status_code == 400
    assert client.post("/api/cart/add", json={"product_id": pid, "size": "M", "quantity": 1, "custom_order_id": "bad"}).status_code == 400

    # Valid add then malformed update
    add_res = client.post("/api/cart/add", json={"variant_id": vid, "quantity": 1})
    assert add_res.status_code == 200
    item_id = add_res.get_json()["cart"]["items"][0]["id"]
    assert client.put(f"/api/cart/update/{item_id}", json={"quantity": "invalid"}).status_code == 400

    # Bulk orders malformed date or size quantities -> 400 instead of 500
    bulk_bad_date = client.post(
        "/api/bulk-orders",
        json={
            "contact_name": "Rohan Das",
            "organization_name": "Design Club",
            "email": "rohan.sec@example.com",
            "phone": "9820011223",
            "tshirt_type": "Oversized",
            "total_quantity": 25,
            "tshirt_colors": "Black",
            "printing_requirements": "Screen Print",
            "delivery_location": "Mumbai",
            "expected_delivery_date": "31-12-2026",
        },
    )
    assert bulk_bad_date.status_code == 400

    bulk_bad_sizes = client.post(
        "/api/bulk-orders",
        json={
            "contact_name": "Rohan Das",
            "organization_name": "Design Club",
            "email": "rohan.sec@example.com",
            "phone": "9820011223",
            "tshirt_type": "Oversized",
            "total_quantity": 25,
            "tshirt_colors": "Black",
            "printing_requirements": "Screen Print",
            "delivery_location": "Mumbai",
            "size_breakdown": {"S": "not-a-number"},
        },
    )
    assert bulk_bad_sizes.status_code == 400

    # Login user and verify wishlist bad product_id -> 400
    user_client = app.test_client()
    assert (
        user_client.post(
            "/api/auth/register",
            json={
                "full_name": "Wish Tester",
                "email": "wish.sec@example.com",
                "phone": "9830011223",
                "password": "Password@123",
                "confirm_password": "Password@123",
            },
        ).status_code
        == 201
    )
    assert user_client.post("/api/wishlist/add", json={"product_id": "bad"}).status_code == 400


def test_admin_api_invalid_numbers_dates_and_fk_return_400(app, admin_client):
    with app.app_context():
        var = ProductVariant.query.first()
        vid = var.id

    assert admin_client.get("/api/admin/analytics?start_date=bad-date").status_code == 400
    assert (
        admin_client.post(
            "/api/admin/products",
            json={"name": "Bad Price Tee", "sku": "BAD-001", "category_id": 1, "selling_price": "abc"},
        ).status_code
        == 400
    )
    assert (
        admin_client.post(
            "/api/admin/products",
            json={"name": "Missing Cat Tee", "sku": "BAD-002", "category_id": 999999, "selling_price": "999"},
        ).status_code
        == 400
    )
    assert admin_client.post("/api/admin/categories", json={"name": "Bad Order Cat", "display_order": "NaN"}).status_code == 400
    assert admin_client.post("/api/admin/inventory/adjust", json={"variant_id": vid, "quantity_change": "ten"}).status_code == 400
    assert (
        admin_client.post(
            "/api/admin/coupons",
            json={"code": "BADCOUP", "discount_type": "percent", "discount_value": "bad"},
        ).status_code
        == 400
    )
    assert admin_client.get("/api/admin/expenses?start_date=2026-99-99").status_code == 400
    assert (
        admin_client.post(
            "/api/admin/expenses",
            json={"category": "Printing", "description": "Screen Ink", "amount": "bad-num"},
        ).status_code
        == 400
    )


def test_xss_escaping_present_in_templates_and_orevo_js(client):
    js_res = client.get("/static/js/orevo.js")
    assert js_res.status_code == 200
    js_text = js_res.get_data(as_text=True)
    assert "function esc(" in js_text

    prod_page = client.get("/product/after-dark-washed-black-oversized-graphic-tee")
    assert prod_page.status_code == 200
    html = prod_page.get_data(as_text=True)
    assert "OREVO.esc(r.comment)" in html
    assert "OREVO.esc(r.reviewer_name)" in html

    track_page = client.get("/track-order")
    assert track_page.status_code == 200
    assert "OREVO.esc(" in track_page.get_data(as_text=True)


def test_cod_only_allowed_for_jaipur(app, client):
    checkout_html = client.get("/checkout").get_data(as_text=True)
    assert "Only for Jaipur" in checkout_html

    with app.app_context():
        prod = Product.query.filter_by(status="active").first()
        pid = prod.id

    assert client.post("/api/cart/add", json={"product_id": pid, "size": "M", "quantity": 1}).status_code == 200

    non_jaipur = client.post(
        "/api/orders/create",
        json={
            "full_name": "Delhi Buyer",
            "email": "delhi@example.com",
            "phone": "9810099887",
            "address": "22 Connaught Place",
            "city": "New Delhi",
            "state": "Delhi",
            "pin_code": "110001",
            "payment_method": "COD",
        },
    )
    assert non_jaipur.status_code == 400
    assert "Jaipur" in non_jaipur.get_json()["error"]

    jaipur_ok = client.post(
        "/api/orders/create",
        json={
            "full_name": "Jaipur Buyer",
            "email": "jaipur@example.com",
            "phone": "9829011223",
            "address": "45 C-Scheme",
            "city": "Jaipur",
            "state": "Rajasthan",
            "pin_code": "302001",
            "payment_method": "COD",
        },
    )
    assert jaipur_ok.status_code == 201
    assert jaipur_ok.get_json()["order"]["shipping_charges"] == 0.0


def test_otp_services_status_and_multi_provider_dispatch(app, admin_client, monkeypatch):
    # Pending Configuration when no SMS/WhatsApp credentials are configured
    st_res = admin_client.get("/api/auth/otp/status")
    assert st_res.status_code == 200
    st = st_res.get_json()["otp_services"]
    assert st["mobile_configured"] is False
    assert "Pending" in st["status_label"]

    integ = admin_client.get("/api/admin/integrations/status").get_json()["integrations"]
    assert "otp_services" in integ

    c = app.test_client()
    reg = c.post(
        "/api/auth/register",
        json={
            "full_name": "OTP Tester",
            "email": "otp.tester@example.com",
            "phone": "9829012345",
            "password": "Password@123",
            "confirm_password": "Password@123",
        },
    )
    assert reg.status_code == 201

    # Mock Fast2SMS delivery
    posted = []

    class FakeResp:
        def __init__(self, payload, status_code=200):
            self._payload = payload
            self.status_code = status_code
            self.content = b"ok"
            self.text = "ok"

        def json(self):
            return self._payload

    def fake_post(url, **kwargs):
        posted.append((url, kwargs))
        if "fast2sms.com" in url:
            return FakeResp({"return": True, "request_id": "req_fast2sms_123"})
        if "api.twilio.com" in url:
            return FakeResp({"sid": "SM_twilio_123"})
        if "verify.twilio.com" in url:
            if url.endswith("/Verifications"):
                return FakeResp({"sid": "VE_123", "status": "pending"})
            return FakeResp({"sid": "VE_123", "status": "approved"})
        if "msg91.com" in url:
            return FakeResp({"type": "success", "request_id": "req_msg91_123"})
        return FakeResp({"messages": [{"id": "wa_123"}]})

    monkeypatch.setattr("app.services.otp_service.requests.post", fake_post)

    # 1. Fast2SMS active
    app.config["OTP_SMS_PROVIDER"] = "fast2sms"
    app.config["FAST2SMS_API_KEY"] = "test_fast2sms_key_123456"
    r_f2s = c.post("/api/auth/phone/send-otp", json={"phone": "9829012345"})
    assert r_f2s.status_code == 200
    assert r_f2s.get_json()["sent"] is True
    assert r_f2s.get_json()["provider"] == "fast2sms"
    assert posted[-1][0] == "https://www.fast2sms.com/dev/bulkV2"

    # 2. MSG91 active
    app.config["OTP_SMS_PROVIDER"] = "msg91"
    app.config["MSG91_AUTH_KEY"] = "test_msg91_key_123456"
    app.config["MSG91_TEMPLATE_ID"] = "tpl_orevo_otp"
    r_msg91 = c.post("/api/auth/phone/send-otp", json={"phone": "9829012345"})
    assert r_msg91.status_code == 200
    assert r_msg91.get_json()["sent"] is True
    assert r_msg91.get_json()["provider"] == "msg91"

    # 3. Twilio Verify end-to-end send + verify
    app.config["OTP_SMS_PROVIDER"] = "twilio"
    app.config["TWILIO_ACCOUNT_SID"] = "AC_test_twilio_sid_123456"
    app.config["TWILIO_AUTH_TOKEN"] = "twilio_token_123456"
    app.config["TWILIO_FROM_NUMBER"] = ""
    app.config["TWILIO_VERIFY_SERVICE_SID"] = "VA_test_verify_sid"
    r_tw = c.post("/api/auth/phone/send-otp", json={"phone": "9829012345"})
    assert r_tw.status_code == 200
    assert r_tw.get_json()["sent"] is True
    assert r_tw.get_json()["provider"] == "twilio_verify"

    v_tw = c.post("/api/auth/phone/verify", json={"otp": "654321"})
    assert v_tw.status_code == 200
    assert v_tw.get_json()["user"]["is_phone_verified"] is True

    # Reset test config keys cleanly
    for k in (
        "OTP_SMS_PROVIDER",
        "FAST2SMS_API_KEY",
        "MSG91_AUTH_KEY",
        "MSG91_TEMPLATE_ID",
        "TWILIO_ACCOUNT_SID",
        "TWILIO_AUTH_TOKEN",
        "TWILIO_VERIFY_SERVICE_SID",
    ):
        app.config[k] = ""
    app.config["OTP_SMS_PROVIDER"] = "auto"


def test_product_check_delivery_validation_shiprocket_and_unavailable_fallback(app, client, admin_client, monkeypatch):
    with app.app_context():
        prod = Product.query.filter_by(status="active").first()
        pid = prod.id
        slug = prod.slug

    # Verify UI elements positioned below price and above Add to Bag button
    detail_html = client.get(f"/product/{slug}").get_data(as_text=True)
    assert "Check Delivery Availability" in detail_html
    assert "deliveryPinInput" in detail_html
    assert "checkDeliveryBtn" in detail_html
    price_pos = detail_html.index("(Incl. of all taxes)")
    delivery_pos = detail_html.index('id="deliveryCheckBox"')
    bag_pos = detail_html.index('id="addToBagBtn"')
    assert price_pos < delivery_pos < bag_pos

    # Invalid PIN validation -> 400
    for bad_pin in ("12345", "abcdef", "012345", ""):
        res = client.get(f"/api/products/{pid}/check-delivery?pin_code={bad_pin}")
        assert res.status_code == 400

    # Unconfigured Shiprocket -> 503 with exact fallback message (no hardcoded/random dates)
    app.config["SHIPROCKET_API_TOKEN"] = ""
    app.config["SHIPROCKET_EMAIL"] = ""
    app.config["SHIPROCKET_PASSWORD"] = ""
    unconf = client.get(f"/api/products/{pid}/check-delivery?pin_code=302001")
    assert unconf.status_code == 503
    assert unconf.get_json()["error"] == "Delivery estimate temporarily unavailable. Please try again later."

    # Admin integrations exposes shipping check status safely
    integ = admin_client.get("/api/admin/integrations/status").get_json()["integrations"]
    assert integ["shipping"]["provider"] == "Shiprocket"
    assert integ["shipping"]["configured"] is False

    # Mocked Shiprocket API: serviceable & unserviceable PINs
    class FakeSrResp:
        def __init__(self, payload, status_code=200):
            self._payload = payload
            self.status_code = status_code
            self.content = b"ok"

        def json(self):
            return self._payload

    def fake_sr_post(url, **kwargs):
        return FakeSrResp({"token": "sr_test_jwt_token"})

    def fake_sr_get(url, **kwargs):
        params = kwargs.get("params") or {}
        if params.get("delivery_postcode") == "302001":
            return FakeSrResp(
                {
                    "status": 200,
                    "data": {
                        "recommended_courier_company_id": 10,
                        "available_courier_companies": [
                            {
                                "courier_company_id": 10,
                                "courier_name": "Delhivery Air",
                                "etd": "Jan 03, 2027",
                                "estimated_delivery_days": "4",
                                "city": "Jaipur",
                                "state": "Rajasthan",
                                "cod": 1,
                            }
                        ],
                    },
                }
            )
        return FakeSrResp({"status": 200, "data": {"available_courier_companies": []}})

    monkeypatch.setattr("app.services.shipping_service.requests.post", fake_sr_post)
    monkeypatch.setattr("app.services.shipping_service.requests.get", fake_sr_get)
    app.config["SHIPROCKET_EMAIL"] = "logistics@orevo.in"
    app.config["SHIPROCKET_PASSWORD"] = "secret_demo"

    ok_res = client.get(f"/api/products/{pid}/check-delivery?pin_code=302001")
    assert ok_res.status_code == 200
    ok_data = ok_res.get_json()
    assert ok_data["available"] is True
    assert ok_data["expected_delivery_text"] == "Expected delivery by 3 January"
    assert ok_data["courier_name"] == "Delhivery Air"

    unserv_res = client.get(f"/api/products/{pid}/check-delivery?pin_code=799999")
    assert unserv_res.status_code == 200
    unserv_data = unserv_res.get_json()
    assert unserv_data["available"] is False
    assert unserv_data["message"] == "Sorry, delivery is currently unavailable at this PIN code."

    # Clean up config
    app.config["SHIPROCKET_EMAIL"] = ""
    app.config["SHIPROCKET_PASSWORD"] = ""


def test_wsgi_app_attribute_for_gunicorn():
    import app as orevo_pkg
    from flask import Flask
    assert isinstance(orevo_pkg.app, Flask)


def test_healthz_reports_database_state(client):
    hz = client.get("/healthz")
    assert hz.status_code == 200
    data = hz.get_json()
    assert data["status"] == "ok"
    assert data["database"] == "connected"
