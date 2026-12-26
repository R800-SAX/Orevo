from app.extensions import db
from app.models import ProductVariant, Product, InventoryTransaction
from app.utils.security import log_audit


def adjust_variant_stock(
    variant_id: int,
    quantity_change: int,
    change_type: str,
    order_id: int = None,
    reference_note: str = None,
    user_id: int = None,
) -> ProductVariant:
    """
    Atomically adjust variant stock using row-level locking (SELECT ... FOR UPDATE)
    to prevent overselling and race conditions.
    """
    variant = (
        db.session.query(ProductVariant)
        .filter(ProductVariant.id == variant_id)
        .with_for_update()
        .first()
    )
    if not variant:
        raise ValueError(f"Product variant {variant_id} not found.")

    previous_stock = variant.stock_quantity
    new_stock = previous_stock + quantity_change
    if new_stock < 0:
        product_name = variant.product.name if variant.product else f"Variant {variant.sku}"
        raise ValueError(
            f"Insufficient stock for {product_name} (Size {variant.size}). "
            f"Available: {previous_stock}, Requested: {abs(quantity_change)}."
        )

    variant.stock_quantity = new_stock
    if change_type == "sale" and quantity_change < 0:
        variant.units_sold += abs(quantity_change)
    elif change_type in ("cancellation_restore", "refund_restore") and quantity_change > 0:
        variant.units_sold = max(0, variant.units_sold - quantity_change)

    tx = InventoryTransaction(
        product_id=variant.product_id,
        variant_id=variant.id,
        order_id=order_id,
        change_type=change_type,
        quantity_change=quantity_change,
        previous_stock=previous_stock,
        new_stock=new_stock,
        reference_note=reference_note,
        created_by=user_id,
    )
    db.session.add(tx)
    return variant


def deduct_stock_for_items(order_id: int, items: list, user_id: int = None) -> list:
    """
    Deduct stock for a list of (variant_id, quantity) tuples in deterministic order
    to prevent database deadlocks.
    """
    sorted_items = sorted(items, key=lambda x: x["variant_id"])
    updated_variants = []
    for entry in sorted_items:
        variant = adjust_variant_stock(
            variant_id=entry["variant_id"],
            quantity_change=-int(entry["quantity"]),
            change_type="sale",
            order_id=order_id,
            reference_note=f"Order #{order_id} deduction",
            user_id=user_id,
        )
        updated_variants.append(variant)
    return updated_variants


def restore_stock_for_order(order, change_type: str = "cancellation_restore", user_id: int = None) -> bool:
    """
    Idempotently restore stock for all order items when an order is cancelled or refunded.
    Returns True if stock was restored, False if already restored.
    """
    existing_restore = InventoryTransaction.query.filter(
        InventoryTransaction.order_id == order.id,
        InventoryTransaction.change_type.in_(["cancellation_restore", "refund_restore"]),
    ).first()
    if existing_restore:
        return False

    sorted_items = sorted(
        [item for item in order.items if item.variant_id is not None],
        key=lambda x: x.variant_id,
    )
    for item in sorted_items:
        adjust_variant_stock(
            variant_id=item.variant_id,
            quantity_change=int(item.quantity),
            change_type=change_type,
            order_id=order.id,
            reference_note=f"Order {order.order_number} {change_type}",
            user_id=user_id,
        )
    log_audit("inventory_restored", "order", order.id, f"{change_type} for {order.order_number}", user_id=user_id)
    return True


def get_low_stock_variants():
    return (
        ProductVariant.query.join(Product)
        .filter(Product.status == "active", ProductVariant.stock_quantity <= ProductVariant.low_stock_threshold)
        .order_by(ProductVariant.stock_quantity.asc())
        .all()
    )
