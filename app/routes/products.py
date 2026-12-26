from flask import Blueprint, request, jsonify
from sqlalchemy import or_
from app.models import Product, Category, ProductVariant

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


@products_bp.route("/categories", methods=["GET"])
def list_categories():
    cats = Category.query.filter_by(is_active=True).order_by(Category.display_order.asc(), Category.id.asc()).all()
    return jsonify({"categories": [c.to_dict() for c in cats]}), 200
