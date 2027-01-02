import hmac
import hashlib
import re
from app.models import Product, User, Order


def _enable_test_messaging(app):
    app.config.update(
        SMTP_HOST="smtp.orevo-test.local",
        SMTP_PORT=587,
        SMTP_USERNAME="noreply@orevo.in",
        SMTP_PASSWORD="test-password",
        SMTP_USE_TLS=True,
        SMTP_USE_SSL=False,
        MAIL_FROM_NAME="OREVO",
        MAIL_FROM_EMAIL="orders@orevo.in",
        WHATSAPP_ACCESS_TOKEN="wa_test_token",
        WHATSAPP_PHONE_NUMBER_ID="109876543210",
        WHATSAPP_USE_TEMPLATES=False,
    )


def _disable_test_messaging(app):
    app.config.update(
        SMTP_HOST="",
        SMTP_USERNAME="",
        SMTP_PASSWORD="",
        MAIL_FROM_EMAIL="",
        WHATSAPP_ACCESS_TOKEN="",
        WHATSAPP_PHONE_NUMBER_ID="",
    )


def test_full_customer_account_verification_guest_linking_and_tracking(
    app, client, admin_client, monkeypatch
):
    sent_emails = []
    sent_wa = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=15):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def starttls(self):
            pass

        def login(self, user, pwd):
            pass

        def send_message(self, msg):
            text_part = msg.get_body(preferencelist=("plain",))
            sent_emails.append(
                {
                    "to": msg["To"],
                    "subject": msg["Subject"],
                    "text": text_part.get_content() if text_part else "",
                }
            )

    class FakeWAResponse:
        status_code = 200
        content = b'{"messages":[{"id":"wamid.acct.001"}]}'

        def json(self):
            return {"messages": [{"id": f"wamid.acct.{len(sent_wa) + 1}"}]}

    def fake_wa_post(url, json=None, headers=None, timeout=15):
        sent_wa.append({"url": url, "payload": json})
        return FakeWAResponse()

    class FakeRzpOrderApi:
        def create(self, payload):
            return {"id": "order_rzp_acct_555", "amount": payload["amount"], "currency": "INR", "status": "created"}

    class FakeRzpClient:
        order = FakeRzpOrderApi()

    monkeypatch.setattr("smtplib.SMTP", FakeSMTP)
    monkeypatch.setattr("app.services.notification_service.requests.post", fake_wa_post)
    monkeypatch.setattr("app.services.payment_service.get_razorpay_client", lambda: FakeRzpClient())

    _enable_test_messaging(app)
    try:
        # Step A: Pages render cleanly when logged out
        for route in ("/login", "/register", "/verify-email", "/forgot-password", "/reset-password"):
            assert client.get(route).status_code == 200

        # Step B: Place a GUEST order first for riya.guest@example.com
        guest_client = app.test_client()
        with app.app_context():
            prod = Product.query.filter_by(sku="ORV-FD-001").first() or Product.query.first()
            pid = prod.id

        guest_client.post("/api/cart/add", json={"product_id": pid, "size": "M", "quantity": 1})
        g_order_res = guest_client.post(
            "/api/orders/create",
            json={
                "full_name": "Riya Sharma",
                "email": "riya.guest@example.com",
                "phone": "+91 9811223344",
                "address": "12 Vaishali Nagar",
                "city": "Jaipur",
                "state": "Rajasthan",
                "pin_code": "302021",
                "payment_method": "COD",
            },
        )
        assert g_order_res.status_code == 201
        guest_order_num = g_order_res.get_json()["order"]["order_number"]

        # Step C: Riya registers account with confirm_password mismatch rejected first
        bad_reg = client.post(
            "/api/auth/register",
            json={
                "full_name": "Riya Sharma",
                "email": "riya.guest@example.com",
                "phone": "+91 9811223344",
                "password": "Password@123",
                "confirm_password": "Mismatch@123",
            },
        )
        assert bad_reg.status_code == 400

        reg_res = client.post(
            "/api/auth/register",
            json={
                "full_name": "Riya Sharma",
                "email": "riya.guest@example.com",
                "phone": "+91 9811223344",
                "password": "Password@123",
                "confirm_password": "Password@123",
            },
        )
        assert reg_res.status_code == 201
        reg_user = reg_res.get_json()["user"]
        assert reg_user["is_email_verified"] is False

        # BEFORE email verification, guest order MUST NOT be linked or exposed
        pre_orders = client.get("/api/orders").get_json()["orders"]
        assert len(pre_orders) == 0

        # Extract 6-digit OTP from sent verification email & verify
        verify_mail = next(
            m for m in sent_emails
            if m["to"] == "riya.guest@example.com" and "Verification Code (OTP):" in (m.get("text") or "")
        )
        otp_match = re.search(r"Verification Code \(OTP\):\s*(\d{6})", verify_mail["text"])
        assert otp_match is not None
        ver_res = client.post("/api/auth/verify-email", json={"otp": otp_match.group(1)})
        assert ver_res.status_code == 200
        assert ver_res.get_json()["linked_orders"] == 1
        assert ver_res.get_json()["user"]["is_email_verified"] is True

        # AFTER verification, past guest order is linked automatically
        post_orders = client.get("/api/orders").get_json()["orders"]
        assert any(o["order_number"] == guest_order_num for o in post_orders)

        # Verify mobile phone OTP via WhatsApp
        assert client.post("/api/auth/phone/send-otp", json={"phone": "+91 9811223344"}).status_code == 200
        wa_otp_msg = sent_wa[-1]["payload"]["text"]["body"]
        wa_otp = re.search(r"\b(\d{6})\b", wa_otp_msg).group(1)
        assert client.post("/api/auth/phone/verify", json={"otp": wa_otp}).get_json()["user"]["is_phone_verified"] is True

        # Manage multiple saved addresses
        addr1 = client.post(
            "/api/auth/addresses",
            json={
                "full_name": "Riya Sharma",
                "phone": "+91 9811223344",
                "house_flat": "Flat 7B",
                "street_area": "Salt Lake Sector V",
                "city": "Kolkata",
                "state": "West Bengal",
                "pin_code": "700091",
                "is_default": True,
            },
        )
        assert addr1.status_code == 201
        addr2 = client.post(
            "/api/auth/addresses",
            json={
                "full_name": "Riya Studio",
                "phone": "+91 9811223344",
                "house_flat": "19B",
                "street_area": "Hauz Khas Village",
                "city": "New Delhi",
                "state": "Delhi",
                "pin_code": "110016",
                "is_default": False,
            },
        )
        assert addr2.status_code == 201
        addr2_id = addr2.get_json()["address"]["id"]
        assert client.put(f"/api/auth/addresses/{addr2_id}", json={"is_default": True}).status_code == 200
        assert client.delete(f"/api/auth/addresses/{addr2_id}").status_code == 200

        # Step D: Authenticated customer places Razorpay Test Mode order -> verifies -> receives confirmation
        client.post("/api/cart/add", json={"product_id": pid, "size": "L", "color": "Washed Black", "quantity": 1})
        rzp_order_res = client.post(
            "/api/orders/create",
            json={
                "full_name": "Riya Sharma",
                "email": "riya.guest@example.com",
                "phone": "+91 9811223344",
                "whatsapp_consent": True,
                "address": "Flat 7B, Salt Lake",
                "city": "Kolkata",
                "state": "West Bengal",
                "pin_code": "700091",
                "payment_method": "RAZORPAY",
            },
        )
        assert rzp_order_res.status_code == 201
        new_order = rzp_order_res.get_json()["order"]

        init_pay = client.post("/api/payments/create-order", json={"order_id": new_order["id"]})
        rzp_oid = init_pay.get_json()["payment_order"]["razorpay_order_id"]
        rzp_pid = "pay_acct_flow_901"
        sig = hmac.new(
            app.config["RAZORPAY_KEY_SECRET"].encode("utf-8"),
            f"{rzp_oid}|{rzp_pid}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        assert client.post(
            "/api/payments/verify",
            json={
                "order_id": new_order["id"],
                "razorpay_order_id": rzp_oid,
                "razorpay_payment_id": rzp_pid,
                "razorpay_signature": sig,
            },
        ).status_code == 200

        # Admin updates status to 'shipped' & inspects customer profile (no secrets exposed)
        cust_detail = admin_client.get(f"/api/admin/customers/{reg_user['id']}")
        assert cust_detail.status_code == 200
        cust_json = cust_detail.get_json()["customer"]
        assert "password_hash" not in cust_json
        assert cust_json["total_orders"] == 2

        assert admin_client.put(
            f"/api/admin/orders/{new_order['id']}/status",
            json={"order_status": "shipped", "note": "Dispatched via BlueDart"},
        ).status_code == 200

        # Customer sees account dashboard, order timeline & notifications, and marks read
        assert client.get("/account").status_code == 200
        assert client.get("/account/orders").status_code == 200

        notifs_res = client.get("/api/auth/notifications").get_json()
        assert notifs_res["unread_count"] >= 3
        first_nid = notifs_res["notifications"][0]["id"]
        assert client.post(f"/api/auth/notifications/{first_nid}/read", json={}).status_code == 200
        assert client.post("/api/auth/notifications/read-all", json={}).status_code == 200
        assert client.get("/api/auth/notifications").get_json()["unread_count"] == 0

        # Customer isolation: another user must NOT access Riya's order
        other_client = app.test_client()
        other_client.post(
            "/api/auth/register",
            json={"full_name": "Other User", "email": "other.buyer@example.com", "password": "Password@123"},
        )
        assert other_client.get(f"/api/orders/{new_order['id']}").status_code == 403

        # Logout, forgot password, reset password, and sign back in with new password
        assert client.post("/api/auth/logout").status_code == 200
        assert client.get("/api/auth/profile").status_code == 401

        assert client.post("/api/auth/forgot-password", json={"email": "riya.guest@example.com"}).status_code == 200
        reset_mail = next(m for m in reversed(sent_emails) if "Reset Your OREVO" in m["subject"])
        reset_code = re.search(r"Reset Code:\s*(\d{6})", reset_mail["text"]).group(1)

        rst = client.post(
            "/api/auth/reset-password",
            json={
                "email": "riya.guest@example.com",
                "otp": reset_code,
                "new_password": "NewStrong@456",
                "confirm_password": "NewStrong@456",
            },
        )
        assert rst.status_code == 200

        # Old password rejected, new password succeeds and retains full order history
        assert client.post("/api/auth/login", json={"email": "riya.guest@example.com", "password": "Password@123"}).status_code == 401
        relogin = client.post("/api/auth/login", json={"email": "riya.guest@example.com", "password": "NewStrong@456", "remember": True})
        assert relogin.status_code == 200
        assert len(client.get("/api/orders").get_json()["orders"]) == 2
    finally:
        _disable_test_messaging(app)
