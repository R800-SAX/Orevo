import json
import uuid
from datetime import datetime
from flask import Blueprint, request, jsonify, url_for
from flask_login import current_user
from app.extensions import db
from app.models import UploadedDesign, CustomOrder, BulkOrderEnquiry
from app.models.user import utcnow
from app.utils.security import (
    is_valid_email,
    is_valid_phone,
    save_design_upload,
    save_base64_preview_png,
    rate_limit,
    log_audit,
)

custom_bulk_bp = Blueprint("custom_bulk", __name__, url_prefix="/api")

VALID_TSHIRT_TYPES = {"Oversized", "Regular", "Regular Fit"}
VALID_SIZES = {"S", "M", "L", "XL", "XXL"}
VALID_PLACEMENTS = {"Front", "Back", "Front + Back"}


def _generate_ref(prefix: str) -> str:
    return f"{prefix}-{utcnow().strftime('%Y%m%d')}-{uuid.uuid4().hex[:5].upper()}"


def _build_milestones(status: str, quotation=None) -> list:
    st = (status or "Pending").strip()
    is_rejected = st == "Rejected"
    order_flow = ["Pending", "New", "Under Review", "Quotation Sent", "Approved", "In Production", "Completed"]
    rank = order_flow.index(st) if st in order_flow else 0

    return [
        {
            "label": "Request Received",
            "state": "done",
            "detail": "Custom order details and artwork saved.",
        },
        {
            "label": "Design Under Review",
            "state": "done" if rank >= 2 or is_rejected else "active",
            "detail": "Studio team inspects print placement and resolution.",
        },
        {
            "label": "Quotation Status",
            "state": "done" if (rank >= 3 or quotation is not None) else ("rejected" if is_rejected else "pending"),
            "detail": f"Quoted ₹{quotation:,.2f}" if quotation is not None else "Awaiting studio quotation.",
        },
        {
            "label": "Approval Status",
            "state": "rejected" if is_rejected else ("done" if rank >= 4 else "pending"),
            "detail": "Request rejected." if is_rejected else ("Approved for production." if rank >= 4 else "Pending confirmation."),
        },
        {
            "label": "Production Status",
            "state": "rejected" if is_rejected else ("done" if rank >= 6 else ("active" if rank == 5 else "pending")),
            "detail": "In production at OREVO studio." if rank == 5 else ("Production finished." if rank >= 6 else "Queued for production."),
        },
        {
            "label": "Completion Status",
            "state": "rejected" if is_rejected else ("done" if rank >= 6 else "pending"),
            "detail": "Completed & ready for dispatch." if rank >= 6 else "Pending completion.",
        },
    ]


@custom_bulk_bp.route("/custom-orders", methods=["POST"])
@rate_limit(max_calls=25, window_seconds=60)
def submit_custom_order():
    if request.content_type and "multipart/form-data" in request.content_type:
        data = request.form
        front_file = request.files.get("front_design_file") or request.files.get("design_file")
        back_file = request.files.get("back_design_file")
        ref_files = request.files.getlist("reference_files")
    else:
        data = request.get_json(silent=True) or {}
        front_file = None
        back_file = None
        ref_files = []

    mode = (data.get("mode") or "design_studio").strip()
    if mode not in ("design_studio", "upload_design"):
        mode = "design_studio"

    customer_name = (data.get("customer_name") or data.get("name") or "").strip()
    customer_email = (data.get("customer_email") or data.get("email") or "").strip().lower()
    customer_phone = (data.get("customer_phone") or data.get("phone") or "").strip()
    tshirt_type = (data.get("tshirt_type") or "").strip()
    tshirt_color = (data.get("tshirt_color") or "").strip()
    size = (data.get("size") or "").strip().upper()
    print_placement = (data.get("print_placement") or "Front + Back").strip()
    custom_instructions = (data.get("custom_instructions") or "").strip() or None
    front_preview_data = data.get("front_preview_data")
    back_preview_data = data.get("back_preview_data")
    design_config_raw = data.get("design_config_json")

    try:
        quantity = int(data.get("quantity") or 0)
    except (ValueError, TypeError):
        return jsonify({"error": "Quantity must be a valid number."}), 400

    if len(customer_name) < 2:
        return jsonify({"error": "Your full name is required."}), 400
    if not is_valid_email(customer_email):
        return jsonify({"error": "Please enter a valid email address."}), 400
    if not is_valid_phone(customer_phone):
        return jsonify({"error": "Please enter a valid 10-digit phone number."}), 400
    if tshirt_type not in VALID_TSHIRT_TYPES:
        return jsonify({"error": "Please select T-shirt type: Oversized or Regular."}), 400
    if not tshirt_color:
        return jsonify({"error": "Please select a T-shirt colour."}), 400
    if size not in VALID_SIZES:
        return jsonify({"error": "Please select a valid size (S, M, L, XL, XXL)."}), 400
    if quantity < 2 or quantity > 500:
        return jsonify({"error": "Minimum order quantity for custom T-shirts is 2 pieces (max 500)."}), 400
    if print_placement not in VALID_PLACEMENTS:
        return jsonify({"error": "Please choose print placement: Front, Back, or Front + Back."}), 400

    uid = current_user.id if current_user.is_authenticated else None

    front_design = None
    back_design = None
    ref_designs_meta = []

    try:
        if front_file and front_file.filename:
            meta = save_design_upload(front_file)
            front_design = UploadedDesign(user_id=uid, entity_type="custom_front", **meta)
            db.session.add(front_design)
            db.session.flush()

        if back_file and back_file.filename:
            meta = save_design_upload(back_file)
            back_design = UploadedDesign(user_id=uid, entity_type="custom_back", **meta)
            db.session.add(back_design)
            db.session.flush()

        for rf in ref_files:
            if rf and rf.filename:
                meta = save_design_upload(rf)
                ref_rec = UploadedDesign(user_id=uid, entity_type="custom_ref", **meta)
                db.session.add(ref_rec)
                db.session.flush()
                ref_designs_meta.append(ref_rec.to_dict())

        front_preview_url = save_base64_preview_png(front_preview_data, "front") if front_preview_data else None
        back_preview_url = save_base64_preview_png(back_preview_data, "back") if back_preview_data else None
    except ValueError as exc:
        db.session.rollback()
        return jsonify({"error": str(exc)}), 400

    design_config_str = None
    if design_config_raw:
        if isinstance(design_config_raw, dict):
            design_config_str = json.dumps(design_config_raw)
        else:
            try:
                json.loads(design_config_raw)
                design_config_str = str(design_config_raw)
            except Exception:
                return jsonify({"error": "Invalid design configuration JSON."}), 400

    ref_num = _generate_ref("ORV-CUST")
    order = CustomOrder(
        reference_number=ref_num,
        user_id=uid,
        design_id=(front_design.id if front_design else (back_design.id if back_design else None)),
        front_design_id=front_design.id if front_design else None,
        back_design_id=back_design.id if back_design else None,
        mode=mode,
        customer_name=customer_name,
        customer_email=customer_email,
        customer_phone=customer_phone,
        tshirt_type=tshirt_type,
        tshirt_color=tshirt_color,
        size=size,
        quantity=quantity,
        print_placement=print_placement,
        custom_instructions=custom_instructions,
        front_preview_url=front_preview_url,
        back_preview_url=back_preview_url,
        reference_images_json=json.dumps(ref_designs_meta) if ref_designs_meta else None,
        design_config_json=design_config_str,
        status="Pending",
        is_admin_notified=True,
    )
    db.session.add(order)
    log_audit("custom_order_submitted", "custom_order", ref_num, f"{mode} | {tshirt_type} {tshirt_color} x{quantity}", user_id=uid)
    db.session.commit()

    return jsonify(
        {
            "message": f"Custom T-shirt order received! Your reference ID is {ref_num}.",
            "reference_number": ref_num,
            "confirmation_url": url_for("web.custom_order_confirmation", reference_number=ref_num),
            "custom_order": order.to_dict(),
        }
    ), 201


@custom_bulk_bp.route("/bulk-orders", methods=["POST"])
@rate_limit(max_calls=20, window_seconds=60)
def submit_bulk_order():
    if request.content_type and "multipart/form-data" in request.content_type:
        data = request.form
        design_file = request.files.get("design_file")
        raw_sizes = data.get("size_breakdown_json") or "{}"
    else:
        data = request.get_json(silent=True) or {}
        design_file = None
        raw_sizes = data.get("size_breakdown") or {}

    contact_name = (data.get("contact_name") or data.get("name") or "").strip()
    organization_name = (data.get("organization_name") or "").strip()
    email = (data.get("email") or "").strip().lower()
    phone = (data.get("phone") or "").strip()
    tshirt_type = (data.get("tshirt_type") or "").strip()
    tshirt_colors = (data.get("tshirt_colors") or "").strip()
    printing_requirements = (data.get("printing_requirements") or "").strip()
    delivery_location = (data.get("delivery_location") or "").strip()
    expected_date_str = (data.get("expected_delivery_date") or "").strip()
    additional_instructions = (data.get("additional_instructions") or "").strip() or None

    try:
        total_quantity = int(data.get("total_quantity") or data.get("quantity") or 0)
    except (ValueError, TypeError):
        return jsonify({"error": "Total quantity must be a valid integer."}), 400

    if len(contact_name) < 2:
        return jsonify({"error": "Contact name is required."}), 400
    if len(organization_name) < 2:
        return jsonify({"error": "Organization or company name is required."}), 400
    if not is_valid_email(email):
        return jsonify({"error": "Please enter a valid email address."}), 400
    if not is_valid_phone(phone):
        return jsonify({"error": "Please enter a valid 10-digit phone number."}), 400
    if not tshirt_type:
        return jsonify({"error": "Please specify the T-shirt type."}), 400
    if total_quantity < 1:
        return jsonify({"error": "Required quantity must be at least 1."}), 400
    if not tshirt_colors:
        return jsonify({"error": "Please specify T-shirt colour preferences."}), 400
    if not printing_requirements:
        return jsonify({"error": "Please specify printing requirements."}), 400
    if not delivery_location:
        return jsonify({"error": "Delivery location is required."}), 400

    expected_date = None
    if expected_date_str:
        try:
            expected_date = datetime.strptime(expected_date_str, "%Y-%m-%d").date()
        except ValueError:
            return jsonify({"error": "Expected delivery date must be in YYYY-MM-DD format."}), 400

    if isinstance(raw_sizes, str):
        try:
            parsed_sizes = json.loads(raw_sizes)
        except Exception:
            parsed_sizes = {}
    elif isinstance(raw_sizes, dict):
        parsed_sizes = raw_sizes
    else:
        parsed_sizes = {}

    try:
        clean_sizes = {sz: max(0, int(parsed_sizes.get(sz, 0) or 0)) for sz in ["S", "M", "L", "XL", "XXL"]}
    except (TypeError, ValueError):
        return jsonify({"error": "Size breakdown quantities must be valid integers."}), 400

    uid = current_user.id if current_user.is_authenticated else None
    design_record = None
    if design_file and design_file.filename:
        try:
            meta = save_design_upload(design_file)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        design_record = UploadedDesign(
            user_id=uid,
            entity_type="bulk_enquiry",
            **meta,
        )
        db.session.add(design_record)
        db.session.flush()

    ref_num = _generate_ref("ORV-BULK")
    enquiry = BulkOrderEnquiry(
        reference_number=ref_num,
        user_id=uid,
        design_id=design_record.id if design_record else None,
        contact_name=contact_name,
        organization_name=organization_name,
        email=email,
        phone=phone,
        tshirt_type=tshirt_type,
        total_quantity=total_quantity,
        size_breakdown_json=json.dumps(clean_sizes),
        tshirt_colors=tshirt_colors,
        printing_requirements=printing_requirements,
        delivery_location=delivery_location,
        expected_delivery_date=expected_date,
        additional_instructions=additional_instructions,
        status="New",
        is_admin_notified=True,
    )
    db.session.add(enquiry)
    log_audit("bulk_enquiry_submitted", "bulk_order_enquiry", ref_num, f"{organization_name} x{total_quantity}", user_id=uid)
    db.session.commit()

    return jsonify(
        {
            "message": f"Bulk order enquiry submitted! Reference number: {ref_num}. Our merchandising team will prepare a custom quotation based on your specs.",
            "reference_number": ref_num,
            "bulk_enquiry": enquiry.to_dict(),
        }
    ), 201


@custom_bulk_bp.route("/enquiries/status", methods=["POST"])
@rate_limit(max_calls=30, window_seconds=60)
def lookup_enquiry_status():
    """
    Public-safe tracking lookup for Custom Orders (ORV-CUST-...) & Bulk Enquiries (ORV-BULK-...).
    Accepts `reference_number` and `contact` (or `email` / `phone`) and never exposes private PII or internal notes.
    """
    import re
    data = request.get_json(silent=True) or {}
    ref = (data.get("reference_number") or "").strip().upper()
    contact = (data.get("contact") or data.get("email") or data.get("phone") or "").strip()

    if not ref or not contact:
        return jsonify({"error": "Reference ID and registered email or phone number are required."}), 400

    contact_lower = contact.lower()
    contact_digits = re.sub(r"\D", "", contact)

    custom = CustomOrder.query.filter_by(reference_number=ref).first()
    if custom:
        phone_digits = re.sub(r"\D", "", custom.customer_phone or "")
        matches = (custom.customer_email == contact_lower) or (contact_digits and len(contact_digits) >= 10 and phone_digits.endswith(contact_digits[-10:]))
        if matches:
            return jsonify(
                {
                    "type": "custom",
                    "enquiry": custom.to_dict(public_safe=True),
                    "milestones": _build_milestones(custom.status, custom.estimated_quotation),
                }
            ), 200

    bulk = BulkOrderEnquiry.query.filter_by(reference_number=ref).first()
    if bulk:
        phone_digits = re.sub(r"\D", "", bulk.phone or "")
        matches = (bulk.email == contact_lower) or (contact_digits and len(contact_digits) >= 10 and phone_digits.endswith(contact_digits[-10:]))
        if matches:
            return jsonify(
                {
                    "type": "bulk",
                    "enquiry": bulk.to_dict(public_safe=True),
                    "milestones": _build_milestones(bulk.status, bulk.estimated_quotation),
                }
            ), 200

    return jsonify({"error": "No matching request found for that Reference ID and contact details."}), 404
