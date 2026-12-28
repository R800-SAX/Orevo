import os
from decimal import Decimal
from app.extensions import db
from app.models import (
    Role,
    User,
    Category,
    Product,
    ProductImage,
    ProductVariant,
    Coupon,
    BusinessSetting,
    InventoryTransaction,
)


def seed_initial_data():
    """
    Idempotently seed core roles, default admin account, website settings,
    streetwear categories, and initial OREVO catalog items.
    Does NOT seed fake sales/orders/expenses so analytics strictly reflect live MySQL records.
    """
    # 1. Roles
    for role_name, desc in [
        ("customer", "OREVO Storefront Customer"),
        ("admin", "OREVO Store Administrator"),
    ]:
        if not Role.query.filter_by(name=role_name).first():
            db.session.add(Role(name=role_name, description=desc))
    db.session.flush()

    admin_role = Role.query.filter_by(name="admin").first()

    # 2. Admin User
    admin_email = os.environ.get("DEFAULT_ADMIN_EMAIL", "admin@orevo.in").strip().lower()
    admin_password = os.environ.get("DEFAULT_ADMIN_PASSWORD", "ChangeMe@123")
    if not User.query.filter_by(email=admin_email).first():
        admin_user = User(
            role_id=admin_role.id,
            full_name="OREVO Studio Admin",
            email=admin_email,
            phone="+91 98200 00000",
            is_active=True,
            is_email_verified=True,
        )
        admin_user.set_password(admin_password)
        db.session.add(admin_user)

    # 3. Default Business Settings
    default_settings = {
        "brand_name": "OREVO",
        "tagline": "WEAR YOUR IDENTITY.",
        "announcement_text": "INTRODUCING OREVO — NEW ERA OF STREETWEAR",
        "support_email": "rajya.sax2004@gmail.com",
        "support_phone": "+91 8000495747",
        "instagram_url": "https://www.instagram.com/orevo.wear?lqvp=c2M0YTRicmd0NTQy",
        "shipping_fee": "0",
        "free_shipping_threshold": "0",
        "low_stock_threshold": "5",
    }
    for key, val in default_settings.items():
        if not BusinessSetting.query.filter_by(setting_key=key).first():
            db.session.add(BusinessSetting(setting_key=key, setting_value=val))

    # 4. Categories
    categories_seed = [
        {
            "name": "THE FIRST DROP",
            "slug": "the-first-drop",
            "description": "Debut sample capsule featuring heavyweight oversized graphic and vintage cream tees. Sample catalogue specs pending manufacturing confirmation.",
            "image_url": "/static/images/cat-first-drop.png",
            "display_order": 0,
        },
        {
            "name": "Oversized Tees",
            "slug": "oversized-tees",
            "description": "Heavyweight 260 GSM boxy drop-shoulder silhouettes engineered for everyday drape.",
            "image_url": "/static/images/cat-oversized.png",
            "display_order": 1,
        },
        {
            "name": "Graphic Tees",
            "slug": "graphic-tees",
            "description": "Limited-run brutalist screen prints and puff-ink statement graphics.",
            "image_url": "/static/images/cat-graphic.png",
            "display_order": 2,
        },
        {
            "name": "Minimal Collection",
            "slug": "minimal-collection",
            "description": "Tonal embroidery, clean architectural seams, and neutral studio palettes.",
            "image_url": "/static/images/cat-minimal.png",
            "display_order": 3,
        },
        {
            "name": "Street Essentials",
            "slug": "street-essentials",
            "description": "Structured French terry hoodies, relaxed cargos, and daily core layers.",
            "image_url": "/static/images/cat-essentials.png",
            "display_order": 4,
        },
    ]
    cat_map = {}
    for c_data in categories_seed:
        cat = Category.query.filter_by(slug=c_data["slug"]).first()
        if not cat:
            cat = Category(**c_data, is_active=True)
            db.session.add(cat)
            db.session.flush()
        cat_map[c_data["slug"]] = cat

    # 5. Products
    products_seed = [
        {
            "sku": "ORV-FD-001",
            "name": "AFTER DARK – Washed Black Oversized Graphic Tee",
            "slug": "after-dark-washed-black-oversized-graphic-tee",
            "category": "the-first-drop",
            "description": "Engineered in an oversized drop-shoulder silhouette with enzyme-washed charcoal black cotton and brutalist AFTER DARK back artwork. Sample catalogue product: specifications and stock allocations are provisional until manufacturing is confirmed.",
            "fabric_details": "Sample Catalogue Spec · 260 GSM Washed Cotton · Boxy Oversized Fit (Provisional)",
            "cost_price": Decimal("340.00"),
            "selling_price": Decimal("899.00"),
            "discount_price": None,
            "is_featured": True,
            "is_bestseller": True,
            "is_new_arrival": True,
            "images": ["/static/images/lookbook-charcoal-front.jpg", "/static/images/prod-after-dark-back.png"],
            "stock": {"S": 12, "M": 18, "L": 20, "XL": 15, "XXL": 8},
        },
        {
            "sku": "ORV-FD-002",
            "name": "NO LIMITS – Vintage Cream Oversized Tee",
            "slug": "no-limits-vintage-cream-oversized-tee",
            "category": "the-first-drop",
            "description": "Relaxed vintage cream oversized tee featuring clean front branding and bold NO LIMITS back typography. Sample catalogue product: specifications and stock allocations are provisional until manufacturing is confirmed.",
            "fabric_details": "Sample Catalogue Spec · 250 GSM Vintage Cream Cotton · Relaxed Oversized Fit (Provisional)",
            "cost_price": Decimal("310.00"),
            "selling_price": Decimal("799.00"),
            "discount_price": None,
            "is_featured": True,
            "is_bestseller": True,
            "is_new_arrival": True,
            "images": ["/static/images/prod-no-limits-front.png", "/static/images/lookbook-cream-back.jpg"],
            "stock": {"S": 10, "M": 16, "L": 22, "XL": 14, "XXL": 5},
        },
        {
            "sku": "ORV-OS-001",
            "name": "VOID 260GSM OVERSIZED TEE — WASHED BLACK",
            "slug": "void-260gsm-oversized-tee-washed-black",
            "category": "oversized-tees",
            "description": "Cut in a relaxed boxy silhouette from 100% combed ringspun 260 GSM French cotton. Enzyme-washed for a lived-in charcoal finish with high-density tonal OREVO chest mark.",
            "fabric_details": "100% Combed Cotton · 260 GSM Heavy Jersey · Enzyme Washed · Pre-shrunk",
            "cost_price": Decimal("460.00"),
            "selling_price": Decimal("1699.00"),
            "discount_price": Decimal("1499.00"),
            "is_featured": True,
            "is_bestseller": True,
            "is_new_arrival": False,
            "images": ["/static/images/prod-void-black.png", "/static/images/prod-void-black-alt.png"],
            "stock": {"S": 18, "M": 26, "L": 30, "XL": 20, "XXL": 12},
        },
        {
            "sku": "ORV-OS-002",
            "name": "RAW CONCRETE BOXY TEE — ECRU CREAM",
            "slug": "raw-concrete-boxy-tee-ecru-cream",
            "category": "oversized-tees",
            "description": "Architectural drop-shoulder cut in undyed raw cream cotton. Features a structured rib collar and subtle back seam stamp.",
            "fabric_details": "100% Organic Cotton · 250 GSM · Thick Ribbed Collar",
            "cost_price": Decimal("440.00"),
            "selling_price": Decimal("1599.00"),
            "discount_price": None,
            "is_featured": True,
            "is_bestseller": True,
            "is_new_arrival": True,
            "images": ["/static/images/prod-raw-cream.png"],
            "stock": {"S": 14, "M": 22, "L": 25, "XL": 16, "XXL": 8},
        },
        {
            "sku": "ORV-GR-003",
            "name": "NOIR MONOLITH GRAPHIC TEE — CHARCOAL",
            "slug": "noir-monolith-graphic-tee-charcoal",
            "category": "graphic-tees",
            "description": "Brutalist typographic back print executed in cracked matte plastisol ink over heavyweight washed charcoal cotton.",
            "fabric_details": "100% Combed Cotton · 260 GSM · Puff & Matte Screen Print",
            "cost_price": Decimal("510.00"),
            "selling_price": Decimal("1899.00"),
            "discount_price": Decimal("1699.00"),
            "is_featured": True,
            "is_bestseller": True,
            "is_new_arrival": True,
            "images": ["/static/images/prod-noir-graphic.png"],
            "stock": {"S": 10, "M": 19, "L": 24, "XL": 15, "XXL": 7},
        },
        {
            "sku": "ORV-MN-004",
            "name": "STUDIO IDENTITY MINIMAL TEE — WARM BEIGE",
            "slug": "studio-identity-minimal-tee-warm-beige",
            "category": "minimal-collection",
            "description": "Clean minimalist everyday luxury. Crafted in warm sand beige jersey with tonal satin-stitch chest branding.",
            "fabric_details": "100% Supima Cotton Blend · 240 GSM · Tonal Embroidery",
            "cost_price": Decimal("430.00"),
            "selling_price": Decimal("1499.00"),
            "discount_price": None,
            "is_featured": True,
            "is_bestseller": True,
            "is_new_arrival": False,
            "images": ["/static/images/prod-essential-beige.png"],
            "stock": {"S": 20, "M": 28, "L": 26, "XL": 18, "XXL": 10},
        },
        {
            "sku": "ORV-GR-005",
            "name": "RULEBREAKER PUFF PRINT TEE — OFF-WHITE",
            "slug": "rulebreaker-puff-print-tee-off-white",
            "category": "graphic-tees",
            "description": "Limited edition 'THE STREET DOESN'T FOLLOW RULES' back graphic with tactile puff-ink elevation on crisp off-white cotton.",
            "fabric_details": "100% Heavyweight Cotton · 260 GSM · Raised Puff Ink",
            "cost_price": Decimal("495.00"),
            "selling_price": Decimal("1799.00"),
            "discount_price": None,
            "is_featured": False,
            "is_bestseller": False,
            "is_new_arrival": True,
            "images": ["/static/images/prod-rulebreaker-white.png"],
            "stock": {"S": 12, "M": 18, "L": 20, "XL": 14, "XXL": 6},
        },
        {
            "sku": "ORV-MN-006",
            "name": "SHADOW MOCK-NECK LONG SLEEVE — ASH GREY",
            "slug": "shadow-mock-neck-long-sleeve-ash-grey",
            "category": "minimal-collection",
            "description": "Structured mock-neck relaxed silhouette in muted ash grey. Built for effortless layering.",
            "fabric_details": "100% Combed Cotton · 270 GSM Interlock Knit",
            "cost_price": Decimal("560.00"),
            "selling_price": Decimal("2199.00"),
            "discount_price": Decimal("1999.00"),
            "is_featured": True,
            "is_bestseller": False,
            "is_new_arrival": True,
            "images": ["/static/images/prod-ash-longsleeve.png"],
            "stock": {"S": 9, "M": 14, "L": 16, "XL": 11, "XXL": 4},
        },
        {
            "sku": "ORV-SE-007",
            "name": "HEAVYWEIGHT BOXY HOODIE — OBSIDIAN BLACK",
            "slug": "heavyweight-boxy-hoodie-obsidian-black",
            "category": "street-essentials",
            "description": "480 GSM unbrushed French terry hoodie with double-lined structured hood, dropped shoulders, and hidden side-seam pockets.",
            "fabric_details": "100% French Terry Cotton · 480 GSM · Double-Lined Hood",
            "cost_price": Decimal("1050.00"),
            "selling_price": Decimal("3499.00"),
            "discount_price": Decimal("3199.00"),
            "is_featured": True,
            "is_bestseller": True,
            "is_new_arrival": False,
            "images": ["/static/images/prod-monolith-hoodie.png"],
            "stock": {"S": 8, "M": 15, "L": 18, "XL": 12, "XXL": 6},
        },
        {
            "sku": "ORV-SE-008",
            "name": "WIDE-LEG UTILITY CARGO — MUTED SLATE",
            "slug": "wide-leg-utility-cargo-muted-slate",
            "category": "street-essentials",
            "description": "Relaxed wide-leg streetwear trousers in brushed cotton twill with articulated knee pleats and adjustable ankle toggles.",
            "fabric_details": "100% Cotton Ripstop Twill · 310 GSM · YKK Hardware",
            "cost_price": Decimal("920.00"),
            "selling_price": Decimal("2999.00"),
            "discount_price": None,
            "is_featured": False,
            "is_bestseller": True,
            "is_new_arrival": True,
            "images": ["/static/images/prod-utility-cargo.png"],
            "stock": {"S": 7, "M": 12, "L": 14, "XL": 10, "XXL": 3},
        },
        {
            "sku": "ORV-GR-009",
            "name": "METRO ATHLETICS 07 – Forest Green Oversized Tee",
            "slug": "metro-athletics-07-forest-green-oversized-tee",
            "category": "graphic-tees",
            "color": "Forest Green",
            "description": "Deep forest green oversized streetwear tee featuring distressed 'METRO ATHLETICS 07' collegiate numbering, dual racing-stripe crest, and 'FIRST CLASS // WORLDWIDE TOUR // 1994' chest artwork. Built in heavyweight combed cotton for an effortless boxy everyday drape.",
            "fabric_details": "100% Combed Cotton · 260 GSM Heavy Jersey · Vintage Cracked Screen Print · Drop Shoulder Fit",
            "cost_price": Decimal("360.00"),
            "selling_price": Decimal("999.00"),
            "discount_price": None,
            "is_featured": True,
            "is_bestseller": False,
            "is_new_arrival": True,
            "images": ["/static/images/prod-metro-athletics-07.jpg"],
            "stock": {"S": 12, "M": 18, "L": 20, "XL": 14, "XXL": 8},
        },
        {
            "sku": "ORV-GR-010",
            "name": "CITY ATHLETIC CLUB 26 – Vintage Cream Graphic Tee",
            "slug": "city-athletic-club-26-vintage-cream-graphic-tee",
            "category": "graphic-tees",
            "color": "Vintage Cream",
            "description": "Heritage athletic streetwear rendered on a relaxed vintage cream heavyweight tee. Detailed with distressed crimson-and-navy 'CITY ATHLETIC CLUB 26' varsity typography, striped collegiate bars, and crossed championship crest artwork.",
            "fabric_details": "100% Combed Cotton · 250 GSM Vintage Cream Jersey · Distressed Plastisol Print · Relaxed Boxy Cut",
            "cost_price": Decimal("340.00"),
            "selling_price": Decimal("899.00"),
            "discount_price": None,
            "is_featured": True,
            "is_bestseller": False,
            "is_new_arrival": True,
            "images": ["/static/images/prod-city-athletic-club-26.jpg"],
            "stock": {"S": 12, "M": 20, "L": 22, "XL": 15, "XXL": 8},
        },
        {
            "sku": "ORV-GR-011",
            "name": "SECTOR 09 URBAN REBEL – Washed Slate Graphic Tee",
            "slug": "sector-09-urban-rebel-washed-slate-graphic-tee",
            "category": "graphic-tees",
            "color": "Washed Slate Blue",
            "description": "Futuristic dystopian street art meets washed slate indigo jersey. Showcases high-contrast 'SECTOR 09 URBAN REBEL' distressed lettering, cyber-visor skull illustration framed by barbed-wire linework, and 'METROPOLIS ARCHIVE // SUB-LEVEL DISTRICT' stamps.",
            "fabric_details": "100% Ringspun Cotton · 260 GSM Pigment-Washed Slate · Multi-Pass Screen Print · Oversized Fit",
            "cost_price": Decimal("370.00"),
            "selling_price": Decimal("999.00"),
            "discount_price": None,
            "is_featured": True,
            "is_bestseller": True,
            "is_new_arrival": True,
            "images": ["/static/images/prod-sector-09-urban-rebel.jpg"],
            "stock": {"S": 10, "M": 18, "L": 20, "XL": 14, "XXL": 6},
        },
        {
            "sku": "ORV-GR-012",
            "name": "KHADA HO GAYA – Hinglish Statement Tee (Black)",
            "slug": "khada-ho-gaya-hinglish-statement-tee-black",
            "category": "graphic-tees",
            "color": "Jet Black",
            "description": "Unfiltered Indian streetwear attitude printed bold across deep jet black cotton. Minimal boxed monochrome typography reading 'Lo KHADA HO GAYA ..main apne pairon pe', built for everyday wear that speaks first.",
            "fabric_details": "100% Combed Cotton · 240 GSM Breathable Jersey · Crisp High-Opacity White Ink · Pre-Shrunk",
            "cost_price": Decimal("290.00"),
            "selling_price": Decimal("799.00"),
            "discount_price": None,
            "is_featured": True,
            "is_bestseller": False,
            "is_new_arrival": True,
            "images": ["/static/images/prod-khada-ho-gaya-black.jpg"],
            "stock": {"S": 15, "M": 22, "L": 24, "XL": 16, "XXL": 10},
        },
        {
            "sku": "ORV-OS-013",
            "name": "GHANTA FARAK NAHI PADTA – Charcoal Oversized Tee",
            "slug": "ghanta-farak-nahi-padta-charcoal-oversized-tee",
            "category": "oversized-tees",
            "color": "Washed Charcoal",
            "description": "Heavyweight drop-shoulder oversized tee in washed charcoal black stamped with diagonal monochrome 'GHANTA FARAK NAHI PADTA' typographic print. Thick ribbed crew collar and wide sleeves built for bold, unbothered street presence.",
            "fabric_details": "100% Combed Cotton · 260 GSM Charcoal Washed Jersey · Thick Rib Collar · Boxy Oversized Fit",
            "cost_price": Decimal("320.00"),
            "selling_price": Decimal("849.00"),
            "discount_price": None,
            "is_featured": True,
            "is_bestseller": True,
            "is_new_arrival": True,
            "images": ["/static/images/prod-ghanta-farak-charcoal.jpg"],
            "stock": {"S": 14, "M": 20, "L": 22, "XL": 16, "XXL": 8},
        },
    ]

    for p_data in products_seed:
        if Product.query.filter_by(sku=p_data["sku"]).first():
            continue
        cat = cat_map[p_data["category"]]
        product = Product(
            category_id=cat.id,
            name=p_data["name"],
            slug=p_data["slug"],
            sku=p_data["sku"],
            description=p_data["description"],
            fabric_details=p_data["fabric_details"],
            color=p_data.get("color"),
            cost_price=p_data["cost_price"],
            selling_price=p_data["selling_price"],
            discount_price=p_data["discount_price"],
            status="active",
            is_featured=p_data["is_featured"],
            is_bestseller=p_data["is_bestseller"],
            is_new_arrival=p_data["is_new_arrival"],
        )
        db.session.add(product)
        db.session.flush()

        for idx, url in enumerate(p_data["images"]):
            view_label = "Front View" if idx == 0 else ("Back View" if idx == 1 else f"View {idx + 1}")
            db.session.add(
                ProductImage(
                    product_id=product.id,
                    image_url=url,
                    alt_text=f"{product.name} — {view_label}",
                    is_primary=(idx == 0),
                    sort_order=idx,
                )
            )

        for size, qty in p_data["stock"].items():
            variant = ProductVariant(
                product_id=product.id,
                size=size,
                sku=f"{product.sku}-{size}",
                stock_quantity=qty,
                low_stock_threshold=5,
            )
            db.session.add(variant)
            db.session.flush()
            db.session.add(
                InventoryTransaction(
                    product_id=product.id,
                    variant_id=variant.id,
                    change_type="restock",
                    quantity_change=qty,
                    previous_stock=0,
                    new_stock=qty,
                    reference_note="Initial catalog launch stock",
                )
            )

    # 6. Sample Launch Coupon
    if not Coupon.query.filter_by(code="OREVO10").first():
        db.session.add(
            Coupon(
                code="OREVO10",
                description="10% off on your first OREVO order above ₹1,499",
                discount_type="percent",
                discount_value=Decimal("10.00"),
                min_order_amount=Decimal("1499.00"),
                max_discount_amount=Decimal("500.00"),
                is_active=True,
            )
        )

    db.session.commit()
