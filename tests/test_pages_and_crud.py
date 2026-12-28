from app.models import Product


def test_customer_and_admin_pages_render(app, client, admin_client):
    with app.app_context():
        p = Product.query.first()
        slug = p.slug

    public_pages = [
        "/",
        "/shop",
        "/new-arrivals",
        "/collections",
        f"/product/{slug}",
        "/search?q=void",
        "/cart",
        "/checkout",
        "/login",
        "/register",
        "/wishlist",
        "/about",
        "/contact",
        "/shipping-policy",
        "/return-policy",
        "/privacy-policy",
        "/terms",
        "/track-order",
        "/admin/login",
    ]
    for url in public_pages:
        resp = client.get(url)
        assert resp.status_code == 200, f"Public page {url} returned {resp.status_code}"

    # Verify About & Contact pages have full required content & working links
    about_html = client.get("/about").data.decode("utf-8")
    assert "WEAR YOUR IDENTITY." in about_html
    assert "BRAND STORY" in about_html
    assert "OUR VISION" in about_html
    assert "OUR MISSION" in about_html

    contact_html = client.get("/contact").data.decode("utf-8")
    assert "GET IN TOUCH" in contact_html
    assert "mailto:rajya.sax2004@gmail.com" in contact_html
    assert "tel:+918000495747" in contact_html
    assert 'id="contactForm"' in contact_html

    # Authenticated customer pages
    client.post(
        "/api/auth/register",
        json={"full_name": "Page Tester", "email": "pagetester@orevo.in", "password": "Password@123"},
    )
    for url in ["/account", "/account/orders"]:
        assert client.get(url).status_code == 200

    # Admin pages (15 protected pages + /admin/login above = 16)
    with app.app_context():
        pid = Product.query.first().id
    admin_pages = [
        "/admin/dashboard",
        "/admin/products",
        "/admin/products/add",
        f"/admin/products/{pid}/edit",
        "/admin/categories",
        "/admin/orders",
        "/admin/customers",
        "/admin/inventory",
        "/admin/coupons",
        "/admin/analytics",
        "/admin/expenses",
        "/admin/business-records",
        "/admin/google-sheets",
        "/admin/excel-exports",
        "/admin/integrations",
        "/admin/settings",
    ]
    for url in admin_pages:
        resp = admin_client.get(url)
        assert resp.status_code == 200, f"Admin page {url} returned {resp.status_code}"

    # Verify integrations status API reports MySQL & Razorpay Test Mode
    integ = admin_client.get("/api/admin/integrations/status")
    assert integ.status_code == 200
    integ_data = integ.get_json()["integrations"]
    assert integ_data["mysql"]["connected"] is True
    assert integ_data["mysql"]["table_count"] >= 23
    assert integ_data["razorpay"]["mode"] == "test"


def test_contact_newsletter_and_admin_crud(admin_client, client):
    nl = client.post("/api/newsletter/subscribe", json={"email": "drop@orevo.in"})
    assert nl.status_code == 201

    ct = client.post(
        "/api/contact",
        json={
            "name": "Devika",
            "email": "devika@example.com",
            "subject": "Sizing inquiry",
            "message": "Do your 260 GSM tees shrink after cold wash?",
        },
    )
    assert ct.status_code == 201

    # Admin create, update, delete product
    cats = admin_client.get("/api/admin/categories").get_json()["categories"]
    cat_id = cats[0]["id"]
    create_p = admin_client.post(
        "/api/admin/products",
        json={
            "name": "TEST STUDIO TEE",
            "sku": "ORV-TST-900",
            "category_id": cat_id,
            "description": "Heavyweight test garment.",
            "cost_price": 400,
            "selling_price": 1599,
            "variants": {"S": 5, "M": 10, "L": 10, "XL": 5, "XXL": 2},
        },
    )
    assert create_p.status_code == 201
    created_product = create_p.get_json()["product"]
    pid = created_product["id"]
    assert created_product["primary_image"] is None

    # Product detail without images renders COMING SOON placeholder
    detail_page = client.get(f"/product/{created_product['slug']}")
    assert detail_page.status_code == 200
    assert b"COMING SOON" in detail_page.data
    assert b"OREVO" in detail_page.data

    upd_p = admin_client.put(
        f"/api/admin/products/{pid}",
        json={"name": "TEST STUDIO TEE V2", "selling_price": 1699},
    )
    assert upd_p.status_code == 200
    assert upd_p.get_json()["product"]["name"] == "TEST STUDIO TEE V2"

    del_p = admin_client.delete(f"/api/admin/products/{pid}")
    assert del_p.status_code == 200

    # Render health check & Cloud MySQL URI normalization
    hz = client.get("/healthz")
    assert hz.status_code == 200
    assert hz.get_json()["status"] == "ok"

    from config import _normalize_mysql_url
    clean_uri, ssl_flag = _normalize_mysql_url("mysql://u:p@db.aivencloud.com:12345/orevo_db?ssl-mode=REQUIRED")
    assert clean_uri.startswith("mysql+pymysql://")
    assert "ssl-mode" not in clean_uri
    assert ssl_flag is True


def test_product_customer_reviews_and_admin_moderation(app, client, admin_client):
    with app.app_context():
        p = Product.query.filter_by(sku="ORV-FD-001").first() or Product.query.first()
        pid = p.id
        slug = p.slug

    # Place an order so reviewer becomes a verified buyer
    client.post("/api/cart/add", json={"product_id": pid, "size": "M", "quantity": 1})
    o_res = client.post(
        "/api/orders/create",
        json={
            "full_name": "Karan Reviewer",
            "email": "karan.rev@example.com",
            "phone": "+91 9811199887",
            "address": "10 Johari Bazar",
            "city": "Jaipur",
            "state": "Rajasthan",
            "pin_code": "302003",
            "payment_method": "COD",
        },
    )
    assert o_res.status_code == 201

    # Submit customer review -> marked verified buyer, email hidden publicly
    rev_res = client.post(
        f"/api/products/{pid}/reviews",
        json={
            "reviewer_name": "Karan Reviewer",
            "reviewer_email": "karan.rev@example.com",
            "rating": 5,
            "title": "Heavyweight perfection",
            "comment": "Fabric drape and screen print look insane in person.",
        },
    )
    assert rev_res.status_code == 201
    rev_data = rev_res.get_json()
    assert rev_data["review"]["is_verified_purchase"] is True
    assert "reviewer_email" not in rev_data["review"]
    assert rev_data["average_rating"] == 5.0
    assert rev_data["review_count"] == 1

    # Storefront detail page renders Customer Reviews section cleanly
    assert b"CUSTOMER REVIEWS" in client.get(f"/product/{slug}").data

    # Admin Orders API surfaces customer_reviews column data cleanly
    adm_orders = admin_client.get("/api/admin/orders?q=karan.rev@example.com")
    assert adm_orders.status_code == 200
    orders_list = adm_orders.get_json()["orders"]
    assert len(orders_list) >= 1
    assert orders_list[0]["customer_reviews"][0]["rating"] == 5

    # Admin moderates review (add reply + hide) and verifies public list hides it
    rev_id = rev_data["review"]["id"]
    mod = admin_client.put(
        f"/api/admin/reviews/{rev_id}",
        json={"is_approved": False, "admin_reply": "Appreciate the love!"},
    )
    assert mod.status_code == 200
    assert mod.get_json()["review"]["admin_reply"] == "Appreciate the love!"

    pub = client.get(f"/api/products/{pid}/reviews").get_json()
    assert pub["review_count"] == 0
