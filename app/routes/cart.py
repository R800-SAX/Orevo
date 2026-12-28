import uuid
from decimal import Decimal
from flask import Blueprint, request, jsonify, make_response
from flask_login import current_user, login_required
from app.extensions import db
from app.models import Cart, CartItem, Wishlist, WishlistItem, Product, ProductVariant
from app.services.order_service import calculate_shipping, validate_and_calculate_coupon

cart_bp = Blueprint("cart", __name__, url_prefix="/api")


def get_or_create_cart(create_if_missing: bool = True):
    if current_user.is_authenticated:
        cart = Cart.query.filter_by(user_id=current_user.id).first()
        if not cart and create_if_missing:
            cart = Cart(user_id=current_user.id)
            db.session.add(cart)
            db.session.flush()
        return cart, None

    token = request.cookies.get("orevo_cart_token")
    cart = Cart.query.filter_by(session_token=token).first() if token else None
    new_token = None
    if not cart and create_if_missing:
        new_token = token or uuid.uuid4().hex
        cart = Cart(session_token=new_token)
        db.session.add(cart)
        db.session.flush()
    return cart, new_token


def serialize_cart(cart: Cart) -> dict:
    if not cart:
        return {
            "items": [],
            "item_count": 0,
            "subtotal": 0.0,
            "discount_amount": 0.0,
            "shipping_charges": 0.0,
            "total_amount": 0.0,
            "coupon_code": None,
        }

    items = [item.to_dict() for item in cart.items]
    subtotal = sum((Decimal(str(i["line_total"])) for i in items), Decimal("0.00"))
    discount = Decimal("0.00")
    coupon_code = None

    if cart.coupon and subtotal > 0:
        try:
            _, discount = validate_and_calculate_coupon(cart.coupon.code, subtotal)
            coupon_code = cart.coupon.code
        except ValueError:
            cart.coupon_id = None
            db.session.commit()

    shipping = calculate_shipping(subtotal - discount) if subtotal > 0 else Decimal("0.00")
    total = max(Decimal("0.00"), subtotal - discount + shipping)

    return {
        "items": items,
        "item_count": sum(i["quantity"] for i in items),
        "subtotal": float(subtotal),
        "discount_amount": float(discount),
        "shipping_charges": float(shipping),
        "total_amount": float(total),
        "coupon_code": coupon_code,
    }


def _cart_response(payload: dict, status_code: int = 200, new_token: str = None):
    resp = make_response(jsonify(payload), status_code)
    if new_token:
        resp.set_cookie(
            "orevo_cart_token",
            new_token,
            httponly=True,
            samesite="Lax",
            max_age=60 * 60 * 24 * 30,
        )
    return resp


@cart_bp.route("/cart", methods=["GET"])
def get_cart():
    cart, new_token = get_or_create_cart(create_if_missing=False)
    return _cart_response({"cart": serialize_cart(cart)}, 200, new_token)


@cart_bp.route("/cart/add", methods=["POST"])
def add_to_cart():
    data = request.get_json(silent=True) or {}
    product_id = data.get("product_id")
    variant_id = data.get("variant_id")
    size = (data.get("size") or "").strip().upper()
    try:
        quantity = int(data.get("quantity") if data.get("quantity") not in (None, "") else 1)
    except (TypeError, ValueError):
        return jsonify({"error": "Quantity must be a valid integer."}), 400

    if quantity < 1 or quantity > 20:
        return jsonify({"error": "Quantity must be between 1 and 20."}), 400

    if variant_id:
        try:
            vid = int(variant_id)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid variant_id."}), 400
        variant = db.session.get(ProductVariant, vid)
        product = variant.product if variant else None
        if product and product.status != "active":
            product = None
            variant = None
    elif product_id and size:
        try:
            pid = int(product_id)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid product_id."}), 400
        product = Product.query.filter_by(id=pid, status="active").first()
        variant = ProductVariant.query.filter_by(product_id=pid, size=size).first() if product else None
    else:
        return jsonify({"error": "Please select a product and size."}), 400

    if not product or product.status != "active" or not variant:
        return jsonify({"error": "Selected product or size is unavailable."}), 404

    if variant.stock_quantity <= 0:
        return jsonify({"error": f"Size {variant.size} is currently out of stock."}), 400

    cart, new_token = get_or_create_cart(create_if_missing=True)
    existing = CartItem.query.filter_by(cart_id=cart.id, variant_id=variant.id).first()

    selected_color = (data.get("color") or data.get("selected_color") or "").strip() or None
    customization_details = (data.get("customization_details") or "").strip() or None
    custom_design_url = (data.get("custom_design_url") or "").strip() or None
    custom_order_id = data.get("custom_order_id")

    target_qty = (existing.quantity + quantity) if existing else quantity
    if target_qty > variant.stock_quantity:
        return jsonify(
            {
                "error": f"Only {variant.stock_quantity} unit(s) available in size {variant.size}."
            }
        ), 400

    parsed_custom_order_id = None
    if custom_order_id not in (None, ""):
        try:
            parsed_custom_order_id = int(custom_order_id)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid custom_order_id."}), 400

    if existing:
        existing.quantity = target_qty
        if selected_color:
            existing.selected_color = selected_color
        if customization_details:
            existing.customization_details = customization_details
        if custom_design_url:
            existing.custom_design_url = custom_design_url
        if parsed_custom_order_id is not None:
            existing.custom_order_id = parsed_custom_order_id
    else:
        db.session.add(
            CartItem(
                cart_id=cart.id,
                product_id=product.id,
                variant_id=variant.id,
                quantity=quantity,
                selected_color=selected_color,
                customization_details=customization_details,
                custom_design_url=custom_design_url,
                custom_order_id=parsed_custom_order_id,
            )
        )

    db.session.commit()
    return _cart_response(
        {"message": f"{product.name} ({variant.size}) added to bag.", "cart": serialize_cart(cart)},
        200,
        new_token,
    )


@cart_bp.route("/cart/update/<int:item_id>", methods=["PUT"])
def update_cart_item(item_id):
    data = request.get_json(silent=True) or {}
    try:
        quantity = int(data.get("quantity") if data.get("quantity") not in (None, "") else 0)
    except (TypeError, ValueError):
        return jsonify({"error": "Quantity must be a valid integer."}), 400

    cart, _ = get_or_create_cart(create_if_missing=False)
    if not cart:
        return jsonify({"error": "Cart not found."}), 404

    item = CartItem.query.filter_by(id=item_id, cart_id=cart.id).first()
    if not item:
        return jsonify({"error": "Cart item not found."}), 404

    if quantity <= 0:
        db.session.delete(item)
        db.session.commit()
        return jsonify({"message": "Item removed from bag.", "cart": serialize_cart(cart)}), 200

    if quantity > item.variant.stock_quantity:
        return jsonify(
            {"error": f"Only {item.variant.stock_quantity} unit(s) left in size {item.variant.size}."}
        ), 400

    item.quantity = quantity
    db.session.commit()
    return jsonify({"message": "Bag updated.", "cart": serialize_cart(cart)}), 200


@cart_bp.route("/cart/remove/<int:item_id>", methods=["DELETE"])
def remove_cart_item(item_id):
    cart, _ = get_or_create_cart(create_if_missing=False)
    if not cart:
        return jsonify({"error": "Cart not found."}), 404

    item = CartItem.query.filter_by(id=item_id, cart_id=cart.id).first()
    if not item:
        return jsonify({"error": "Cart item not found."}), 404

    db.session.delete(item)
    db.session.commit()
    return jsonify({"message": "Item removed from bag.", "cart": serialize_cart(cart)}), 200


@cart_bp.route("/cart/clear", methods=["DELETE"])
def clear_cart():
    cart, _ = get_or_create_cart(create_if_missing=False)
    if cart:
        for item in list(cart.items):
            db.session.delete(item)
        cart.coupon_id = None
        db.session.commit()
    return jsonify({"message": "Bag cleared.", "cart": serialize_cart(cart)}), 200


# ---------------- WISHLIST ----------------

def _get_or_create_wishlist():
    wl = Wishlist.query.filter_by(user_id=current_user.id).first()
    if not wl:
        wl = Wishlist(user_id=current_user.id)
        db.session.add(wl)
        db.session.flush()
    return wl


@cart_bp.route("/wishlist", methods=["GET"])
@login_required
def get_wishlist():
    wl = _get_or_create_wishlist()
    db.session.commit()
    return jsonify({"items": [i.to_dict() for i in wl.items]}), 200


@cart_bp.route("/wishlist/add", methods=["POST"])
@login_required
def add_to_wishlist():
    data = request.get_json(silent=True) or {}
    product_id = data.get("product_id")
    if not product_id:
        return jsonify({"error": "product_id is required."}), 400
    try:
        pid = int(product_id)
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid product_id."}), 400

    product = Product.query.filter_by(id=pid, status="active").first()
    if not product:
        return jsonify({"error": "Product not found."}), 404

    wl = _get_or_create_wishlist()
    existing = WishlistItem.query.filter_by(wishlist_id=wl.id, product_id=product.id).first()
    if not existing:
        db.session.add(WishlistItem(wishlist_id=wl.id, product_id=product.id))
        db.session.commit()
    return jsonify({"message": f"{product.name} saved to wishlist.", "items": [i.to_dict() for i in wl.items]}), 200


@cart_bp.route("/wishlist/remove/<int:item_id>", methods=["DELETE"])
@login_required
def remove_from_wishlist(item_id):
    wl = _get_or_create_wishlist()
    item = WishlistItem.query.filter(
        WishlistItem.wishlist_id == wl.id,
        (WishlistItem.id == item_id) | (WishlistItem.product_id == item_id),
    ).first()
    if not item:
        return jsonify({"error": "Wishlist item not found."}), 404

    db.session.delete(item)
    db.session.commit()
    return jsonify({"message": "Removed from wishlist.", "items": [i.to_dict() for i in wl.items]}), 200
