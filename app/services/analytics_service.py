from datetime import timedelta
from decimal import Decimal
from sqlalchemy import func, or_, and_
from app.extensions import db
from app.models import (
    Order,
    OrderItem,
    Product,
    ProductVariant,
    Category,
    User,
    Role,
    Expense,
)
from app.models.user import utcnow


def eligible_orders_filter():
    """
    Actual eligible sales revenue orders:
    - Not cancelled or refunded
    - Either paid (online Razorpay verified) or confirmed COD order
    """
    return and_(
        Order.order_status.notin_(["cancelled", "refunded"]),
        or_(
            Order.payment_status == "paid",
            Order.payment_method == "COD",
        ),
    )


def get_financial_summary(start_date=None, end_date=None) -> dict:
    now = utcnow()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = today_start - timedelta(days=6)
    month_start = today_start.replace(day=1)

    eligible_q = Order.query.filter(eligible_orders_filter())
    if start_date:
        eligible_q = eligible_q.filter(Order.created_at >= start_date)
    if end_date:
        eligible_q = eligible_q.filter(Order.created_at <= end_date)

    eligible_orders = eligible_q.all()
    total_revenue = sum((Decimal(str(o.total_amount)) for o in eligible_orders), Decimal("0.00"))

    # COGS = sum(cost_price * quantity) on eligible orders
    eligible_ids = [o.id for o in eligible_orders]
    cogs = Decimal("0.00")
    units_sold = 0
    if eligible_ids:
        items = OrderItem.query.filter(OrderItem.order_id.in_(eligible_ids)).all()
        cogs = sum((Decimal(str(i.cost_price)) * i.quantity for i in items), Decimal("0.00"))
        units_sold = sum(i.quantity for i in items)

    expense_q = Expense.query
    if start_date:
        expense_q = expense_q.filter(Expense.expense_date >= start_date.date() if hasattr(start_date, "date") else start_date)
    if end_date:
        expense_q = expense_q.filter(Expense.expense_date <= end_date.date() if hasattr(end_date, "date") else end_date)
    total_expenses = sum((Decimal(str(e.amount)) for e in expense_q.all()), Decimal("0.00"))

    gross_profit = total_revenue - cogs
    estimated_net_profit = gross_profit - total_expenses

    today_revenue = sum(
        (Decimal(str(o.total_amount)) for o in Order.query.filter(eligible_orders_filter(), Order.created_at >= today_start).all()),
        Decimal("0.00"),
    )
    weekly_revenue = sum(
        (Decimal(str(o.total_amount)) for o in Order.query.filter(eligible_orders_filter(), Order.created_at >= week_start).all()),
        Decimal("0.00"),
    )
    monthly_revenue = sum(
        (Decimal(str(o.total_amount)) for o in Order.query.filter(eligible_orders_filter(), Order.created_at >= month_start).all()),
        Decimal("0.00"),
    )

    total_orders = Order.query.count()
    completed_orders = Order.query.filter(Order.order_status == "delivered").count()
    pending_orders = Order.query.filter(
        Order.order_status.in_(["pending", "confirmed", "processing", "customization_in_progress", "ready_to_ship"])
    ).count()
    cancelled_orders = Order.query.filter(Order.order_status.in_(["cancelled", "refunded"])).count()

    customer_role = Role.query.filter_by(name="customer").first()
    total_customers = User.query.filter_by(role_id=customer_role.id).count() if customer_role else User.query.count()
    total_products = Product.query.filter(Product.status != "archived").count()
    low_stock_products = (
        db.session.query(ProductVariant.product_id)
        .join(Product)
        .filter(Product.status == "active", ProductVariant.stock_quantity <= ProductVariant.low_stock_threshold)
        .distinct()
        .count()
    )

    return {
        "total_revenue": float(total_revenue),
        "today_revenue": float(today_revenue),
        "weekly_revenue": float(weekly_revenue),
        "monthly_revenue": float(monthly_revenue),
        "cogs": float(cogs),
        "gross_profit": float(gross_profit),
        "total_expenses": float(total_expenses),
        "estimated_net_profit": float(estimated_net_profit),
        "total_orders": total_orders,
        "completed_orders": completed_orders,
        "pending_orders": pending_orders,
        "cancelled_orders": cancelled_orders,
        "products_sold": units_sold,
        "total_customers": total_customers,
        "total_products": total_products,
        "low_stock_products": low_stock_products,
        "profit_note": "Estimated Net Profit = (Net Eligible Sales Revenue - COGS) - Recorded Operating Expenses. Distinct from audited accounting profit.",
    }


def get_charts_data() -> dict:
    now = utcnow()
    days_30_ago = (now - timedelta(days=29)).replace(hour=0, minute=0, second=0, microsecond=0)

    # 1. Daily Sales (last 30 days)
    recent_orders = Order.query.filter(eligible_orders_filter(), Order.created_at >= days_30_ago).all()
    daily_map = {}
    for offset in range(30):
        day = (days_30_ago + timedelta(days=offset)).strftime("%Y-%m-%d")
        daily_map[day] = 0.0
    for o in recent_orders:
        d_key = o.created_at.strftime("%Y-%m-%d")
        if d_key in daily_map:
            daily_map[d_key] = round(daily_map[d_key] + float(o.total_amount), 2)

    daily_sales = [{"date": k, "revenue": v} for k, v in daily_map.items()]

    # 2. Monthly Revenue (all recorded months, up to last 12)
    all_eligible = Order.query.filter(eligible_orders_filter()).order_by(Order.created_at.asc()).all()
    monthly_map = {}
    for o in all_eligible:
        m_key = o.created_at.strftime("%Y-%m")
        monthly_map[m_key] = round(monthly_map.get(m_key, 0.0) + float(o.total_amount), 2)
    monthly_revenue = [{"month": k, "revenue": v} for k, v in list(monthly_map.items())[-12:]]

    # 3. Best Selling Products
    best_sellers_rows = (
        db.session.query(
            OrderItem.product_name,
            func.sum(OrderItem.quantity).label("units"),
            func.sum(OrderItem.line_total).label("revenue"),
        )
        .join(Order, OrderItem.order_id == Order.id)
        .filter(eligible_orders_filter())
        .group_by(OrderItem.product_name)
        .order_by(func.sum(OrderItem.quantity).desc())
        .limit(8)
        .all()
    )
    best_selling = [
        {"name": r.product_name, "units": int(r.units or 0), "revenue": float(r.revenue or 0)}
        for r in best_sellers_rows
    ]

    # 4. Category-wise Sales
    cat_rows = (
        db.session.query(
            Category.name,
            func.sum(OrderItem.quantity).label("units"),
            func.sum(OrderItem.line_total).label("revenue"),
        )
        .join(Product, OrderItem.product_id == Product.id)
        .join(Category, Product.category_id == Category.id)
        .join(Order, OrderItem.order_id == Order.id)
        .filter(eligible_orders_filter())
        .group_by(Category.name)
        .order_by(func.sum(OrderItem.line_total).desc())
        .all()
    )
    category_sales = [
        {"category": r.name, "units": int(r.units or 0), "revenue": float(r.revenue or 0)}
        for r in cat_rows
    ]

    return {
        "daily_sales": daily_sales,
        "monthly_revenue": monthly_revenue,
        "best_selling_products": best_selling,
        "category_sales": category_sales,
    }
