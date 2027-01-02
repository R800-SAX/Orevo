import hashlib
import hmac
import json
from io import BytesIO
from PIL import Image
from app.extensions import db
from app.models import (
    Product,
    ProductImage,
    Order,
    Payment,
    Shipment,
    OrderNotification,
    SyncQueue,
)


def test_complete_end_to_end_journey_with_shiprocket_notifications_and_sheets(app, admin_client, monkeypatch):
    """
    Covers all 12 E2E steps:
    Register -> Login -> Browse -> Cart -> Check Delivery -> Checkout -> Razorpay Verify ->
    Order & Payment Updated -> Email & WhatsApp Confirmation -> Google Sheets Sync ->
    Admin Order/Payment/Shipping -> Shiprocket Shipment, AWB, Label, Tracking, Return & Cancel.
    """
    cust = app.test_client()

    # 1 & 2. Register and Login
    reg = cust.post(
        "/api/auth/register",
        json={
            "full_name": "Arjun Malhotra",
            "email": "arjun.e2e.full@example.com",
            "phone": "9829055667",
            "password": "Password@123",
            "confirm_password": "Password@123",
        },
    )
    assert reg.status_code == 201
    cust.post("/api/auth/logout")
    login = cust.post("/api/auth/login", json={"email": "arjun.e2e.full@example.com", "password": "Password@123"})
    assert login.status_code == 200

    # 3. Browse products
    prods = cust.get("/api/products").get_json()["products"]
    assert len(prods) >= 1
    prod_id = prods[0]["id"]
    prod_slug = prods[0]["slug"]

    # Configure mocked Shiprocket + Razorpay + Email/WhatsApp
    orig_rzp_id = app.config["RAZORPAY_KEY_ID"]
    orig_sr_email = app.config.get("SHIPROCKET_EMAIL", "")
    orig_sr_pwd = app.config.get("SHIPROCKET_PASSWORD", "")

    class FakeHttpResp:
        def __init__(self, payload, status_code=200):
            self._payload = payload
            self.status_code = status_code
            self.content = json.dumps(payload).encode("utf-8")
            self.text = json.dumps(payload)

        def json(self):
            return self._payload

    sr_calls = []

    def fake_sr_post(url, **kwargs):
        sr_calls.append(("POST", url, kwargs))
        if "auth/login" in url:
            return FakeHttpResp({"token": "sr_jwt_e2e"})
        return FakeHttpResp({})

    def fake_sr_get(url, **kwargs):
        sr_calls.append(("GET", url, kwargs))
        if "serviceability" in url:
            return FakeHttpResp(
                {
                    "status": 200,
                    "data": {
                        "recommended_courier_company_id": 77,
                        "available_courier_companies": [
                            {
                                "courier_company_id": 77,
                                "courier_name": "BlueDart Surface",
                                "etd": "Jan 06, 2027",
                                "estimated_delivery_days": "4",
                                "city": "Jaipur",
                                "state": "Rajasthan",
                                "cod": 1,
                            }
                        ],
                    },
                }
            )
        return FakeHttpResp({})

    def fake_sr_request(method, url, **kwargs):
        sr_calls.append((method.upper(), url, kwargs))
        if url.endswith("/orders/create/adhoc"):
            return FakeHttpResp({"order_id": 880011, "shipment_id": 990022})
        if url.endswith("/courier/assign/awb"):
            return FakeHttpResp(
                {
                    "response": {
                        "data": {
                            "awb_code": "AWB99887766",
                            "courier_company_id": 77,
                            "courier_name": "BlueDart Surface",
                            "pickup_scheduled_date": "2027-01-03 10:00:00",
                        }
                    }
                }
            )
        if url.endswith("/courier/generate/label"):
            return FakeHttpResp({"label_url": "https://shiprocket.co/labels/AWB99887766.pdf"})
        if "/courier/track/awb/" in url:
            return FakeHttpResp(
                {
                    "tracking_data": {
                        "track_url": "https://shiprocket.co/tracking/AWB99887766",
                        "shipment_track": [{"current_status": "Shipped"}],
                        "shipment_track_activities": [{"activity": "Picked up from Jaipur Hub", "location": "Jaipur", "date": "2027-01-03 14:00"}],
                    }
                }
            )
        if url.endswith("/orders/cancel"):
            return FakeHttpResp({"message": "Order cancelled successfully"})
        if url.endswith("/orders/create/return"):
            return FakeHttpResp({"order_id": 880099, "shipment_id": 990099})
        return FakeHttpResp({})

    class FakeRzpOrderApi:
        def create(self, payload):
            return {"id": "order_rzp_full_e2e", "amount": payload["amount"], "currency": "INR", "status": "created"}

    class FakeRzpClient:
        order = FakeRzpOrderApi()

    emails_sent = []
    wa_sent = []

    def fake_send_smtp(**kwargs):
        emails_sent.append(kwargs)
        return f"msg_{len(emails_sent)}"

    def fake_send_wa(**kwargs):
        wa_sent.append(kwargs)
        return f"wamid_{len(wa_sent)}"

    monkeypatch.setattr("app.services.shipping_service.requests.post", fake_sr_post)
    monkeypatch.setattr("app.services.shipping_service.requests.get", fake_sr_get)
    monkeypatch.setattr("app.services.shipping_service.requests.request", fake_sr_request)
    monkeypatch.setattr("app.services.payment_service.get_razorpay_client", lambda: FakeRzpClient())
    monkeypatch.setattr("app.services.notification_service.send_smtp_email", lambda recipient, subject, html_body, text_body, **kw: fake_send_smtp(to=recipient, subject=subject))
    monkeypatch.setattr("app.services.notification_service.send_whatsapp_cloud_message", lambda recipient_phone, text_body, **kw: fake_send_wa(to=recipient_phone, body=text_body))

    try:
        app.config["SHIPROCKET_EMAIL"] = "logistics@orevo.in"
        app.config["SHIPROCKET_PASSWORD"] = "sr_secret"
        app.config["RAZORPAY_KEY_ID"] = "rzp_live_e2e_1234567890"  # Verify Live Mode also works!
        app.config["GOOGLE_SYNC_ENABLED"] = True

        # 4 & 5. Check delivery availability + add to cart
        deliv = cust.get(f"/api/products/{prod_id}/check-delivery?pin_code=302001")
        assert deliv.status_code == 200
        assert deliv.get_json()["available"] is True
        assert deliv.get_json()["expected_delivery_text"] == "Expected delivery by 6 January"

        assert cust.post("/api/cart/add", json={"product_id": prod_id, "size": "M", "quantity": 1}).status_code == 200

        # 6. Checkout & create order
        ord_res = cust.post(
            "/api/orders/create",
            json={
                "full_name": "Arjun Malhotra",
                "email": "arjun.e2e.full@example.com",
                "phone": "9829055667",
                "whatsapp_consent": True,
                "address": "42 MI Road",
                "city": "Jaipur",
                "state": "Rajasthan",
                "pin_code": "302001",
                "payment_method": "RAZORPAY",
            },
        )
        assert ord_res.status_code == 201
        order = ord_res.get_json()["order"]
        oid = order["id"]
        order_num = order["order_number"]

        # 7 & 8 & 9. Create Razorpay order + verify payment -> triggers notifications, sheets sync, and Shiprocket auto-shipment
        rzp_init = cust.post("/api/payments/create-order", json={"order_id": oid})
        assert rzp_init.status_code == 200
        rzp_oid = rzp_init.get_json()["payment_order"]["razorpay_order_id"]
        assert rzp_init.get_json()["payment_order"]["mode"] == "live"

        rzp_pid = "pay_live_e2e_001"
        sig = hmac.new(
            app.config["RAZORPAY_KEY_SECRET"].encode("utf-8"),
            f"{rzp_oid}|{rzp_pid}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

        verify = cust.post(
            "/api/payments/verify",
            json={"order_id": oid, "razorpay_order_id": rzp_oid, "razorpay_payment_id": rzp_pid, "razorpay_signature": sig},
        )
        assert verify.status_code == 200
        v_order = verify.get_json()["order"]
        assert v_order["payment_status"] == "paid"
        assert v_order["order_status"] == "confirmed"
        assert len(emails_sent) == 1
        assert len(wa_sent) == 1

        # Verify Shiprocket auto-created forward shipment in DB
        with app.app_context():
            ship = Shipment.query.filter_by(order_id=oid, is_return=False).first()
            assert ship is not None
            assert ship.shiprocket_shipment_id == "990022"
            sid = ship.id

        # 10. Google Sheets queue has pending/sync records queued safely
        with app.app_context():
            assert SyncQueue.query.filter_by(entity_type="order", entity_id=str(oid)).first() is not None

        # 11 & 12. Admin renders Payments + Shipping consoles, assigns AWB, generates Label, syncs Tracking -> triggers Shipping update notification!
        assert admin_client.get("/admin/payments").status_code == 200
        assert admin_client.get("/admin/shipping").status_code == 200
        assert admin_client.get("/api/admin/payments?method=RAZORPAY").status_code == 200
        assert admin_client.get("/api/admin/shipments").status_code == 200

        awb_res = admin_client.post(f"/api/admin/shipments/{sid}/awb", json={})
        assert awb_res.status_code == 200
        assert awb_res.get_json()["shipment"]["awb_code"] == "AWB99887766"

        lbl_res = admin_client.post(f"/api/admin/shipments/{sid}/label")
        assert lbl_res.status_code == 200
        assert lbl_res.get_json()["shipment"]["label_url"] == "https://shiprocket.co/labels/AWB99887766.pdf"

        trk_res = admin_client.post(f"/api/admin/shipments/{sid}/track")
        assert trk_res.status_code == 200
        assert len(emails_sent) == 2  # Order shipped email sent!
        assert len(wa_sent) == 2      # Order shipped WhatsApp sent!

        # Webhook Delivered update + Track Order page shows AWB & checkpoint
        wh_track = cust.post(
            "/api/shipping/webhook",
            json={"awb": "AWB99887766", "current_status": "Delivered", "scans": [{"activity": "Delivered to customer", "location": "Jaipur"}]},
        )
        assert wh_track.status_code == 200
        assert len(emails_sent) == 3

        cust_track = cust.post("/api/orders/track", json={"order_number": order_num, "email": "arjun.e2e.full@example.com"})
        assert cust_track.status_code == 200
        assert cust_track.get_json()["order"]["order_status"] == "delivered"
        assert cust_track.get_json()["order"]["latest_shipment"]["awb_code"] == "AWB99887766"

        # Return & Cancel flow via Admin
        ret_res = admin_client.post(f"/api/admin/orders/{oid}/return", json={"reason": "Size exchange"})
        assert ret_res.status_code == 201
        ret_id = ret_res.get_json()["shipment"]["id"]
        cancel_res = admin_client.post(f"/api/admin/shipments/{ret_id}/cancel")
        assert cancel_res.status_code == 200
        assert cancel_res.get_json()["shipment"]["shipment_status"] == "cancelled"
    finally:
        app.config["RAZORPAY_KEY_ID"] = orig_rzp_id
        app.config["SHIPROCKET_EMAIL"] = orig_sr_email
        app.config["SHIPROCKET_PASSWORD"] = orig_sr_pwd
        app.config["GOOGLE_SYNC_ENABLED"] = False


def test_admin_primary_image_persistent_uploads_and_sheets_recover(app, admin_client, client, monkeypatch):
    # Create product with 2 uploaded images (served via /media/uploads/...)
    img1_io = BytesIO()
    Image.new("RGB", (40, 40), (20, 20, 20)).save(img1_io, format="PNG")
    img1_io.seek(0)
    img2_io = BytesIO()
    Image.new("RGB", (40, 40), (220, 220, 210)).save(img2_io, format="PNG")
    img2_io.seek(0)

    create_res = admin_client.post(
        "/api/admin/products",
        data={
            "name": "PERSISTENT IMAGE TEST TEE",
            "sku": "ORV-TST-IMG1",
            "category_id": 1,
            "cost_price": "300",
            "selling_price": "999",
            "images": [(img1_io, "front.png"), (img2_io, "back.png")],
        },
        content_type="multipart/form-data",
    )
    assert create_res.status_code == 201
    prod = create_res.get_json()["product"]
    imgs = prod["images"]
    assert len(imgs) == 2
    assert imgs[0]["image_url"].startswith("/media/uploads/products/")
    assert client.get(imgs[0]["image_url"]).status_code == 200

    # Set second image as primary
    set_prim = admin_client.put(f"/api/admin/products/{prod['id']}/images/{imgs[1]['id']}/primary")
    assert set_prim.status_code == 200

    with app.app_context():
        p_ref = db.session.get(Product, prod["id"])
        assert p_ref.primary_image_url == imgs[1]["image_url"]

    # Recover pending sync queue items cleanly via mocked Sheets API
    monkeypatch.setattr("app.services.google_sheets_service.get_sheets_config", lambda: {"configured": True, "enabled": True, "credentials_exists": True, "spreadsheet_id": "sheet_rec", "service_account_file": "", "service_account_json": "{}"})
    monkeypatch.setattr("app.services.google_sheets_service._build_services", lambda cfg: (object(), object(), "sheet_rec"))
    monkeypatch.setattr("app.services.google_sheets_service._execute_task", lambda svc, sid, task, sync_type="auto": (1, "PRODUCTS AND INVENTORY"))

    rec_res = admin_client.post("/api/admin/sheets/recover")
    assert rec_res.status_code == 200
    assert rec_res.get_json()["sheets"]["pending_count"] == 0

    # Clean up test product
    assert admin_client.delete(f"/api/admin/products/{prod['id']}").status_code == 200


def test_failed_payment_unavailable_product_and_admin_payment_update(app, admin_client, client, monkeypatch):
    # Unavailable/draft product cannot be added to bag
    draft_res = admin_client.post(
        "/api/admin/products",
        json={"name": "UNAVAILABLE DRAFT TEE", "sku": "ORV-DRF-999", "category_id": 1, "selling_price": 999, "status": "draft"},
    )
    assert draft_res.status_code == 201
    draft_id = draft_res.get_json()["product"]["id"]
    assert client.post("/api/cart/add", json={"product_id": draft_id, "size": "M", "quantity": 1}).status_code in (400, 404)
    assert admin_client.delete(f"/api/admin/products/{draft_id}").status_code == 200

    # Place Razorpay order with active product
    with app.app_context():
        p = Product.query.filter_by(status="active").first()
        pid = p.id

    assert client.post("/api/cart/add", json={"product_id": pid, "size": "M", "quantity": 1}).status_code == 200
    ord_res = client.post(
        "/api/orders/create",
        json={
            "full_name": "Fail Pay User",
            "email": "failpay@example.com",
            "phone": "9810011998",
            "address": "11 Park Ave",
            "city": "Jaipur",
            "state": "Rajasthan",
            "pin_code": "302001",
            "payment_method": "RAZORPAY",
        },
    )
    assert ord_res.status_code == 201
    oid = ord_res.get_json()["order"]["id"]

    class FakeRzpOrd:
        def create(self, p):
            return {"id": "order_rzp_fail_case", "amount": p["amount"], "currency": "INR"}

    class FakeRzpCli:
        order = FakeRzpOrd()

    monkeypatch.setattr("app.services.payment_service.get_razorpay_client", lambda: FakeRzpCli())
    assert client.post("/api/payments/create-order", json={"order_id": oid}).status_code == 200

    # Failed signature -> 400 & payment_status='failed'
    bad_ver = client.post(
        "/api/payments/verify",
        json={"order_id": oid, "razorpay_order_id": "order_rzp_fail_case", "razorpay_payment_id": "pay_bad_01", "razorpay_signature": "bad"},
    )
    assert bad_ver.status_code == 400

    # Admin verifies/updates payment record manually via /api/admin/payments/<id>
    with app.app_context():
        pay = Payment.query.filter_by(order_id=oid).first()
        pay_id = pay.id
        assert pay.status == "failed"

    adm_upd = admin_client.put(f"/api/admin/payments/{pay_id}", json={"status": "paid", "note": "Verified bank settlement"})
    assert adm_upd.status_code == 200
    assert adm_upd.get_json()["payment"]["status"] == "paid"

    with app.app_context():
        o_ref = db.session.get(Order, oid)
        assert o_ref.payment_status == "paid"
        assert o_ref.order_status == "confirmed"
