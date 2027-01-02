from flask import Blueprint, render_template, request, redirect, url_for, abort, current_app, send_from_directory
from flask_login import current_user, login_required
from sqlalchemy import or_
from app.models import Category, Product, Order, BusinessSetting, CustomOrder
from app.services.payment_service import get_razorpay_status
from app.utils.security import admin_required

web_bp = Blueprint("web", __name__)


def _get_settings_dict():
    rows = BusinessSetting.query.all()
    defaults = {
        "brand_name": "OREVO",
        "tagline": "WEAR YOUR IDENTITY.",
        "announcement_text": "INTRODUCING OREVO — NEW ERA OF STREETWEAR",
        "support_email": "rajya.sax2004@gmail.com",
        "support_phone": "+91 8000495747",
        "instagram_url": "https://www.instagram.com/orevo.wear?lqvp=c2M0YTRicmd0NTQy",
        "shipping_fee": "0",
        "free_shipping_threshold": "0",
    }
    for r in rows:
        if r.setting_value is not None:
            defaults[r.setting_key] = r.setting_value
    return defaults


# ---------------- CUSTOMER STOREFRONT (20 PAGES) ----------------

@web_bp.route("/")
def index():
    categories = Category.query.filter_by(is_active=True).order_by(Category.display_order.asc()).all()
    first_drop_cat = Category.query.filter_by(slug="the-first-drop", is_active=True).first()
    first_drop_products = (
        Product.query.filter_by(status="active", category_id=first_drop_cat.id)
        .order_by(Product.id.asc())
        .all()
        if first_drop_cat
        else []
    )
    bestsellers = (
        Product.query.filter_by(status="active", is_bestseller=True)
        .order_by(Product.created_at.desc())
        .limit(8)
        .all()
    )
    if not bestsellers:
        bestsellers = Product.query.filter_by(status="active").limit(8).all()
    new_arrivals = (
        Product.query.filter_by(status="active", is_new_arrival=True)
        .order_by(Product.created_at.desc())
        .limit(4)
        .all()
    )
    return render_template(
        "store/index.html",
        categories=categories,
        first_drop_products=first_drop_products,
        bestsellers=bestsellers,
        new_arrivals=new_arrivals,
        store=_get_settings_dict(),
    )


@web_bp.route("/shop")
def shop():
    categories = Category.query.filter_by(is_active=True).order_by(Category.display_order.asc()).all()
    return render_template("store/shop.html", categories=categories, page_title="ALL PRODUCTS", filter_mode="all")


@web_bp.route("/new-arrivals")
def new_arrivals_page():
    categories = Category.query.filter_by(is_active=True).order_by(Category.display_order.asc()).all()
    return render_template("store/shop.html", categories=categories, page_title="NEW ARRIVALS", filter_mode="new_arrivals")


@web_bp.route("/collections")
def collections():
    categories = Category.query.filter_by(is_active=True).order_by(Category.display_order.asc()).all()
    return render_template("store/collections.html", categories=categories)


@web_bp.route("/product/<string:slug>")
def product_detail_slug(slug):
    product = Product.query.filter_by(slug=slug, status="active").first()
    if not product:
        abort(404)
    related = (
        Product.query.filter(Product.status == "active", Product.category_id == product.category_id, Product.id != product.id)
        .limit(4)
        .all()
    )
    return render_template("store/product_detail.html", product=product, related=related)


@web_bp.route("/products/<int:product_id>")
def product_detail_id(product_id):
    product = Product.query.filter_by(id=product_id, status="active").first()
    if not product:
        abort(404)
    return redirect(url_for("web.product_detail_slug", slug=product.slug))


@web_bp.route("/search")
def search():
    q = (request.args.get("q") or "").strip()
    products = []
    if q:
        pattern = f"%{q}%"
        products = (
            Product.query.filter(Product.status == "active")
            .outerjoin(Category)
            .filter(
                or_(
                    Product.name.ilike(pattern),
                    Product.description.ilike(pattern),
                    Product.sku.ilike(pattern),
                    Category.name.ilike(pattern),
                )
            )
            .distinct()
            .all()
        )
    return render_template("store/search.html", query=q, products=products)


@web_bp.route("/cart")
def cart_page():
    return render_template("store/cart.html")


@web_bp.route("/checkout")
def checkout_page():
    return render_template("store/checkout.html")


@web_bp.route("/order-confirmation/<string:order_number>")
def order_confirmation(order_number):
    order = Order.query.filter_by(order_number=order_number.upper()).first()
    if not order:
        abort(404)
    return render_template(
        "store/order_confirmation.html",
        order=order,
        razorpay_status=get_razorpay_status(),
    )


@web_bp.route("/login")
def login_page():
    if current_user.is_authenticated:
        return redirect(url_for("web.admin_dashboard" if current_user.is_admin else "web.account_page"))
    return render_template("store/login.html")


@web_bp.route("/register")
def register_page():
    if current_user.is_authenticated:
        return redirect(url_for("web.account_page"))
    return render_template("store/register.html")


@web_bp.route("/verify-email")
def verify_email_page():
    token = (request.args.get("token") or "").strip()
    return render_template("store/verify_email.html", token=token)


@web_bp.route("/forgot-password")
def forgot_password_page():
    if current_user.is_authenticated:
        return redirect(url_for("web.account_page"))
    return render_template("store/forgot_password.html")


@web_bp.route("/reset-password")
def reset_password_page():
    token = (request.args.get("token") or "").strip()
    return render_template("store/reset_password.html", token=token)


@web_bp.route("/account")
@login_required
def account_page():
    if current_user.is_admin:
        return redirect(url_for("web.admin_dashboard"))
    return render_template("store/account.html")


@web_bp.route("/account/orders")
@login_required
def my_orders_page():
    orders = Order.query.filter_by(user_id=current_user.id).order_by(Order.created_at.desc()).all()
    return render_template("store/my_orders.html", orders=orders)


@web_bp.route("/wishlist")
def wishlist_page():
    return render_template("store/wishlist.html")


@web_bp.route("/about")
def about_page():
    return render_template("store/about.html")


@web_bp.route("/contact")
def contact_page():
    return render_template("store/contact.html", store=_get_settings_dict())


@web_bp.route("/shipping-policy")
def shipping_policy_page():
    return render_template("store/policy.html", policy_key="shipping")


@web_bp.route("/return-policy")
def return_policy_page():
    return render_template("store/policy.html", policy_key="returns")


@web_bp.route("/privacy-policy")
def privacy_policy_page():
    return render_template("store/policy.html", policy_key="privacy")


@web_bp.route("/terms")
def terms_page():
    return render_template("store/policy.html", policy_key="terms")


@web_bp.route("/track-order")
def track_order_page():
    return render_template("store/track_order.html")


@web_bp.route("/customize")
def customize_page():
    return render_template("store/customize.html")


@web_bp.route("/custom-order-confirmation/<string:reference_number>")
def custom_order_confirmation(reference_number):
    custom_order = CustomOrder.query.filter_by(reference_number=reference_number.upper()).first()
    if not custom_order:
        abort(404)
    return render_template("store/custom_order_confirmation.html", custom_order=custom_order)


@web_bp.route("/media/uploads/<path:subpath>")
@web_bp.route("/static/uploads/<path:subpath>")
def serve_persistent_upload(subpath):
    """Serve persisted customer designs & product uploads safely from PERSISTENT_UPLOAD_DIR."""
    ext = subpath.rsplit(".", 1)[-1].lower() if "." in subpath else ""
    as_attach = ext in ("svg", "pdf")
    return send_from_directory(
        current_app.config["UPLOAD_FOLDER"],
        subpath,
        as_attachment=as_attach,
    )


@web_bp.route("/bulk-orders")
def bulk_orders_page():
    return render_template("store/bulk_orders.html")


# ---------------- ADMIN CONSOLE (16 PAGES) ----------------

@web_bp.route("/admin/login")
def admin_login():
    if current_user.is_authenticated and current_user.is_admin:
        return redirect(url_for("web.admin_dashboard"))
    return render_template("admin/login.html")


@web_bp.route("/admin")
@web_bp.route("/admin/dashboard")
@login_required
@admin_required
def admin_dashboard():
    return render_template("admin/dashboard.html", active_nav="dashboard")


@web_bp.route("/admin/products")
@login_required
@admin_required
def admin_products():
    return render_template("admin/products.html", active_nav="products")


@web_bp.route("/admin/products/add")
@login_required
@admin_required
def admin_add_product():
    categories = Category.query.order_by(Category.display_order.asc()).all()
    return render_template("admin/product_form.html", active_nav="products", product=None, categories=categories)


@web_bp.route("/admin/products/<int:product_id>/edit")
@login_required
@admin_required
def admin_edit_product(product_id):
    product = Product.query.get_or_404(product_id)
    categories = Category.query.order_by(Category.display_order.asc()).all()
    return render_template("admin/product_form.html", active_nav="products", product=product, categories=categories)


@web_bp.route("/admin/categories")
@login_required
@admin_required
def admin_categories():
    return render_template("admin/categories.html", active_nav="categories")


@web_bp.route("/admin/orders")
@login_required
@admin_required
def admin_orders():
    return render_template("admin/orders.html", active_nav="orders")


@web_bp.route("/admin/payments")
@login_required
@admin_required
def admin_payments():
    return render_template("admin/payments.html", active_nav="payments")


@web_bp.route("/admin/shipping")
@login_required
@admin_required
def admin_shipping():
    return render_template("admin/shipping.html", active_nav="shipping")


@web_bp.route("/admin/customers")
@login_required
@admin_required
def admin_customers():
    return render_template("admin/customers.html", active_nav="customers")


@web_bp.route("/admin/inventory")
@login_required
@admin_required
def admin_inventory():
    return render_template("admin/inventory.html", active_nav="inventory")


@web_bp.route("/admin/coupons")
@login_required
@admin_required
def admin_coupons():
    return render_template("admin/coupons.html", active_nav="coupons")


@web_bp.route("/admin/analytics")
@login_required
@admin_required
def admin_analytics():
    return render_template("admin/analytics.html", active_nav="analytics")


@web_bp.route("/admin/expenses")
@login_required
@admin_required
def admin_expenses():
    return render_template("admin/expenses.html", active_nav="expenses")


@web_bp.route("/admin/business-records")
@login_required
@admin_required
def admin_business_records():
    return render_template("admin/business_records.html", active_nav="business_records")


@web_bp.route("/admin/google-sheets")
@login_required
@admin_required
def admin_google_sheets():
    return render_template("admin/google_sheets.html", active_nav="google_sheets")


@web_bp.route("/admin/excel-exports")
@login_required
@admin_required
def admin_excel_exports():
    return render_template("admin/excel_exports.html", active_nav="excel_exports")


@web_bp.route("/admin/settings")
@login_required
@admin_required
def admin_settings():
    return render_template("admin/settings.html", active_nav="settings")


@web_bp.route("/admin/integrations")
@login_required
@admin_required
def admin_integrations():
    return render_template("admin/integrations.html", active_nav="integrations")


@web_bp.route("/admin/custom-orders")
@login_required
@admin_required
def admin_custom_bulk_orders():
    return render_template("admin/custom_bulk_orders.html", active_nav="custom_bulk")
