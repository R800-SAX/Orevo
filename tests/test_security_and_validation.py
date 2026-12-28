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
