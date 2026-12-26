from decimal import Decimal
from app.extensions import db
from app.models.user import utcnow


class Category(db.Model):
    __tablename__ = "categories"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), unique=True, nullable=False)
    slug = db.Column(db.String(120), unique=True, nullable=False, index=True)
    description = db.Column(db.Text, nullable=True)
    image_url = db.Column(db.String(500), nullable=True)
    display_order = db.Column(db.Integer, default=0, nullable=False)
    is_active = db.Column(db.Boolean, default=True, nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    products = db.relationship("Product", back_populates="category", lazy="dynamic")

    def to_dict(self):
        return {
            "id": self.id,
            "name": self.name,
            "slug": self.slug,
            "description": self.description,
            "image_url": self.image_url,
            "display_order": self.display_order,
            "is_active": self.is_active,
            "product_count": self.products.filter_by(status="active").count(),
        }


class Product(db.Model):
    __tablename__ = "products"

    id = db.Column(db.Integer, primary_key=True)
    category_id = db.Column(db.Integer, db.ForeignKey("categories.id", ondelete="RESTRICT"), nullable=False, index=True)
    name = db.Column(db.String(180), nullable=False, index=True)
    slug = db.Column(db.String(190), unique=True, nullable=False, index=True)
    sku = db.Column(db.String(80), unique=True, nullable=False, index=True)
    description = db.Column(db.Text, nullable=False)
    fabric_details = db.Column(db.String(255), nullable=True)
    color = db.Column(db.String(60), nullable=True)
    cost_price = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    selling_price = db.Column(db.Numeric(12, 2), nullable=False)
    discount_price = db.Column(db.Numeric(12, 2), nullable=True)
    status = db.Column(db.String(30), default="active", nullable=False, index=True)  # active, draft, archived
    is_featured = db.Column(db.Boolean, default=False, nullable=False, index=True)
    is_bestseller = db.Column(db.Boolean, default=False, nullable=False, index=True)
    is_new_arrival = db.Column(db.Boolean, default=False, nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False, index=True)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    category = db.relationship("Category", back_populates="products")
    images = db.relationship(
        "ProductImage",
        back_populates="product",
        cascade="all, delete-orphan",
        order_by="ProductImage.sort_order.asc()",
    )
    variants = db.relationship(
        "ProductVariant",
        back_populates="product",
        cascade="all, delete-orphan",
        order_by="ProductVariant.id.asc()",
    )
    reviews = db.relationship(
        "ProductReview",
        back_populates="product",
        cascade="all, delete-orphan",
        order_by="ProductReview.created_at.desc()",
    )

    @property
    def approved_reviews(self):
        return [r for r in self.reviews if r.is_approved]

    @property
    def review_count(self) -> int:
        return len(self.approved_reviews)

    @property
    def average_rating(self) -> float:
        revs = self.approved_reviews
        if not revs:
            return 0.0
        return round(sum(r.rating for r in revs) / len(revs), 1)

    @property
    def effective_price(self) -> Decimal:
        if self.discount_price is not None and self.discount_price > 0 and self.discount_price < self.selling_price:
            return self.discount_price
        return self.selling_price

    @property
    def primary_image_url(self):
        if self.images:
            for img in self.images:
                if img.is_primary:
                    return img.image_url
            return self.images[0].image_url
        return None

    @property
    def total_stock(self) -> int:
        return sum(v.stock_quantity for v in self.variants)

    def to_dict(self, include_cost: bool = False):
        data = {
            "id": self.id,
            "category_id": self.category_id,
            "category_name": self.category.name if self.category else None,
            "category_slug": self.category.slug if self.category else None,
            "name": self.name,
            "slug": self.slug,
            "sku": self.sku,
            "description": self.description,
            "fabric_details": self.fabric_details,
            "color": self.color,
            "selling_price": float(self.selling_price),
            "discount_price": float(self.discount_price) if self.discount_price is not None else None,
            "effective_price": float(self.effective_price),
            "status": self.status,
            "is_featured": self.is_featured,
            "is_bestseller": self.is_bestseller,
            "is_new_arrival": self.is_new_arrival,
            "primary_image": self.primary_image_url,
            "images": [img.to_dict() for img in self.images],
            "variants": [v.to_dict() for v in self.variants],
            "available_sizes": [v.size for v in self.variants if v.stock_quantity > 0],
            "total_stock": self.total_stock,
            "review_count": self.review_count,
            "average_rating": self.average_rating,
            "total_reviews_all": len(self.reviews),
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
        if include_cost:
            data["cost_price"] = float(self.cost_price)
        return data


class ProductImage(db.Model):
    __tablename__ = "product_images"

    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey("products.id", ondelete="CASCADE"), nullable=False, index=True)
    image_url = db.Column(db.String(500), nullable=False)
    alt_text = db.Column(db.String(180), nullable=True)
    is_primary = db.Column(db.Boolean, default=False, nullable=False)
    sort_order = db.Column(db.Integer, default=0, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    product = db.relationship("Product", back_populates="images")

    def to_dict(self):
        return {
            "id": self.id,
            "product_id": self.product_id,
            "image_url": self.image_url,
            "alt_text": self.alt_text,
            "is_primary": self.is_primary,
            "sort_order": self.sort_order,
        }


class ProductVariant(db.Model):
    __tablename__ = "product_variants"
    __table_args__ = (
        db.UniqueConstraint("product_id", "size", name="uq_product_variant_size"),
    )

    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey("products.id", ondelete="CASCADE"), nullable=False, index=True)
    size = db.Column(db.String(16), nullable=False)  # S, M, L, XL, XXL
    sku = db.Column(db.String(100), unique=True, nullable=False, index=True)
    stock_quantity = db.Column(db.Integer, default=0, nullable=False)
    low_stock_threshold = db.Column(db.Integer, default=5, nullable=False)
    units_sold = db.Column(db.Integer, default=0, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    product = db.relationship("Product", back_populates="variants")

    @property
    def is_low_stock(self) -> bool:
        return 0 < self.stock_quantity <= self.low_stock_threshold

    @property
    def is_out_of_stock(self) -> bool:
        return self.stock_quantity <= 0

    def to_dict(self):
        return {
            "id": self.id,
            "product_id": self.product_id,
            "size": self.size,
            "sku": self.sku,
            "stock_quantity": self.stock_quantity,
            "low_stock_threshold": self.low_stock_threshold,
            "units_sold": self.units_sold,
            "is_low_stock": self.is_low_stock,
            "is_out_of_stock": self.is_out_of_stock,
        }


class ProductReview(db.Model):
    __tablename__ = "product_reviews"

    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey("products.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    order_id = db.Column(db.Integer, db.ForeignKey("orders.id", ondelete="SET NULL"), nullable=True, index=True)
    reviewer_name = db.Column(db.String(120), nullable=False)
    reviewer_email = db.Column(db.String(160), nullable=False, index=True)
    rating = db.Column(db.Integer, nullable=False)  # 1..5
    title = db.Column(db.String(180), nullable=True)
    comment = db.Column(db.Text, nullable=False)
    is_verified_purchase = db.Column(db.Boolean, default=False, nullable=False)
    is_approved = db.Column(db.Boolean, default=True, nullable=False, index=True)
    admin_reply = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False, index=True)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    product = db.relationship("Product", back_populates="reviews")

    def to_dict(self, include_email: bool = False):
        data = {
            "id": self.id,
            "product_id": self.product_id,
            "product_name": self.product.name if self.product else None,
            "order_id": self.order_id,
            "reviewer_name": self.reviewer_name,
            "rating": self.rating,
            "title": self.title,
            "comment": self.comment,
            "is_verified_purchase": self.is_verified_purchase,
            "is_approved": self.is_approved,
            "admin_reply": self.admin_reply,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
        if include_email:
            data["reviewer_email"] = self.reviewer_email
        return data
