def test_auth_register_login_logout_profile(client):
    # Register
    reg = client.post(
        "/api/auth/register",
        json={
            "full_name": "Aarav Mehta",
            "email": "aarav@example.com",
            "phone": "+91 9811122334",
            "password": "Password@123",
        },
    )
    assert reg.status_code == 201
    assert reg.get_json()["user"]["email"] == "aarav@example.com"

    # Profile while logged in
    prof = client.get("/api/auth/profile")
    assert prof.status_code == 200
    assert prof.get_json()["user"]["full_name"] == "Aarav Mehta"

    # Update profile + address
    upd = client.put(
        "/api/auth/profile",
        json={
            "full_name": "Aarav K. Mehta",
            "address": {
                "address_line": "42 Bandra West",
                "city": "Mumbai",
                "state": "Maharashtra",
                "pin_code": "400050",
            },
        },
    )
    assert upd.status_code == 200
    assert upd.get_json()["user"]["full_name"] == "Aarav K. Mehta"
    assert len(upd.get_json()["user"]["addresses"]) == 1

    # Logout
    out = client.post("/api/auth/logout")
    assert out.status_code == 200
    assert client.get("/api/auth/profile").status_code == 401

    # Login again
    login = client.post(
        "/api/auth/login",
        json={"email": "aarav@example.com", "password": "Password@123"},
    )
    assert login.status_code == 200

    # Invalid password rejected
    bad = client.post(
        "/api/auth/login",
        json={"email": "aarav@example.com", "password": "WrongPassword"},
    )
    assert bad.status_code == 401


def test_product_and_category_apis(client):
    cats = client.get("/api/categories")
    assert cats.status_code == 200
    assert len(cats.get_json()["categories"]) >= 4

    prods = client.get("/api/products?page=1&per_page=8")
    assert prods.status_code == 200
    data = prods.get_json()
    assert len(data["products"]) >= 1
    first_id = data["products"][0]["id"]

    detail = client.get(f"/api/products/{first_id}")
    assert detail.status_code == 200
    assert detail.get_json()["product"]["id"] == first_id

    search = client.get("/api/products/search?q=OVERSIZED")
    assert search.status_code == 200
    assert search.get_json()["total"] >= 1

    feat = client.get("/api/products/featured")
    assert feat.status_code == 200
    assert len(feat.get_json()["products"]) >= 1

    new_arr = client.get("/api/products/new-arrivals")
    assert new_arr.status_code == 200
    assert len(new_arr.get_json()["products"]) >= 1

    # Verify THE FIRST DROP collection and both sample catalogue products
    fd = client.get("/api/products?category=the-first-drop")
    assert fd.status_code == 200
    fd_products = fd.get_json()["products"]
    skus = {p["sku"]: p for p in fd_products}
    assert "ORV-FD-001" in skus
    assert "ORV-FD-002" in skus
    assert skus["ORV-FD-001"]["selling_price"] == 899.0
    assert skus["ORV-FD-002"]["selling_price"] == 799.0
    assert len(skus["ORV-FD-001"]["images"]) >= 2
    assert len(skus["ORV-FD-002"]["images"]) >= 2


def test_wishlist_and_admin_rbac(client):
    # Unauthenticated wishlist returns 401
    assert client.get("/api/wishlist").status_code == 401

    # Register normal customer
    client.post(
        "/api/auth/register",
        json={"full_name": "Riya Shah", "email": "riya@example.com", "password": "Password@123"},
    )
    # Customer blocked from admin APIs
    assert client.get("/api/admin/dashboard").status_code == 403
    assert client.post("/api/admin/expenses", json={"category": "Printing", "description": "Test", "amount": 500}).status_code == 403

    prod_id = client.get("/api/products").get_json()["products"][0]["id"]
    add_wl = client.post("/api/wishlist/add", json={"product_id": prod_id})
    assert add_wl.status_code == 200
    assert len(add_wl.get_json()["items"]) == 1

    item_id = add_wl.get_json()["items"][0]["id"]
    rem_wl = client.delete(f"/api/wishlist/remove/{item_id}")
    assert rem_wl.status_code == 200
    assert len(rem_wl.get_json()["items"]) == 0
