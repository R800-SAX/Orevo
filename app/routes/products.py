from flask import Blueprint, request, jsonify, current_app
from flask_login import current_user
from sqlalchemy import or_
from app.extensions import db, csrf
from app.models import Product, Category, ProductVariant, ProductReview, Order, OrderItem
from app.services.shipping_service import check_product_delivery_availability, process_shiprocket_webhook
from app.utils.security import is_valid_email, rate_limit, log_audit

products_bp = Blueprint("products", __name__, url_prefix="/api")


def _apply_product_filters(query):
    category_slug = (request.args.get("category") or "").strip()
    size = (request.args.get("size") or "").strip().upper()
    min_price = request.args.get("min_price", type=float)
    max_price = request.args.get("max_price", type=float)
    q = (request.args.get("q") or "").strip()
    featured = request.args.get("featured")
    bestseller = request.args.get("bestseller")
    new_arrival = request.args.get("new_arrival")

    if category_slug:
        query = query.join(Category).filter(
            or_(Category.slug == category_slug, Category.name.ilike(category_slug))
        )

    if size:
        query = query.join(ProductVariant).filter(
            ProductVariant.size == size, ProductVariant.stock_quantity > 0
        )

    if min_price is not None:
        query = query.filter(Product.selling_price >= min_price)
    if max_price is not None:
        query = query.filter(Product.selling_price <= max_price)

    if q:
        pattern = f"%{q}%"
        query = query.filter(
            or_(
                Product.name.ilike(pattern),
                Product.description.ilike(pattern),
                Product.sku.ilike(pattern),
                Product.fabric_details.ilike(pattern),
            )
        )

    if featured in ("1", "true", "True"):
        query = query.filter(Product.is_featured.is_(True))
    if bestseller in ("1", "true", "True"):
        query = query.filter(Product.is_bestseller.is_(True))
    if new_arrival in ("1", "true", "True"):
        query = query.filter(Product.is_new_arrival.is_(True))

    sort = (request.args.get("sort") or "newest").strip().lower()
    if sort == "price_asc":
        query = query.order_by(Product.selling_price.asc())
    elif sort == "price_desc":
        query = query.order_by(Product.selling_price.desc())
    elif sort == "bestselling":
        query = query.order_by(Product.is_bestseller.desc(), Product.created_at.desc())
    else:
        query = query.order_by(Product.created_at.desc())

    return query


@products_bp.route("/products", methods=["GET"])
def list_products():
    page = max(1, request.args.get("page", default=1, type=int))
    per_page = min(48, max(1, request.args.get("per_page", default=12, type=int)))

    query = Product.query.filter(Product.status == "active")
    query = _apply_product_filters(query)
    pagination = query.distinct().paginate(page=page, per_page=per_page, error_out=False)

    return jsonify(
        {
            "products": [p.to_dict() for p in pagination.items],
            "pagination": {
                "page": pagination.page,
                "per_page": pagination.per_page,
                "total": pagination.total,
                "pages": pagination.pages,
                "has_next": pagination.has_next,
                "has_prev": pagination.has_prev,
            },
        }
    ), 200


@products_bp.route("/products/search", methods=["GET"])
def search_products():
    q = (request.args.get("q") or "").strip()
    page = max(1, request.args.get("page", default=1, type=int))
    per_page = min(48, max(1, request.args.get("per_page", default=12, type=int)))

    query = Product.query.filter(Product.status == "active")
    if q:
        pattern = f"%{q}%"
        query = query.outerjoin(Category).filter(
            or_(
                Product.name.ilike(pattern),
                Product.description.ilike(pattern),
                Product.sku.ilike(pattern),
                Product.fabric_details.ilike(pattern),
                Category.name.ilike(pattern),
            )
        )
    query = query.order_by(Product.is_bestseller.desc(), Product.created_at.desc())
    pagination = query.distinct().paginate(page=page, per_page=per_page, error_out=False)

    return jsonify(
        {
            "query": q,
            "products": [p.to_dict() for p in pagination.items],
            "total": pagination.total,
            "page": pagination.page,
            "pages": pagination.pages,
        }
    ), 200


@products_bp.route("/products/featured", methods=["GET"])
def featured_products():
    limit = min(20, max(1, request.args.get("limit", default=8, type=int)))
    items = (
        Product.query.filter(Product.status == "active")
        .filter(or_(Product.is_featured.is_(True), Product.is_bestseller.is_(True)))
        .order_by(Product.is_bestseller.desc(), Product.created_at.desc())
        .limit(limit)
        .all()
    )
    return jsonify({"products": [p.to_dict() for p in items]}), 200


@products_bp.route("/products/new-arrivals", methods=["GET"])
def new_arrivals():
    limit = min(20, max(1, request.args.get("limit", default=8, type=int)))
    items = (
        Product.query.filter(Product.status == "active", Product.is_new_arrival.is_(True))
        .order_by(Product.created_at.desc())
        .limit(limit)
        .all()
    )
    if not items:
        items = Product.query.filter(Product.status == "active").order_by(Product.created_at.desc()).limit(limit).all()
    return jsonify({"products": [p.to_dict() for p in items]}), 200


@products_bp.route("/products/<int:product_id>", methods=["GET"])
def get_product(product_id):
    product = Product.query.filter_by(id=product_id, status="active").first()
    if not product:
        return jsonify({"error": "Product not found."}), 404
    return jsonify({"product": product.to_dict()}), 200


@products_bp.route("/products/<int:product_id>/check-delivery", methods=["GET", "POST"])
@rate_limit(max_calls=30, window_seconds=60)
def check_product_delivery(product_id):
    product = Product.query.filter_by(id=product_id, status="active").first()
    if not product:
        return jsonify({"error": "Product not found."}), 404

    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        pin_code = (data.get("pin_code") or request.args.get("pin_code") or "").strip()
    else:
        pin_code = (request.args.get("pin_code") or "").strip()

    try:
        result = check_product_delivery_availability(product, pin_code)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({"error": str(exc), "unavailable": True}), 503

    return jsonify(result), 200


@products_bp.route("/shipping/webhook", methods=["POST"])
@csrf.exempt
def shiprocket_tracking_webhook():
    """Inbound Shiprocket courier tracking webhook."""
    expected_secret = (current_app.config.get("SHIPROCKET_WEBHOOK_SECRET") or "").strip()
    if expected_secret:
        provided = (
            request.headers.get("X-Api-Key")
            or request.headers.get("X-Shiprocket-Token")
            or request.args.get("token")
            or ""
        ).strip()
        if provided != expected_secret:
            return jsonify({"error": "Invalid Shiprocket webhook token."}), 401

    payload = request.get_json(silent=True) or {}
    result = process_shiprocket_webhook(payload)
    return jsonify({"status": "ok", "result": result}), 200


@products_bp.route("/categories", methods=["GET"])
def list_categories():
    cats = Category.query.filter_by(is_active=True).order_by(Category.display_order.asc(), Category.id.asc()).all()
    return jsonify({"categories": [c.to_dict() for c in cats]}), 200


@products_bp.route("/products/<int:product_id>/reviews", methods=["GET"])
def list_product_reviews(product_id):
    product = Product.query.filter_by(id=product_id, status="active").first()
    if not product:
        return jsonify({"error": "Product not found."}), 404
    revs = (
        ProductReview.query.filter_by(product_id=product.id, is_approved=True)
        .order_by(ProductReview.created_at.desc())
        .all()
    )
    return jsonify(
        {
            "reviews": [r.to_dict(include_email=False) for r in revs],
            "review_count": product.review_count,
            "average_rating": product.average_rating,
        }
    ), 200


@products_bp.route("/products/<int:product_id>/reviews", methods=["POST"])
@rate_limit(max_calls=15, window_seconds=60)
def submit_product_review(product_id):
    product = Product.query.filter_by(id=product_id, status="active").first()
    if not product:
        return jsonify({"error": "Product not found."}), 404

    data = request.get_json(silent=True) or {}
    reviewer_name = (
        current_user.full_name
        if current_user.is_authenticated and not data.get("reviewer_name")
        else (data.get("reviewer_name") or "")
    ).strip()
    reviewer_email = (
        current_user.email
        if current_user.is_authenticated and not data.get("reviewer_email")
        else (data.get("reviewer_email") or "")
    ).strip().lower()
    title = (data.get("title") or "").strip()[:180] or None
    comment = (data.get("comment") or "").strip()

    try:
        rating = int(data.get("rating") or 0)
    except (TypeError, ValueError):
        rating = 0

    if rating < 1 or rating > 5:
        return jsonify({"error": "Please select a star rating from 1 to 5."}), 400
    if len(reviewer_name) < 2:
        return jsonify({"error": "Your name is required."}), 400
    if not is_valid_email(reviewer_email):
        return jsonify({"error": "A valid email address is required."}), 400
    if len(comment) < 5:
        return jsonify({"error": "Please write a review comment (at least 5 characters)."}), 400

    # Check if customer has an eligible non-cancelled order containing this product
    verified_order = None
    if current_user.is_authenticated:
        verified_order = (
            Order.query.join(OrderItem)
            .filter(
                Order.user_id == current_user.id,
                Order.order_status.notin_(["cancelled", "refunded"]),
                OrderItem.product_id == product.id,
            )
            .order_by(Order.created_at.desc())
            .first()
        )
    if not verified_order:
        verified_order = (
            Order.query.join(OrderItem)
            .filter(
                db.func.lower(Order.email) == reviewer_email,
                Order.order_status.notin_(["cancelled", "refunded"]),
                OrderItem.product_id == product.id,
            )
            .order_by(Order.created_at.desc())
            .first()
        )

    review = ProductReview(
        product_id=product.id,
        user_id=current_user.id if current_user.is_authenticated else None,
        order_id=verified_order.id if verified_order else None,
        reviewer_name=reviewer_name,
        reviewer_email=reviewer_email,
        rating=rating,
        title=title,
        comment=comment,
        is_verified_purchase=bool(verified_order),
        is_approved=True,
    )
    db.session.add(review)
    log_audit("product_review_added", "product", product.id, f"Rating {rating}/5 by {reviewer_email}")
    db.session.commit()

    return jsonify(
        {
            "message": "Thank you! Your customer review has been published.",
            "review": review.to_dict(include_email=False),
            "review_count": product.review_count,
            "average_rating": product.average_rating,
        }
    ), 201
