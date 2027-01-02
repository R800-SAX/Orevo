import json
import uuid
from datetime import datetime, date
from decimal import Decimal, InvalidOperation
from flask import Blueprint, request, jsonify, send_file, current_app
from flask_login import login_required, current_user
from app.extensions import db
from app.models import (
    Category,
    Product,
    ProductImage,
    ProductVariant,
    ProductReview,
    Order,
    OrderNotification,
    CustomerNotification,
    Address,
    Payment,
    User,
    Role,
    Coupon,
    Expense,
    InventoryTransaction,
    ContactMessage,
    BusinessSetting,
    CustomOrder,
    BulkOrderEnquiry,
    UploadedDesign,
    Shipment,
    ENQUIRY_STATUSES,
    ORDER_STATUS_LABELS,
)
from app.models.user import utcnow
from app.services.analytics_service import get_financial_summary, get_charts_data
from app.services.inventory_service import adjust_variant_stock, get_low_stock_variants
from app.services.order_service import update_order_status
from app.services.notification_service import (
    retry_failed_notifications_for_order,
    retry_single_notification,
)
from app.services.shipping_service import (
    get_shiprocket_status,
    create_shiprocket_shipment,
    generate_shiprocket_awb,
    generate_shiprocket_label,
    sync_shiprocket_tracking,
    cancel_shiprocket_shipment,
    create_shiprocket_return,
)
from app.services.excel_export_service import generate_excel_report
from app.services.integrations_service import get_all_integrations_status
from app.services.google_sheets_service import (
    enqueue_sync_task,
    process_sync_queue,
    full_manual_sync,
    retry_failed_sync_tasks,
    test_connection,
    get_sync_status_summary,
)
from app.utils.security import admin_required, slugify, save_uploaded_image, log_audit

admin_api_bp = Blueprint("admin_api", __name__, url_prefix="/api/admin")


def _parse_int(val, field: str, default=None):
    if val in (None, "", "null"):
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        raise ValueError(f"{field} must be a valid integer.")


def _parse_decimal(val, field: str, default=None):
    if val in (None, "", "null"):
        return default
    try:
        return Decimal(str(val))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{field} must be a valid number.")


def _parse_date(val, field: str):
    if not val:
        return None
    try:
        return datetime.strptime(str(val).strip(), "%Y-%m-%d")
    except ValueError:
        raise ValueError(f"{field} must be in YYYY-MM-DD format.")

EXPENSE_CATEGORIES = [
    "Raw Materials",
    "T-shirt Purchase",
    "Printing",
    "Packaging",
    "Shipping",
    "Marketing",
    "Photography",
    "Miscellaneous",
]


def _enqueue_and_process(entity_type: str, entity_id, payload: dict = None):
    try:
        enqueue_sync_task(entity_type, entity_id, action="upsert", payload=payload)
        enqueue_sync_task("summary", "global", action="refresh_summary")
        process_sync_queue(limit=15)
    except Exception as exc:
        current_app.logger.warning(f"Admin Google Sheets sync error: {exc}")


# ---------------- DASHBOARD & ANALYTICS ----------------

@admin_api_bp.route("/dashboard", methods=["GET"])
@login_required
@admin_required
def dashboard_data():
    kpis = get_financial_summary()
    charts = get_charts_data()
    recent_orders = [o.to_dict() for o in Order.query.order_by(Order.created_at.desc()).limit(8).all()]
    low_stock = [
        {
            "product_id": v.product_id,
            "product_name": v.product.name if v.product else "",
            "sku": v.sku,
            "size": v.size,
            "stock_quantity": v.stock_quantity,
            "threshold": v.low_stock_threshold,
        }
        for v in get_low_stock_variants()[:10]
    ]
    sheets = get_sync_status_summary()
    integrations = get_all_integrations_status()
    kpis["new_custom_orders"] = CustomOrder.query.filter(CustomOrder.status.in_(["Pending", "New"])).count()
    kpis["new_bulk_enquiries"] = BulkOrderEnquiry.query.filter(BulkOrderEnquiry.status.in_(["Pending", "New"])).count()
    return jsonify(
        {
            "kpis": kpis,
            "charts": charts,
            "recent_orders": recent_orders,
            "low_stock": low_stock,
            "sheets": sheets,
            "integrations": integrations,
        }
    ), 200


@admin_api_bp.route("/integrations/status", methods=["GET"])
@login_required
@admin_required
def integrations_status():
    return jsonify({"integrations": get_all_integrations_status()}), 200


@admin_api_bp.route("/analytics", methods=["GET"])
@login_required
@admin_required
def analytics_data():
    start_str = request.args.get("start_date")
    end_str = request.args.get("end_date")
    try:
        start_dt = _parse_date(start_str, "start_date")
        end_dt_raw = _parse_date(end_str, "end_date")
        end_dt = end_dt_raw.replace(hour=23, minute=59, second=59) if end_dt_raw else None
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify(
        {
            "summary": get_financial_summary(start_date=start_dt, end_date=end_dt),
            "charts": get_charts_data(),
        }
    ), 200


# ---------------- PRODUCTS MANAGEMENT ----------------

@admin_api_bp.route("/products", methods=["GET"])
@login_required
@admin_required
def admin_list_products():
    q = (request.args.get("q") or "").strip()
    query = Product.query
    if q:
        pattern = f"%{q}%"
        query = query.filter((Product.name.ilike(pattern)) | (Product.sku.ilike(pattern)))
    products = query.order_by(Product.created_at.desc()).all()
    return jsonify({"products": [p.to_dict(include_cost=True) for p in products]}), 200


@admin_api_bp.route("/products", methods=["POST"])
@login_required
@admin_required
def admin_create_product():
    if request.content_type and "multipart/form-data" in request.content_type:
        form_data = request.form
        raw_variants = json.loads(form_data.get("variants_json") or "{}")
        image_urls_input = json.loads(form_data.get("image_urls_json") or "[]")
        uploaded_files = request.files.getlist("images")
    else:
        form_data = request.get_json(silent=True) or {}
        raw_variants = form_data.get("variants") or {}
        image_urls_input = form_data.get("image_urls") or []
        uploaded_files = []

    name = (form_data.get("name") or "").strip()
    sku = (form_data.get("sku") or "").strip().upper()
    description = (form_data.get("description") or "").strip()
    fabric_details = (form_data.get("fabric_details") or "").strip() or None
    color = (form_data.get("color") or "").strip() or None
    try:
        category_id = _parse_int(form_data.get("category_id"), "category_id")
        cost_price = _parse_decimal(form_data.get("cost_price"), "cost_price", Decimal("0"))
        selling_price = _parse_decimal(form_data.get("selling_price"), "selling_price", Decimal("0"))
        discount_price = _parse_decimal(form_data.get("discount_price"), "discount_price", None)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    status = (form_data.get("status") or "active").strip().lower()
    is_featured = str(form_data.get("is_featured", "")).lower() in ("true", "1", "yes", "on")
    is_bestseller = str(form_data.get("is_bestseller", "")).lower() in ("true", "1", "yes", "on")
    is_new_arrival = str(form_data.get("is_new_arrival", "")).lower() in ("true", "1", "yes", "on")

    if not name or not sku or not category_id or selling_price <= 0:
        return jsonify({"error": "Product name, SKU, category, and selling price (> 0) are required."}), 400
    if not db.session.get(Category, category_id):
        return jsonify({"error": "Selected category does not exist."}), 400
    if Product.query.filter_by(sku=sku).first():
        return jsonify({"error": f"SKU '{sku}' already exists."}), 409

    base_slug = slugify(name)
    slug = base_slug
    counter = 1
    while Product.query.filter_by(slug=slug).first():
        slug = f"{base_slug}-{counter}"
        counter += 1

    # Handle variants (S, M, L, XL, XXL)
    standard_sizes = current_app.config.get("STANDARD_SIZES", ["S", "M", "L", "XL", "XXL"])
    try:
        if isinstance(raw_variants, list):
            variants_map = {str(v.get("size", "")).upper(): _parse_int(v.get("stock_quantity"), "stock_quantity", 0) for v in raw_variants}
        elif isinstance(raw_variants, dict):
            variants_map = {str(k).upper(): _parse_int(v, f"stock[{k}]", 0) for k, v in raw_variants.items()}
        else:
            variants_map = {}
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    product = Product(
        category_id=category_id,
        name=name,
        slug=slug,
        sku=sku,
        description=description or name,
        fabric_details=fabric_details,
        color=color,
        cost_price=cost_price,
        selling_price=selling_price,
        discount_price=discount_price,
        status=status if status in ("active", "draft", "archived") else "active",
        is_featured=is_featured,
        is_bestseller=is_bestseller,
        is_new_arrival=is_new_arrival,
    )
    db.session.add(product)
    db.session.flush()

    for size in standard_sizes:
        qty = max(0, variants_map.get(size, 0))
        variant = ProductVariant(
            product_id=product.id,
            size=size,
            sku=f"{sku}-{size}",
            stock_quantity=qty,
            low_stock_threshold=current_app.config.get("LOW_STOCK_THRESHOLD", 5),
        )
        db.session.add(variant)
        db.session.flush()
        if qty > 0:
            db.session.add(
                InventoryTransaction(
                    product_id=product.id,
                    variant_id=variant.id,
                    change_type="restock",
                    quantity_change=qty,
                    previous_stock=0,
                    new_stock=qty,
                    reference_note="Initial product creation stock",
                    created_by=current_user.id,
                )
            )

    # Handle uploaded & URL images
    saved_urls = []
    for f in uploaded_files:
        if f and f.filename:
            try:
                saved_urls.append(save_uploaded_image(f, "products"))
            except ValueError as exc:
                db.session.rollback()
                return jsonify({"error": str(exc)}), 400
    for url in image_urls_input:
        if url and str(url).strip():
            saved_urls.append(str(url).strip())

    for idx, img_url in enumerate(saved_urls):
        db.session.add(
            ProductImage(
                product_id=product.id,
                image_url=img_url,
                alt_text=name,
                is_primary=(idx == 0),
                sort_order=idx,
            )
        )

    log_audit("product_created", "product", product.id, f"Created {sku} - {name}")
    db.session.commit()
    _enqueue_and_process("product", product.id)

    return jsonify({"message": "Product created successfully.", "product": product.to_dict(include_cost=True)}), 201


@admin_api_bp.route("/products/<int:product_id>", methods=["PUT"])
@login_required
@admin_required
def admin_update_product(product_id):
    product = db.session.get(Product, product_id)
    if not product:
        return jsonify({"error": "Product not found."}), 404

    if request.content_type and "multipart/form-data" in request.content_type:
        data = request.form
        raw_variants = json.loads(data.get("variants_json") or "null")
        uploaded_files = request.files.getlist("images")
        image_urls_input = json.loads(data.get("image_urls_json") or "null")
    else:
        data = request.get_json(silent=True) or {}
        raw_variants = data.get("variants")
        uploaded_files = []
        image_urls_input = data.get("image_urls")

    try:
        if "name" in data and data["name"]:
            product.name = data["name"].strip()
        if "category_id" in data and data["category_id"] not in (None, ""):
            cid = _parse_int(data["category_id"], "category_id")
            if not db.session.get(Category, cid):
                return jsonify({"error": "Selected category does not exist."}), 400
            product.category_id = cid
        if "description" in data:
            product.description = (data["description"] or "").strip()
        if "fabric_details" in data:
            product.fabric_details = (data["fabric_details"] or "").strip() or None
        if "color" in data:
            product.color = (data["color"] or "").strip() or None
        if "cost_price" in data and data["cost_price"] not in (None, ""):
            product.cost_price = _parse_decimal(data["cost_price"], "cost_price")
        if "selling_price" in data and data["selling_price"] not in (None, ""):
            product.selling_price = _parse_decimal(data["selling_price"], "selling_price")
        if "discount_price" in data:
            product.discount_price = _parse_decimal(data["discount_price"], "discount_price", None)
        if "status" in data and data["status"] in ("active", "draft", "archived"):
            product.status = data["status"]
        if "is_featured" in data:
            product.is_featured = str(data["is_featured"]).lower() in ("true", "1", "yes", "on")
        if "is_bestseller" in data:
            product.is_bestseller = str(data["is_bestseller"]).lower() in ("true", "1", "yes", "on")
        if "is_new_arrival" in data:
            product.is_new_arrival = str(data["is_new_arrival"]).lower() in ("true", "1", "yes", "on")

        # Update size-wise stock if supplied
        if raw_variants is not None:
            if isinstance(raw_variants, list):
                v_map = {str(v["size"]).upper(): _parse_int(v["stock_quantity"], "stock_quantity", 0) for v in raw_variants if "size" in v}
            elif isinstance(raw_variants, dict):
                v_map = {str(k).upper(): _parse_int(v, f"stock[{k}]", 0) for k, v in raw_variants.items()}
            else:
                v_map = {}

            for size, new_qty in v_map.items():
                variant = ProductVariant.query.filter_by(product_id=product.id, size=size).first()
                if variant:
                    diff = max(0, new_qty) - variant.stock_quantity
                    if diff != 0:
                        adjust_variant_stock(
                            variant_id=variant.id,
                            quantity_change=diff,
                            change_type="adjustment",
                            reference_note="Admin product update",
                            user_id=current_user.id,
                        )
                else:
                    v = ProductVariant(
                        product_id=product.id,
                        size=size,
                        sku=f"{product.sku}-{size}",
                        stock_quantity=max(0, new_qty),
                    )
                    db.session.add(v)
    except ValueError as exc:
        db.session.rollback()
        return jsonify({"error": str(exc)}), 400

    # Append new uploaded files if any
    next_order = len(product.images)
    for f in uploaded_files:
        if f and f.filename:
            try:
                url = save_uploaded_image(f, "products")
                db.session.add(
                    ProductImage(
                        product_id=product.id,
                        image_url=url,
                        alt_text=product.name,
                        is_primary=(next_order == 0),
                        sort_order=next_order,
                    )
                )
                next_order += 1
            except ValueError as exc:
                db.session.rollback()
                return jsonify({"error": str(exc)}), 400

    if isinstance(image_urls_input, list):
        for url in image_urls_input:
            if url and str(url).strip():
                db.session.add(
                    ProductImage(
                        product_id=product.id,
                        image_url=str(url).strip(),
                        alt_text=product.name,
                        is_primary=(next_order == 0),
                        sort_order=next_order,
                    )
                )
                next_order += 1

    log_audit("product_updated", "product", product.id, f"Updated {product.sku}")
    db.session.commit()
    _enqueue_and_process("product", product.id)

    return jsonify({"message": "Product updated successfully.", "product": product.to_dict(include_cost=True)}), 200


@admin_api_bp.route("/products/<int:product_id>/images/<int:image_id>", methods=["DELETE"])
@login_required
@admin_required
def admin_delete_product_image(product_id, image_id):
    img = ProductImage.query.filter_by(id=image_id, product_id=product_id).first()
    if not img:
        return jsonify({"error": "Image not found."}), 404
    was_primary = img.is_primary
    db.session.delete(img)
    db.session.flush()
    if was_primary:
        nxt = ProductImage.query.filter_by(product_id=product_id).order_by(ProductImage.sort_order.asc(), ProductImage.id.asc()).first()
        if nxt:
            nxt.is_primary = True
    db.session.commit()
    return jsonify({"message": "Image removed."}), 200


@admin_api_bp.route("/products/<int:product_id>/images/<int:image_id>/primary", methods=["PUT"])
@login_required
@admin_required
def admin_set_primary_product_image(product_id, image_id):
    img = ProductImage.query.filter_by(id=image_id, product_id=product_id).first()
    if not img:
        return jsonify({"error": "Image not found."}), 404
    ProductImage.query.filter_by(product_id=product_id).update({"is_primary": False})
    img.is_primary = True
    img.sort_order = 0
    db.session.commit()
    return jsonify({"message": "Primary product image updated."}), 200


@admin_api_bp.route("/products/<int:product_id>", methods=["DELETE"])
@login_required
@admin_required
def admin_delete_product(product_id):
    product = db.session.get(Product, product_id)
    if not product:
        return jsonify({"error": "Product not found."}), 404

    sku = product.sku
    # Soft-archive if product has historical order items, or hard delete if clean
    from app.models import OrderItem
    has_orders = OrderItem.query.filter_by(product_id=product.id).first() is not None
    if has_orders:
        product.status = "archived"
        log_audit("product_archived", "product", product.id, f"Archived {sku} (has order history)")
        db.session.commit()
        _enqueue_and_process("product", product.id)
        return jsonify({"message": "Product archived to preserve order history."}), 200

    db.session.delete(product)
    log_audit("product_deleted", "product", product_id, f"Deleted {sku}")
    db.session.commit()
    return jsonify({"message": "Product deleted successfully."}), 200


# ---------------- CATEGORIES ----------------

@admin_api_bp.route("/categories", methods=["GET"])
@login_required
@admin_required
def admin_list_categories():
    cats = Category.query.order_by(Category.display_order.asc(), Category.id.asc()).all()
    return jsonify({"categories": [c.to_dict() for c in cats]}), 200


@admin_api_bp.route("/categories", methods=["POST"])
@login_required
@admin_required
def admin_create_category():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "Category name is required."}), 400
    slug = slugify(data.get("slug") or name)
    if Category.query.filter((Category.name == name) | (Category.slug == slug)).first():
        return jsonify({"error": "Category already exists."}), 409

    try:
        display_order = _parse_int(data.get("display_order"), "display_order", 0)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    cat = Category(
        name=name,
        slug=slug,
        description=(data.get("description") or "").strip() or None,
        image_url=(data.get("image_url") or "").strip() or None,
        display_order=display_order,
        is_active=bool(data.get("is_active", True)),
    )
    db.session.add(cat)
    db.session.commit()
    return jsonify({"message": "Category created.", "category": cat.to_dict()}), 201


@admin_api_bp.route("/categories/<int:category_id>", methods=["PUT"])
@login_required
@admin_required
def admin_update_category(category_id):
    cat = db.session.get(Category, category_id)
    if not cat:
        return jsonify({"error": "Category not found."}), 404
    data = request.get_json(silent=True) or {}
    if "name" in data and data["name"]:
        cat.name = data["name"].strip()
    if "description" in data:
        cat.description = (data["description"] or "").strip() or None
    if "display_order" in data:
        try:
            cat.display_order = _parse_int(data["display_order"], "display_order", 0)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
    if "is_active" in data:
        cat.is_active = bool(data["is_active"])
    db.session.commit()
    return jsonify({"message": "Category updated.", "category": cat.to_dict()}), 200


@admin_api_bp.route("/categories/<int:category_id>", methods=["DELETE"])
@login_required
@admin_required
def admin_delete_category(category_id):
    cat = db.session.get(Category, category_id)
    if not cat:
        return jsonify({"error": "Category not found."}), 404
    if cat.products.count() > 0:
        return jsonify({"error": "Cannot delete category with assigned products."}), 400
    db.session.delete(cat)
    db.session.commit()
    return jsonify({"message": "Category deleted."}), 200


# ---------------- ORDERS ----------------

@admin_api_bp.route("/orders", methods=["GET"])
@login_required
@admin_required
def admin_list_orders():
    status = (request.args.get("status") or "").strip().lower()
    q = (request.args.get("q") or "").strip()
    page = max(1, request.args.get("page", default=1, type=int))
    per_page = min(50, max(1, request.args.get("per_page", default=20, type=int)))

    query = Order.query
    if status:
        query = query.filter(Order.order_status == status)
    if q:
        pattern = f"%{q}%"
        query = query.filter(
            (Order.order_number.ilike(pattern))
            | (Order.full_name.ilike(pattern))
            | (Order.email.ilike(pattern))
            | (Order.phone.ilike(pattern))
        )

    pagination = query.order_by(Order.created_at.desc()).paginate(page=page, per_page=per_page, error_out=False)
    serialized_orders = []
    for o in pagination.items:
        od = o.to_dict()
        item_pids = [it.product_id for it in o.items if it.product_id]
        matched_revs = []
        if item_pids:
            matched_revs = (
                ProductReview.query.filter(
                    ProductReview.product_id.in_(item_pids),
                    (ProductReview.order_id == o.id) | (db.func.lower(ProductReview.reviewer_email) == (o.email or "").lower()),
                )
                .order_by(ProductReview.created_at.desc())
                .all()
            )
        od["customer_reviews"] = [r.to_dict(include_email=True) for r in matched_revs]
        serialized_orders.append(od)

    return jsonify(
        {
            "orders": serialized_orders,
            "statuses": [{"key": k, "label": v} for k, v in ORDER_STATUS_LABELS.items()],
            "pagination": {"page": pagination.page, "pages": pagination.pages, "total": pagination.total},
        }
    ), 200


@admin_api_bp.route("/products/<int:product_id>/reviews", methods=["GET"])
@login_required
@admin_required
def admin_product_reviews(product_id):
    product = db.session.get(Product, product_id)
    if not product:
        return jsonify({"error": "Product not found."}), 404
    revs = ProductReview.query.filter_by(product_id=product.id).order_by(ProductReview.created_at.desc()).all()
    return jsonify(
        {
            "product": product.to_dict(include_cost=True),
            "reviews": [r.to_dict(include_email=True) for r in revs],
        }
    ), 200


@admin_api_bp.route("/reviews", methods=["GET"])
@login_required
@admin_required
def admin_list_all_reviews():
    q = (request.args.get("q") or "").strip()
    query = ProductReview.query
    if q:
        pattern = f"%{q}%"
        query = query.filter(
            (ProductReview.reviewer_name.ilike(pattern))
            | (ProductReview.reviewer_email.ilike(pattern))
            | (ProductReview.comment.ilike(pattern))
        )
    revs = query.order_by(ProductReview.created_at.desc()).limit(100).all()
    return jsonify({"reviews": [r.to_dict(include_email=True) for r in revs]}), 200


@admin_api_bp.route("/reviews/<int:review_id>", methods=["PUT"])
@login_required
@admin_required
def admin_update_review(review_id):
    rev = db.session.get(ProductReview, review_id)
    if not rev:
        return jsonify({"error": "Review not found."}), 404
    data = request.get_json(silent=True) or {}
    if "is_approved" in data:
        rev.is_approved = bool(data["is_approved"])
    if "admin_reply" in data:
        rev.admin_reply = (data["admin_reply"] or "").strip() or None
    log_audit("review_moderated", "product_review", rev.id, f"Approved={rev.is_approved}", user_id=current_user.id)
    db.session.commit()
    return jsonify({"message": "Review updated.", "review": rev.to_dict(include_email=True)}), 200


@admin_api_bp.route("/reviews/<int:review_id>", methods=["DELETE"])
@login_required
@admin_required
def admin_delete_review(review_id):
    rev = db.session.get(ProductReview, review_id)
    if not rev:
        return jsonify({"error": "Review not found."}), 404
    db.session.delete(rev)
    db.session.commit()
    return jsonify({"message": "Review deleted."}), 200


@admin_api_bp.route("/orders/<int:order_id>", methods=["GET"])
@login_required
@admin_required
def admin_get_order_detail(order_id):
    order = db.session.get(Order, order_id)
    if not order:
        return jsonify({"error": "Order not found."}), 404
    data = order.to_dict(include_details=True)
    linked_custom = None
    if order.custom_order_ref:
        co = CustomOrder.query.filter_by(reference_number=order.custom_order_ref).first()
        if co:
            linked_custom = co.to_dict()
    data["linked_custom_order"] = linked_custom
    return jsonify({"order": data}), 200


@admin_api_bp.route("/orders/<int:order_id>/status", methods=["PUT"])
@login_required
@admin_required
def admin_update_order_status(order_id):
    order = db.session.get(Order, order_id)
    if not order:
        return jsonify({"error": "Order not found."}), 404
    data = request.get_json(silent=True) or {}
    new_status = data.get("order_status") or data.get("status")
    payment_status = data.get("payment_status")
    note = data.get("note")
    try:
        updated = update_order_status(
            order,
            new_status=new_status,
            payment_status=payment_status,
            admin_user_id=current_user.id,
            note=note,
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    return jsonify({"message": "Order status updated & customer notifications queued.", "order": updated.to_dict(include_details=True)}), 200


@admin_api_bp.route("/orders/<int:order_id>/notifications/retry", methods=["POST"])
@login_required
@admin_required
def admin_retry_order_notifications(order_id):
    order = db.session.get(Order, order_id)
    if not order:
        return jsonify({"error": "Order not found."}), 404
    result = retry_failed_notifications_for_order(order)
    return jsonify({"message": f"Retried {result['retried_count']} notification(s).", **result, "order": order.to_dict(include_details=True)}), 200


@admin_api_bp.route("/notifications/<int:notification_id>/retry", methods=["POST"])
@login_required
@admin_required
def admin_retry_single_notification(notification_id):
    notif = db.session.get(OrderNotification, notification_id)
    if not notif:
        return jsonify({"error": "Notification record not found."}), 404
    try:
        updated = retry_single_notification(notif)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"message": f"Notification retry finished ({updated.status}).", "notification": updated.to_dict()}), 200


# ---------------- CUSTOMERS ----------------

@admin_api_bp.route("/customers", methods=["GET"])
@login_required
@admin_required
def admin_list_customers():
    q = (request.args.get("q") or "").strip()
    customer_role = Role.query.filter_by(name="customer").first()
    query = User.query.filter_by(role_id=customer_role.id) if customer_role else User.query
    if q:
        pattern = f"%{q}%"
        query = query.filter((User.full_name.ilike(pattern)) | (User.email.ilike(pattern)) | (User.phone.ilike(pattern)))
    users = query.order_by(User.created_at.desc()).all()
    return jsonify({"customers": [u.to_dict(include_stats=True) for u in users]}), 200


@admin_api_bp.route("/customers/<int:user_id>", methods=["GET"])
@login_required
@admin_required
def admin_get_customer_detail(user_id):
    user = db.session.get(User, user_id)
    if not user or user.is_admin:
        return jsonify({"error": "Customer not found."}), 404
    customer_data = user.to_dict(include_stats=True)
    customer_data["addresses"] = [
        a.to_dict() for a in user.addresses.order_by(Address.is_default.desc(), Address.id.desc()).all()
    ]
    orders = user.orders.order_by(Order.created_at.desc()).all()
    customer_data["orders"] = [o.to_dict(include_details=True) for o in orders]
    customer_data["notifications"] = [
        n.to_dict() for n in user.customer_notifications.order_by(CustomerNotification.created_at.desc()).limit(30).all()
    ]
    return jsonify({"customer": customer_data}), 200


@admin_api_bp.route("/customers/announce", methods=["POST"])
@login_required
@admin_required
def admin_broadcast_announcement():
    data = request.get_json(silent=True) or {}
    title = (data.get("title") or "").strip()
    message = (data.get("message") or "").strip()
    if len(title) < 3 or len(message) < 5:
        return jsonify({"error": "Announcement title and message are required."}), 400
    customer_role = Role.query.filter_by(name="customer").first()
    users = User.query.filter_by(role_id=customer_role.id, is_active=True).all() if customer_role else []
    for u in users:
        db.session.add(
            CustomerNotification(
                user_id=u.id,
                notification_type="announcement",
                title=title[:180],
                message=message,
                action_url="/shop",
            )
        )
    log_audit("customer_announcement_sent", "notification", len(users), title, user_id=current_user.id)
    db.session.commit()
    return jsonify({"message": f"Announcement sent to {len(users)} customer account(s)."}), 201


@admin_api_bp.route("/customers/<int:user_id>/toggle-active", methods=["PUT"])
@login_required
@admin_required
def admin_toggle_customer(user_id):
    user = db.session.get(User, user_id)
    if not user or user.is_admin:
        return jsonify({"error": "Customer not found."}), 404
    user.is_active = not user.is_active
    db.session.commit()
    return jsonify({"message": "Customer status updated.", "customer": user.to_dict(include_stats=True)}), 200


# ---------------- INVENTORY ----------------

@admin_api_bp.route("/inventory", methods=["GET"])
@login_required
@admin_required
def admin_inventory():
    variants = ProductVariant.query.join(Product).order_by(ProductVariant.stock_quantity.asc(), Product.name.asc()).all()
    items = []
    for v in variants:
        d = v.to_dict()
        d["product_name"] = v.product.name if v.product else ""
        d["product_status"] = v.product.status if v.product else ""
        d["category_name"] = v.product.category.name if v.product and v.product.category else ""
        items.append(d)

    transactions = [
        t.to_dict()
        for t in InventoryTransaction.query.order_by(InventoryTransaction.created_at.desc()).limit(50).all()
    ]
    return jsonify({"variants": items, "transactions": transactions}), 200


@admin_api_bp.route("/inventory/adjust", methods=["POST"])
@login_required
@admin_required
def admin_adjust_inventory():
    data = request.get_json(silent=True) or {}
    try:
        vid = _parse_int(data.get("variant_id"), "variant_id")
        quantity_change = _parse_int(data.get("quantity_change"), "quantity_change", 0)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    change_type = (data.get("change_type") or ("restock" if quantity_change > 0 else "adjustment")).strip()
    note = (data.get("note") or "Manual inventory adjustment").strip()

    if not vid or quantity_change == 0:
        return jsonify({"error": "variant_id and non-zero quantity_change are required."}), 400

    try:
        variant = adjust_variant_stock(
            variant_id=vid,
            quantity_change=quantity_change,
            change_type=change_type,
            reference_note=note,
            user_id=current_user.id,
        )
        db.session.commit()
    except ValueError as exc:
        db.session.rollback()
        return jsonify({"error": str(exc)}), 400

    _enqueue_and_process("product", variant.product_id)
    return jsonify({"message": "Inventory updated.", "variant": variant.to_dict()}), 200


# ---------------- COUPONS ----------------

@admin_api_bp.route("/coupons", methods=["GET"])
@login_required
@admin_required
def admin_list_coupons():
    coupons = Coupon.query.order_by(Coupon.created_at.desc()).all()
    return jsonify({"coupons": [c.to_dict() for c in coupons]}), 200


@admin_api_bp.route("/coupons", methods=["POST"])
@login_required
@admin_required
def admin_create_coupon():
    data = request.get_json(silent=True) or {}
    code = (data.get("code") or "").strip().upper()
    discount_type = (data.get("discount_type") or "percent").strip().lower()
    try:
        discount_value = _parse_decimal(data.get("discount_value"), "discount_value", Decimal("0"))
        min_order_amount = _parse_decimal(data.get("min_order_amount"), "min_order_amount", Decimal("0"))
        max_discount_amount = _parse_decimal(data.get("max_discount_amount"), "max_discount_amount", None)
        usage_limit = _parse_int(data.get("usage_limit"), "usage_limit", None)
        valid_until = _parse_date(data.get("valid_until"), "valid_until")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    if not code or discount_value <= 0 or discount_type not in ("percent", "flat"):
        return jsonify({"error": "Valid coupon code, type (percent/flat), and value (>0) are required."}), 400
    if Coupon.query.filter_by(code=code).first():
        return jsonify({"error": f"Coupon code '{code}' already exists."}), 409

    coupon = Coupon(
        code=code,
        description=(data.get("description") or "").strip() or None,
        discount_type=discount_type,
        discount_value=discount_value,
        min_order_amount=min_order_amount,
        max_discount_amount=max_discount_amount,
        usage_limit=usage_limit,
        valid_until=valid_until,
        is_active=bool(data.get("is_active", True)),
    )
    db.session.add(coupon)
    db.session.commit()
    return jsonify({"message": "Coupon created.", "coupon": coupon.to_dict()}), 201


@admin_api_bp.route("/coupons/<int:coupon_id>", methods=["PUT"])
@login_required
@admin_required
def admin_update_coupon(coupon_id):
    coupon = db.session.get(Coupon, coupon_id)
    if not coupon:
        return jsonify({"error": "Coupon not found."}), 404
    data = request.get_json(silent=True) or {}
    if "description" in data:
        coupon.description = data["description"]
    try:
        if "discount_value" in data:
            coupon.discount_value = _parse_decimal(data["discount_value"], "discount_value")
        if "min_order_amount" in data:
            coupon.min_order_amount = _parse_decimal(data["min_order_amount"], "min_order_amount")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if "is_active" in data:
        coupon.is_active = bool(data["is_active"])
    db.session.commit()
    return jsonify({"message": "Coupon updated.", "coupon": coupon.to_dict()}), 200


@admin_api_bp.route("/coupons/<int:coupon_id>", methods=["DELETE"])
@login_required
@admin_required
def admin_delete_coupon(coupon_id):
    coupon = db.session.get(Coupon, coupon_id)
    if not coupon:
        return jsonify({"error": "Coupon not found."}), 404
    db.session.delete(coupon)
    db.session.commit()
    return jsonify({"message": "Coupon deleted."}), 200


# ---------------- EXPENSES ----------------

@admin_api_bp.route("/expenses", methods=["GET"])
@login_required
@admin_required
def admin_list_expenses():
    category = (request.args.get("category") or "").strip()
    start_str = request.args.get("start_date")
    end_str = request.args.get("end_date")

    query = Expense.query
    if category:
        query = query.filter_by(category=category)
    try:
        if start_str:
            query = query.filter(Expense.expense_date >= _parse_date(start_str, "start_date").date())
        if end_str:
            query = query.filter(Expense.expense_date <= _parse_date(end_str, "end_date").date())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    expenses = query.order_by(Expense.expense_date.desc(), Expense.id.desc()).all()
    total = float(sum((e.amount for e in expenses), Decimal("0.00")))
    return jsonify(
        {
            "expenses": [e.to_dict() for e in expenses],
            "total": total,
            "categories": EXPENSE_CATEGORIES,
        }
    ), 200


@admin_api_bp.route("/expenses", methods=["POST"])
@login_required
@admin_required
def admin_create_expense():
    data = request.get_json(silent=True) or {}
    category = (data.get("category") or "").strip()
    description = (data.get("description") or "").strip()
    date_str = (data.get("expense_date") or "").strip()
    try:
        amount = _parse_decimal(data.get("amount"), "amount", Decimal("0"))
        expense_date = _parse_date(date_str, "expense_date").date() if date_str else date.today()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    if not category or not description or amount <= 0:
        return jsonify({"error": "Expense category, description, and amount (> 0) are required."}), 400

    expense_code = f"EXP-{expense_date.strftime('%Y%m%d')}-{uuid.uuid4().hex[:5].upper()}"
    expense = Expense(
        expense_code=expense_code,
        expense_date=expense_date,
        category=category,
        description=description,
        vendor=(data.get("vendor") or "").strip() or None,
        amount=amount,
        payment_method=(data.get("payment_method") or "Bank Transfer").strip(),
        notes=(data.get("notes") or "").strip() or None,
        created_by=current_user.id,
    )
    db.session.add(expense)
    log_audit("expense_created", "expense", expense_code, f"₹{amount} - {category}")
    db.session.commit()
    _enqueue_and_process("expense", expense.id)

    return jsonify({"message": "Expense recorded.", "expense": expense.to_dict()}), 201


@admin_api_bp.route("/expenses/<int:expense_id>", methods=["PUT"])
@login_required
@admin_required
def admin_update_expense(expense_id):
    expense = db.session.get(Expense, expense_id)
    if not expense:
        return jsonify({"error": "Expense not found."}), 404
    data = request.get_json(silent=True) or {}
    if "category" in data and data["category"]:
        expense.category = data["category"].strip()
    if "description" in data and data["description"]:
        expense.description = data["description"].strip()
    if "vendor" in data:
        expense.vendor = (data["vendor"] or "").strip() or None
    try:
        if "amount" in data and data["amount"] not in (None, ""):
            expense.amount = _parse_decimal(data["amount"], "amount")
        if "expense_date" in data and data["expense_date"]:
            expense.expense_date = _parse_date(data["expense_date"], "expense_date").date()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if "payment_method" in data and data["payment_method"]:
        expense.payment_method = data["payment_method"].strip()
    if "notes" in data:
        expense.notes = (data["notes"] or "").strip() or None

    db.session.commit()
    _enqueue_and_process("expense", expense.id)
    return jsonify({"message": "Expense updated.", "expense": expense.to_dict()}), 200


@admin_api_bp.route("/expenses/<int:expense_id>", methods=["DELETE"])
@login_required
@admin_required
def admin_delete_expense(expense_id):
    expense = db.session.get(Expense, expense_id)
    if not expense:
        return jsonify({"error": "Expense not found."}), 404
    code = expense.expense_code
    db.session.delete(expense)
    log_audit("expense_deleted", "expense", code, "Deleted expense")
    db.session.commit()
    _enqueue_and_process("expense", expense_id, payload={"expense_code": code})
    return jsonify({"message": "Expense deleted."}), 200


# ---------------- PAYMENTS & MESSAGES ----------------

@admin_api_bp.route("/payments", methods=["GET"])
@login_required
@admin_required
def admin_list_payments():
    status = (request.args.get("status") or "").strip().lower()
    method = (request.args.get("method") or "").strip().upper()
    q = (request.args.get("q") or "").strip()
    query = Payment.query.join(Order)
    if status:
        query = query.filter(Payment.status == status)
    if method:
        query = query.filter(Payment.payment_method == method)
    if q:
        pat = f"%{q}%"
        query = query.filter(
            (Payment.transaction_id.ilike(pat))
            | (Payment.razorpay_payment_id.ilike(pat))
            | (Payment.razorpay_order_id.ilike(pat))
            | (Order.order_number.ilike(pat))
            | (Order.email.ilike(pat))
        )
    payments = query.order_by(Payment.created_at.desc()).limit(200).all()
    items = []
    for p in payments:
        d = p.to_dict()
        if p.order:
            d["customer_name"] = p.order.full_name
            d["customer_email"] = p.order.email
            d["order_status"] = p.order.order_status
        items.append(d)
    return jsonify({"payments": items}), 200


@admin_api_bp.route("/payments/<int:payment_id>", methods=["PUT"])
@login_required
@admin_required
def admin_update_payment(payment_id):
    payment = db.session.get(Payment, payment_id)
    if not payment:
        return jsonify({"error": "Payment record not found."}), 404
    data = request.get_json(silent=True) or {}
    new_status = (data.get("status") or "").strip().lower()
    if new_status not in ("created", "pending", "paid", "failed", "refunded"):
        return jsonify({"error": "Invalid payment status."}), 400

    order = payment.order
    if order:
        target_order_status = order.order_status
        if new_status == "paid" and order.order_status == "pending":
            target_order_status = "confirmed"
        elif new_status == "refunded":
            target_order_status = "refunded"
        update_order_status(
            order,
            new_status=target_order_status,
            payment_status=new_status,
            admin_user_id=current_user.id,
            note=data.get("note") or f"Payment {payment.transaction_id} marked {new_status} by admin",
        )
    else:
        payment.status = new_status
        if new_status == "paid":
            payment.paid_at = payment.paid_at or utcnow()
        elif new_status == "refunded":
            payment.refunded_at = payment.refunded_at or utcnow()
        db.session.commit()

    return jsonify({"message": f"Payment updated to {new_status.upper()}.", "payment": payment.to_dict()}), 200


# ---------------- SHIPROCKET SHIPPING & TRACKING ----------------

@admin_api_bp.route("/shipments", methods=["GET"])
@login_required
@admin_required
def admin_list_shipments():
    shipments = Shipment.query.order_by(Shipment.created_at.desc()).limit(150).all()
    unshipped_orders = (
        Order.query.filter(Order.order_status.notin_(["cancelled", "refunded", "delivered"]))
        .order_by(Order.created_at.desc())
        .limit(50)
        .all()
    )
    ready_orders = [o.to_dict() for o in unshipped_orders if not any(not s.is_return and s.shipment_status != "cancelled" for s in o.shipments)]
    return jsonify(
        {
            "shiprocket": get_shiprocket_status(),
            "shipments": [s.to_dict() for s in shipments],
            "unshipped_orders": ready_orders,
        }
    ), 200


@admin_api_bp.route("/orders/<int:order_id>/shipment", methods=["POST"])
@login_required
@admin_required
def admin_create_shipment(order_id):
    order = db.session.get(Order, order_id)
    if not order:
        return jsonify({"error": "Order not found."}), 404
    try:
        shipment = create_shiprocket_shipment(order, admin_user_id=current_user.id)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 503
    return jsonify({"message": "Shiprocket shipment created.", "shipment": shipment.to_dict()}), 201


@admin_api_bp.route("/shipments/<int:shipment_id>/awb", methods=["POST"])
@login_required
@admin_required
def admin_generate_awb(shipment_id):
    shipment = db.session.get(Shipment, shipment_id)
    if not shipment:
        return jsonify({"error": "Shipment not found."}), 404
    data = request.get_json(silent=True) or {}
    try:
        courier_id = _parse_int(data.get("courier_id"), "courier_id")
        updated = generate_shiprocket_awb(shipment, courier_id=courier_id, admin_user_id=current_user.id)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 503
    return jsonify({"message": f"AWB assigned: {updated.awb_code}.", "shipment": updated.to_dict()}), 200


@admin_api_bp.route("/shipments/<int:shipment_id>/label", methods=["POST"])
@login_required
@admin_required
def admin_generate_label(shipment_id):
    shipment = db.session.get(Shipment, shipment_id)
    if not shipment:
        return jsonify({"error": "Shipment not found."}), 404
    try:
        updated = generate_shiprocket_label(shipment, admin_user_id=current_user.id)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 503
    return jsonify({"message": "Shipping label generated.", "shipment": updated.to_dict()}), 200


@admin_api_bp.route("/shipments/<int:shipment_id>/track", methods=["POST"])
@login_required
@admin_required
def admin_sync_tracking(shipment_id):
    shipment = db.session.get(Shipment, shipment_id)
    if not shipment:
        return jsonify({"error": "Shipment not found."}), 404
    try:
        updated = sync_shiprocket_tracking(shipment, admin_user_id=current_user.id)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 503
    return jsonify({"message": f"Tracking synced ({updated.shipment_status}).", "shipment": updated.to_dict()}), 200


@admin_api_bp.route("/shipments/<int:shipment_id>/cancel", methods=["POST"])
@login_required
@admin_required
def admin_cancel_shipment(shipment_id):
    shipment = db.session.get(Shipment, shipment_id)
    if not shipment:
        return jsonify({"error": "Shipment not found."}), 404
    try:
        updated = cancel_shiprocket_shipment(shipment, admin_user_id=current_user.id)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 503
    return jsonify({"message": "Shipment cancelled in Shiprocket.", "shipment": updated.to_dict()}), 200


@admin_api_bp.route("/orders/<int:order_id>/return", methods=["POST"])
@login_required
@admin_required
def admin_create_return(order_id):
    order = db.session.get(Order, order_id)
    if not order:
        return jsonify({"error": "Order not found."}), 404
    data = request.get_json(silent=True) or {}
    reason = (data.get("reason") or "Customer requested return").strip()
    try:
        ret_ship = create_shiprocket_return(order, reason=reason, admin_user_id=current_user.id)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 503
    return jsonify({"message": "Return shipment initiated.", "shipment": ret_ship.to_dict()}), 201


@admin_api_bp.route("/messages", methods=["GET"])
@login_required
@admin_required
def admin_list_messages():
    msgs = ContactMessage.query.order_by(ContactMessage.created_at.desc()).all()
    return jsonify({"messages": [m.to_dict() for m in msgs]}), 200


# ---------------- GOOGLE SHEETS INTEGRATION ----------------

@admin_api_bp.route("/sheets/status", methods=["GET"])
@login_required
@admin_required
def admin_sheets_status():
    return jsonify({"sheets": get_sync_status_summary()}), 200


@admin_api_bp.route("/sheets/test", methods=["POST"])
@login_required
@admin_required
def admin_sheets_test():
    result = test_connection()
    return jsonify(result), (200 if result.get("connected") else 400)


@admin_api_bp.route("/sheets/sync", methods=["POST"])
@login_required
@admin_required
def admin_sheets_manual_sync():
    try:
        counts = full_manual_sync()
        return jsonify({"message": "Full Google Sheets sync completed.", "counts": counts, "sheets": get_sync_status_summary()}), 200
    except RuntimeError as exc:
        return jsonify({"error": str(exc), "sheets": get_sync_status_summary()}), 400
    except Exception as exc:
        return jsonify({"error": f"Sync failed: {exc}", "sheets": get_sync_status_summary()}), 500


@admin_api_bp.route("/sheets/retry", methods=["POST"])
@admin_api_bp.route("/sheets/recover", methods=["POST"])
@login_required
@admin_required
def admin_sheets_retry():
    result = retry_failed_sync_tasks()
    return jsonify({"message": "Pending & failed sync queue processed.", "result": result, "sheets": get_sync_status_summary()}), 200


@admin_api_bp.route("/sheets/config", methods=["POST"])
@login_required
@admin_required
def admin_sheets_config():
    data = request.get_json(silent=True) or {}
    updates = {
        "google_spreadsheet_id": (data.get("spreadsheet_id") or "").strip(),
        "google_service_account_file": (data.get("service_account_file") or "").strip(),
        "google_sync_enabled": "true" if data.get("enabled", True) else "false",
    }
    for k, v in updates.items():
        if k == "google_service_account_file" and not v:
            continue
        row = BusinessSetting.query.filter_by(setting_key=k).first()
        if row:
            row.setting_value = v
        else:
            db.session.add(BusinessSetting(setting_key=k, setting_value=v))
    db.session.commit()
    return jsonify({"message": "Google Sheets settings saved.", "sheets": get_sync_status_summary()}), 200


# ---------------- EXCEL EXPORT CENTER ----------------

@admin_api_bp.route("/exports/<string:report_type>", methods=["GET"])
@login_required
@admin_required
def admin_export_excel(report_type):
    start_date = request.args.get("start_date") or None
    end_date = request.args.get("end_date") or None
    try:
        stream, filename = generate_excel_report(report_type, start_date=start_date, end_date=end_date)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    return send_file(
        stream,
        as_attachment=True,
        download_name=filename,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


# ---------------- WEBSITE SETTINGS ----------------

@admin_api_bp.route("/settings", methods=["GET"])
@login_required
@admin_required
def admin_get_settings():
    rows = BusinessSetting.query.order_by(BusinessSetting.setting_key.asc()).all()
    # Mask sensitive paths partially if needed, never return secret keys
    return jsonify({"settings": {r.setting_key: r.setting_value for r in rows}}), 200


@admin_api_bp.route("/settings", methods=["PUT"])
@login_required
@admin_required
def admin_update_settings():
    data = request.get_json(silent=True) or {}
    allowed_keys = {
        "brand_name",
        "tagline",
        "announcement_text",
        "support_email",
        "support_phone",
        "instagram_url",
        "shipping_fee",
        "free_shipping_threshold",
        "low_stock_threshold",
        "razorpay_payment_link",
        "estimated_delivery_timeframe",
    }
    for k, v in data.items():
        if k not in allowed_keys:
            continue
        row = BusinessSetting.query.filter_by(setting_key=k).first()
        if row:
            row.setting_value = str(v)
        else:
            db.session.add(BusinessSetting(setting_key=k, setting_value=str(v)))
    db.session.commit()
    return jsonify({"message": "Website settings updated."}), 200


# ---------------- CUSTOM & BULK ORDER MANAGEMENT ----------------

@admin_api_bp.route("/custom-orders", methods=["GET"])
@login_required
@admin_required
def admin_list_custom_orders():
    status = (request.args.get("status") or "").strip()
    q = (request.args.get("q") or "").strip()
    query = CustomOrder.query
    if status:
        query = query.filter(CustomOrder.status == status)
    if q:
        pattern = f"%{q}%"
        query = query.filter(
            (CustomOrder.reference_number.ilike(pattern))
            | (CustomOrder.customer_name.ilike(pattern))
            | (CustomOrder.customer_email.ilike(pattern))
            | (CustomOrder.tshirt_color.ilike(pattern))
        )
    items = query.order_by(CustomOrder.created_at.desc()).all()
    return jsonify(
        {
            "custom_orders": [c.to_dict() for c in items],
            "statuses": ENQUIRY_STATUSES,
            "new_count": CustomOrder.query.filter(CustomOrder.status.in_(["Pending", "New"])).count(),
        }
    ), 200


@admin_api_bp.route("/custom-orders/<int:order_id>", methods=["PUT"])
@login_required
@admin_required
def admin_update_custom_order(order_id):
    order = db.session.get(CustomOrder, order_id)
    if not order:
        return jsonify({"error": "Custom order request not found."}), 404

    data = request.get_json(silent=True) or {}
    if "status" in data and data["status"]:
        st = data["status"].strip()
        if st not in ENQUIRY_STATUSES:
            return jsonify({"error": f"Invalid status '{st}'."}), 400
        order.status = st
        if st != "New":
            order.is_admin_notified = False
    if "estimated_quotation" in data:
        try:
            order.estimated_quotation = _parse_decimal(data["estimated_quotation"], "estimated_quotation", None)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
    if "quotation_notes" in data:
        order.quotation_notes = (data["quotation_notes"] or "").strip() or None
    if "internal_notes" in data:
        order.internal_notes = (data["internal_notes"] or "").strip() or None

    log_audit("custom_order_updated", "custom_order", order.reference_number, f"Status: {order.status}")
    db.session.commit()
    return jsonify({"message": "Custom order updated.", "custom_order": order.to_dict()}), 200


@admin_api_bp.route("/bulk-orders", methods=["GET"])
@login_required
@admin_required
def admin_list_bulk_orders():
    status = (request.args.get("status") or "").strip()
    q = (request.args.get("q") or "").strip()
    query = BulkOrderEnquiry.query
    if status:
        query = query.filter(BulkOrderEnquiry.status == status)
    if q:
        pattern = f"%{q}%"
        query = query.filter(
            (BulkOrderEnquiry.reference_number.ilike(pattern))
            | (BulkOrderEnquiry.contact_name.ilike(pattern))
            | (BulkOrderEnquiry.organization_name.ilike(pattern))
            | (BulkOrderEnquiry.email.ilike(pattern))
        )
    items = query.order_by(BulkOrderEnquiry.created_at.desc()).all()
    return jsonify(
        {
            "bulk_orders": [b.to_dict() for b in items],
            "statuses": ENQUIRY_STATUSES,
            "new_count": BulkOrderEnquiry.query.filter_by(status="New").count(),
        }
    ), 200


@admin_api_bp.route("/bulk-orders/<int:enquiry_id>", methods=["PUT"])
@login_required
@admin_required
def admin_update_bulk_order(enquiry_id):
    enquiry = db.session.get(BulkOrderEnquiry, enquiry_id)
    if not enquiry:
        return jsonify({"error": "Bulk order enquiry not found."}), 404

    data = request.get_json(silent=True) or {}
    if "status" in data and data["status"]:
        st = data["status"].strip()
        if st not in ENQUIRY_STATUSES:
            return jsonify({"error": f"Invalid status '{st}'."}), 400
        enquiry.status = st
        if st != "New":
            enquiry.is_admin_notified = False
    if "estimated_quotation" in data:
        try:
            enquiry.estimated_quotation = _parse_decimal(data["estimated_quotation"], "estimated_quotation", None)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
    if "quotation_notes" in data:
        enquiry.quotation_notes = (data["quotation_notes"] or "").strip() or None
    if "internal_notes" in data:
        enquiry.internal_notes = (data["internal_notes"] or "").strip() or None

    log_audit("bulk_enquiry_updated", "bulk_order_enquiry", enquiry.reference_number, f"Status: {enquiry.status}")
    db.session.commit()
    return jsonify({"message": "Bulk enquiry updated.", "bulk_enquiry": enquiry.to_dict()}), 200


@admin_api_bp.route("/designs/<int:design_id>/download", methods=["GET"])
@login_required
@admin_required
def admin_download_design(design_id):
    design = db.session.get(UploadedDesign, design_id)
    if not design:
        return jsonify({"error": "Design file record not found."}), 404
    import os
    if not os.path.isfile(design.file_path):
        return jsonify({"error": "Design file missing from storage."}), 404
    return send_file(
        design.file_path,
        as_attachment=True,
        download_name=design.original_filename,
    )
