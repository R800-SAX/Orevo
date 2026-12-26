import hmac
import hashlib
import json
from app.extensions import db
from app.models import Product, Order, OrderNotification, OrderStatusHistory


def _configure_notification_channels(app):
    app.config.update(
        SMTP_HOST="smtp.orevo-test.local",
        SMTP_PORT=587,
        SMTP_USERNAME="noreply@orevo.in",
        SMTP_PASSWORD="test-smtp-password",
        SMTP_USE_TLS=True,
        SMTP_USE_SSL=False,
        MAIL_FROM_NAME="OREVO",
        MAIL_FROM_EMAIL="orders@orevo.in",
        WHATSAPP_ACCESS_TOKEN="wa_test_bearer_token",
        WHATSAPP_PHONE_NUMBER_ID="109876543210",
        WHATSAPP_API_VERSION="v20.0",
        WHATSAPP_USE_TEMPLATES=False,
        ESTIMATED_DELIVERY_TIMEFRAME="",
    )


def _restore_notification_channels(app):
    app.config.update(
        SMTP_HOST="",
        SMTP_USERNAME="",
        SMTP_PASSWORD="",
        MAIL_FROM_EMAIL="",
        WHATSAPP_ACCESS_TOKEN="",
        WHATSAPP_PHONE_NUMBER_ID="",
        ESTIMATED_DELIVERY_TIMEFRAME="",
    )


def test_complete_razorpay_verification_email_whatsapp_and_status_notifications(
    app, client, admin_client, monkeypatch
):
    sent_emails = []
    sent_whatsapp = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=15):
            self.host = host
            self.port = port

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def starttls(self):
            pass

        def login(self, user, pwd):
            pass

        def send_message(self, msg):
            html_part = msg.get_body(preferencelist=("html",))
            text_part = msg.get_body(preferencelist=("plain",))
            sent_emails.append(
                {
                    "to": msg["To"],
                    "subject": msg["Subject"],
                    "html": html_part.get_content() if html_part else "",
                    "text": text_part.get_content() if text_part else "",
                }
            )

    class FakeWAResponse:
        status_code = 200
        content = b'{"messages":[{"id":"wamid.test.confirmed.001"}]}'

        def json(self):
            return {"messages": [{"id": f"wamid.test.{len(sent_whatsapp) + 1}"}]}

    def fake_requests_post(url, json=None, headers=None, timeout=15):
        sent_whatsapp.append({"url": url, "payload": json})
        return FakeWAResponse()

    class FakeRazorpayOrderApi:
        def create(self, payload):
            return {"id": "order_rzp_notif_001", "amount": payload["amount"], "currency": "INR", "status": "created"}

    class FakeRazorpayClient:
        order = FakeRazorpayOrderApi()

    monkeypatch.setattr("smtplib.SMTP", FakeSMTP)
    monkeypatch.setattr("app.services.notification_service.requests.post", fake_requests_post)
    monkeypatch.setattr("app.services.payment_service.get_razorpay_client", lambda: FakeRazorpayClient())

    _configure_notification_channels(app)
    try:
        # Step 1: Select T-shirt with colour & customization details
        with app.app_context():
            product = Product.query.filter_by(sku="ORV-FD-001").first() or Product.query.first()
            pid = product.id

        add_res = client.post(
            "/api/cart/add",
            json={
                "product_id": pid,
                "size": "L",
                "color": "Washed Black",
                "customization_details": "Back chest print: OREVO STUDIO EDITION",
                "quantity": 1,
            },
        )
        assert add_res.status_code == 200

        # Step 2: Checkout with complete customer info + WhatsApp consent
        order_res = client.post(
            "/api/orders/create",
            json={
                "full_name": "Aarav Malhotra",
                "email": "aarav.malhotra@example.com",
                "phone": "+91 9876543210",
                "whatsapp_consent": True,
                "address": "42 Pali Hill, Bandra West",
                "city": "Mumbai",
                "state": "Maharashtra",
                "pin_code": "400050",
                "payment_method": "RAZORPAY",
            },
        )
        assert order_res.status_code == 201
        order = order_res.get_json()["order"]
        order_number = order["order_number"]
        assert order["whatsapp_consent"] is True
        assert len(sent_emails) == 0  # Not sent before payment verification

        # Step 3: Create Razorpay Test Order + Server-Side HMAC Payment Verification
        pay_init = client.post("/api/payments/create-order", json={"order_id": order["id"]})
        assert pay_init.status_code == 200
        rzp_order_id = pay_init.get_json()["payment_order"]["razorpay_order_id"]
        rzp_pay_id = "pay_test_verified_7788"
        sig = hmac.new(
            app.config["RAZORPAY_KEY_SECRET"].encode("utf-8"),
            f"{rzp_order_id}|{rzp_pay_id}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

        verify_res = client.post(
            "/api/payments/verify",
            json={
                "order_id": order["id"],
                "razorpay_order_id": rzp_order_id,
                "razorpay_payment_id": rzp_pay_id,
                "razorpay_signature": sig,
            },
        )
        assert verify_res.status_code == 200
        verified_order = verify_res.get_json()["order"]
        assert verified_order["payment_status"] == "paid"
        assert verified_order["order_status"] == "confirmed"

        # Step 4 & 5: Verify confirmation Email & WhatsApp sent immediately with full details
        assert len(sent_emails) == 1
        em = sent_emails[0]
        assert em["to"] == "aarav.malhotra@example.com"
        assert em["subject"] == f"Your OREVO Order is Confirmed! | Order #{order_number}"
        assert "Aarav Malhotra" in em["html"]
        assert order_number in em["html"]
        assert "Washed Black" in em["html"]
        assert "OREVO STUDIO EDITION" in em["html"]
        assert rzp_pay_id in em["html"]
        assert "42 Pali Hill, Bandra West" in em["html"]
        assert "+91 9876543210" in em["html"]
        assert "Estimated Delivery" not in em["html"]  # Omitted when not configured

        assert len(sent_whatsapp) == 1
        wa = sent_whatsapp[0]["payload"]
        assert wa["to"] == "919876543210"
        assert order_number in wa["text"]["body"]
        assert "Washed Black" in wa["text"]["body"]
        assert "OREVO STUDIO EDITION" in wa["text"]["body"]
        assert f"/order-confirmation/{order_number}" in wa["text"]["body"]

        # Step 6: Duplicate Razorpay webhook must be idempotent (NO duplicate order, NO duplicate emails/WA)
        webhook_body = json.dumps(
            {
                "event": "payment.captured",
                "payload": {"payment": {"entity": {"id": rzp_pay_id, "order_id": rzp_order_id}}},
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
        assert wh_res.get_json()["result"]["status"] == "already_paid"
        assert len(sent_emails) == 1
        assert len(sent_whatsapp) == 1

        # Step 7: Admin views full order + logs, then updates order statuses triggering updates
        detail_res = admin_client.get(f"/api/admin/orders/{order['id']}")
        assert detail_res.status_code == 200
        detail = detail_res.get_json()["order"]
        assert len(detail["notifications"]) == 2
        assert detail["notification_summary"]["email_status"] == "sent"
        assert detail["notification_summary"]["whatsapp_status"] == "sent"

        for next_status, expected_phrase in [
            ("processing", "processed"),
            ("customization_in_progress", "customized T-shirt is being prepared"),
            ("ready_to_ship", "ready to ship"),
            ("shipped", "shipped"),
            ("delivered", "delivered"),
        ]:
            upd = admin_client.put(
                f"/api/admin/orders/{order['id']}/status",
                json={"order_status": next_status, "note": f"Studio step {next_status}"},
            )
            assert upd.status_code == 200
            assert upd.get_json()["order"]["order_status"] == next_status
            assert expected_phrase in sent_emails[-1]["text"]
            assert expected_phrase in sent_whatsapp[-1]["payload"]["text"]["body"]

        assert len(sent_emails) == 6  # 1 confirmation + 5 status updates
        assert len(sent_whatsapp) == 6

        with app.app_context():
            orders_matching = Order.query.filter_by(order_number=order_number).count()
            assert orders_matching == 1
            hist_count = OrderStatusHistory.query.filter_by(order_id=order["id"]).count()
            assert hist_count >= 7  # placed + verified + 5 admin updates
    finally:
        _restore_notification_channels(app)


def test_webhook_confirmation_dedup_consent_skip_and_failed_retry(
    app, client, admin_client, monkeypatch
):
    sent_emails = []
    should_fail_smtp = {"fail": True}

    class FlakySMTP:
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
            if should_fail_smtp["fail"]:
                raise OSError("Temporary SMTP timeout")
            sent_emails.append(msg["Subject"])

    class FakeRazorpayOrderApi:
        def create(self, payload):
            return {"id": "order_rzp_wh_retry_01", "amount": payload["amount"], "currency": "INR", "status": "created"}

    class FakeRazorpayClient:
        order = FakeRazorpayOrderApi()

    monkeypatch.setattr("smtplib.SMTP", FlakySMTP)
    monkeypatch.setattr("app.services.payment_service.get_razorpay_client", lambda: FakeRazorpayClient())

    _configure_notification_channels(app)
    app.config["ESTIMATED_DELIVERY_TIMEFRAME"] = "4-6 Business Days"
    try:
        with app.app_context():
            product = Product.query.filter_by(sku="ORV-FD-002").first() or Product.query.first()
            pid = product.id

        client.post("/api/cart/add", json={"product_id": pid, "size": "M", "quantity": 1})
        order_res = client.post(
            "/api/orders/create",
            json={
                "full_name": "Meera Nair",
                "email": "meera.nair@example.com",
                "phone": "+91 9820011223",
                "whatsapp_consent": False,  # Explicitly no WhatsApp consent
                "address": "14 Indiranagar",
                "city": "Bengaluru",
                "state": "Karnataka",
                "pin_code": "560038",
                "payment_method": "RAZORPAY",
            },
        )
        assert order_res.status_code == 201
        order = order_res.get_json()["order"]
        assert order["estimated_delivery"] == "4-6 Business Days"

        pay_init = client.post("/api/payments/create-order", json={"order_id": order["id"]})
        assert pay_init.status_code == 200
        rzp_order_id = pay_init.get_json()["payment_order"]["razorpay_order_id"]

        # Confirm via Razorpay webhook twice; SMTP fails on first attempt
        wh_body = json.dumps(
            {
                "event": "order.paid",
                "payload": {"payment": {"entity": {"id": "pay_wh_retry_900", "order_id": rzp_order_id}}},
            }
        ).encode("utf-8")
        wh_sig = hmac.new(
            app.config["RAZORPAY_WEBHOOK_SECRET"].encode("utf-8"),
            wh_body,
            hashlib.sha256,
        ).hexdigest()

        r1 = client.post("/api/payments/webhook", data=wh_body, content_type="application/json", headers={"X-Razorpay-Signature": wh_sig})
        assert r1.status_code == 200
        assert r1.get_json()["result"]["status"] == "paid"

        r2 = client.post("/api/payments/webhook", data=wh_body, content_type="application/json", headers={"X-Razorpay-Signature": wh_sig})
        assert r2.status_code == 200
        assert r2.get_json()["result"]["status"] == "already_paid"

        with app.app_context():
            email_notif = OrderNotification.query.filter_by(order_id=order["id"], channel="email").first()
            wa_notif = OrderNotification.query.filter_by(order_id=order["id"], channel="whatsapp").first()
            assert email_notif.status == "failed"
            assert email_notif.attempt_count == 1
            assert wa_notif.status == "skipped"  # Consent not granted

        # Recover SMTP & trigger admin retry -> sends without creating duplicate order
        should_fail_smtp["fail"] = False
        retry_res = admin_client.post(f"/api/admin/orders/{order['id']}/notifications/retry", json={})
        assert retry_res.status_code == 200
        retry_data = retry_res.get_json()
        assert retry_data["retried_count"] == 1
        assert len(sent_emails) == 1
        assert f"Order #{order['order_number']}" in sent_emails[0]
        assert retry_data["order"]["notification_summary"]["email_status"] == "sent"
        assert retry_data["order"]["notification_summary"]["whatsapp_status"] == "skipped"
    finally:
        _restore_notification_channels(app)
