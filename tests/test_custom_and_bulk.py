import base64
from io import BytesIO
from PIL import Image


def _make_test_png_bytes():
    buf = BytesIO()
    img = Image.new("RGB", (120, 120), "#111111")
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


def _make_test_png_data_url():
    raw = _make_test_png_bytes().getvalue()
    return "data:image/png;base64," + base64.b64encode(raw).decode("ascii")


def test_navigation_homepage_and_custom_bulk_pages(client, admin_client):
    home_html = client.get("/").data.decode("utf-8")
    assert "CUSTOMIZE YOUR STYLE" in home_html
    assert "BULK ORDERS" in home_html
    assert "/customize" in home_html
    assert "/bulk-orders" in home_html

    cust_html = client.get("/customize").data.decode("utf-8")
    assert "CREATE YOUR OWN STYLE." in cust_html
    assert "Your imagination. Your design. Your OREVO." in cust_html
    assert "DESIGN IT YOURSELF" in cust_html
    assert "UPLOAD YOUR DESIGN" in cust_html
    assert "FRONT VIEW" in cust_html
    assert "BACK VIEW" in cust_html
    assert "SUBMIT CUSTOM ORDER" in cust_html
    assert "fabric" in cust_html

    bulk_html = client.get("/bulk-orders").data.decode("utf-8")
    assert "BIG IDEAS. BULK PRINTS." in bulk_html
    assert "GET A BULK QUOTE" in bulk_html

    assert admin_client.get("/admin/custom-orders").status_code == 200
    assert client.get("/admin/custom-orders").status_code == 302


def test_custom_studio_validation_uploads_previews_and_tracking(client, admin_client):
    # Minimum quantity 2 enforced
    low_qty = client.post(
        "/api/custom-orders",
        data={
            "customer_name": "Rohan Das",
            "customer_email": "rohan@example.com",
            "customer_phone": "+91 9811122233",
            "tshirt_type": "Oversized",
            "tshirt_color": "Black",
            "size": "L",
            "quantity": "1",
            "print_placement": "Front",
        },
        content_type="multipart/form-data",
    )
    assert low_qty.status_code == 400
    assert "Minimum order quantity" in low_qty.get_json()["error"]

    # Invalid file extension rejected
    bad_ext = client.post(
        "/api/custom-orders",
        data={
            "customer_name": "Rohan Das",
            "customer_email": "rohan@example.com",
            "customer_phone": "+91 9811122233",
            "tshirt_type": "Oversized",
            "tshirt_color": "Black",
            "size": "L",
            "quantity": "2",
            "print_placement": "Back",
            "front_design_file": (BytesIO(b"not an image"), "malware.exe"),
        },
        content_type="multipart/form-data",
    )
    assert bad_ext.status_code == 400

    # Unsafe SVG rejected
    bad_svg = client.post(
        "/api/custom-orders",
        data={
            "customer_name": "Rohan Das",
            "customer_email": "rohan@example.com",
            "customer_phone": "+91 9811122233",
            "tshirt_type": "Oversized",
            "tshirt_color": "Black",
            "size": "L",
            "quantity": "2",
            "print_placement": "Front",
            "front_design_file": (BytesIO(b"<svg><script>alert(1)</script></svg>"), "bad.svg"),
        },
        content_type="multipart/form-data",
    )
    assert bad_svg.status_code == 400

    # Valid Full Custom Studio submission: Front PNG, Back clean SVG, Reference PNG, Front/Back composite previews, JSON config
    clean_svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><circle cx="50" cy="50" r="40"/></svg>'
    preview_data = _make_test_png_data_url()
    res = client.post(
        "/api/custom-orders",
        data={
            "mode": "design_studio",
            "customer_name": "Rohan Das",
            "customer_email": "rohan@example.com",
            "customer_phone": "+91 9811122233",
            "tshirt_type": "Oversized",
            "tshirt_color": "Black",
            "size": "L",
            "quantity": "3",
            "print_placement": "Front + Back",
            "custom_instructions": "Puff print back graphic, crisp matte chest print.",
            "front_design_file": (_make_test_png_bytes(), "front_art.png"),
            "back_design_file": (BytesIO(clean_svg), "back_vector.svg"),
            "reference_files": (_make_test_png_bytes(), "moodboard_ref.png"),
            "front_preview_data": preview_data,
            "back_preview_data": preview_data,
            "design_config_json": '{"mode":"design_studio","canvas_front":{"objects":[{"type":"i-text","text":"OREVO"}]},"canvas_back":{"objects":[]}}',
        },
        content_type="multipart/form-data",
    )
    assert res.status_code == 201
    payload = res.get_json()
    ref_num = payload["reference_number"]
    assert ref_num.startswith("ORV-CUST-")
    order = payload["custom_order"]
    assert order["status"] == "Pending"
    assert order["front_preview_url"].startswith("/media/uploads/previews/")
    assert order["back_preview_url"].startswith("/media/uploads/previews/")
    assert order["front_design_id"] is not None
    assert order["back_design_id"] is not None
    assert len(order["reference_images"]) == 1

    # Confirmation page & generated preview URLs accessible
    conf = client.get(payload["confirmation_url"])
    assert conf.status_code == 200
    assert ref_num in conf.data.decode("utf-8")
    assert client.get(order["front_preview_url"]).status_code == 200
    assert client.get(order["back_preview_url"]).status_code == 200

    # Unauthenticated guest blocked from admin endpoints (401)
    assert client.get("/api/admin/custom-orders").status_code == 401

    # Admin views requests, downloads front/back artwork, updates status & quotation
    listed = admin_client.get("/api/admin/custom-orders")
    assert listed.status_code == 200
    assert any(o["reference_number"] == ref_num for o in listed.get_json()["custom_orders"])

    dl_front = admin_client.get(f"/api/admin/designs/{order['front_design_id']}/download")
    dl_back = admin_client.get(f"/api/admin/designs/{order['back_design_id']}/download")
    assert dl_front.status_code == 200 and len(dl_front.data) > 50
    assert dl_back.status_code == 200 and b"<svg" in dl_back.data

    upd = admin_client.put(
        f"/api/admin/custom-orders/{order['id']}",
        json={
            "status": "Quotation Sent",
            "estimated_quotation": 2699.00,
            "quotation_notes": "3x 260 GSM Oversized + Front/Back puff print",
            "internal_notes": "Verified vector SVG resolution",
        },
    )
    assert upd.status_code == 200
    assert upd.get_json()["custom_order"]["status"] == "Quotation Sent"
    assert upd.get_json()["custom_order"]["estimated_quotation"] == 2699.0

    # Customer tracks request by reference ID & phone (without leaking internal_notes/PII)
    track = client.post(
        "/api/enquiries/status",
        json={"reference_number": ref_num, "contact": "9811122233"},
    )
    assert track.status_code == 200
    trk_data = track.get_json()
    assert trk_data["enquiry"]["status"] == "Quotation Sent"
    assert trk_data["enquiry"]["estimated_quotation"] == 2699.0
    assert "internal_notes" not in trk_data["enquiry"]
    assert "customer_email" not in trk_data["enquiry"]
    milestone_labels = [m["label"] for m in trk_data["milestones"]]
    assert "Request Received" in milestone_labels
    assert "Quotation Status" in milestone_labels
    assert "Completion Status" in milestone_labels


def test_bulk_order_enquiry_upload_and_admin_workflow(client, admin_client):
    png_buf = _make_test_png_bytes()
    res = client.post(
        "/api/bulk-orders",
        data={
            "contact_name": "Ananya Iyer",
            "organization_name": "IIT Bombay TechFest Club",
            "email": "ananya@techfest.org",
            "phone": "+91 9820012345",
            "tshirt_type": "Oversized",
            "total_quantity": "150",
            "size_breakdown_json": '{"S": 20, "M": 50, "L": 45, "XL": 25, "XXL": 10}',
            "tshirt_colors": "Washed Black, Vintage Cream",
            "printing_requirements": "Front chest emblem + large back fest graphic",
            "delivery_location": "Powai, Mumbai 400076",
            "expected_delivery_date": "2027-01-15",
            "additional_instructions": "Individual size-labelled polybags.",
            "design_file": (png_buf, "techfest_crest.png"),
        },
        content_type="multipart/form-data",
    )
    assert res.status_code == 201
    payload = res.get_json()
    ref_num = payload["reference_number"]
    assert ref_num.startswith("ORV-BULK-")
    enq_id = payload["bulk_enquiry"]["id"]
    assert payload["bulk_enquiry"]["size_breakdown"]["M"] == 50

    upd = admin_client.put(
        f"/api/admin/bulk-orders/{enq_id}",
        json={
            "status": "In Production",
            "estimated_quotation": 74500.00,
            "quotation_notes": "150x 260 GSM Oversized + screen print",
            "internal_notes": "Advance invoice sent",
        },
    )
    assert upd.status_code == 200
    assert upd.get_json()["bulk_enquiry"]["status"] == "In Production"
    assert upd.get_json()["bulk_enquiry"]["estimated_quotation"] == 74500.0

    lookup = client.post(
        "/api/enquiries/status",
        json={"reference_number": ref_num, "email": "ananya@techfest.org"},
    )
    assert lookup.status_code == 200
    assert lookup.get_json()["enquiry"]["status"] == "In Production"
