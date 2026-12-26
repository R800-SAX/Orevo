from io import BytesIO
from datetime import datetime, date
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
from app.models import (
    Order,
    User,
    Role,
    Product,
    ProductVariant,
    Payment,
    Expense,
)
from app.services.analytics_service import get_financial_summary


HEADER_FILL = PatternFill(start_color="141414", end_color="141414", fill_type="solid")
HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="F6F3EC")
ALT_ROW_FILL = PatternFill(start_color="F9F7F2", end_color="F9F7F2", fill_type="solid")
BODY_FONT = Font(name="Calibri", size=10, color="1E1E1E")
BOLD_FONT = Font(name="Calibri", size=10, bold=True, color="141414")
THIN_BORDER = Border(
    left=Side(style="thin", color="E2DDD4"),
    right=Side(style="thin", color="E2DDD4"),
    top=Side(style="thin", color="E2DDD4"),
    bottom=Side(style="thin", color="E2DDD4"),
)
INR_FORMAT = '₹#,##0.00'
DATE_FORMAT = 'yyyy-mm-dd'
DATETIME_FORMAT = 'yyyy-mm-dd hh:mm'


def _parse_dates(start_date_str: str = None, end_date_str: str = None):
    start_dt = None
    end_dt = None
    if start_date_str:
        start_dt = datetime.strptime(start_date_str.strip(), "%Y-%m-%d")
    if end_date_str:
        end_dt = datetime.strptime(end_date_str.strip(), "%Y-%m-%d").replace(hour=23, minute=59, second=59)
    return start_dt, end_dt


def _style_worksheet(ws, headers: list, rows: list, currency_cols: set = None, date_cols: set = None):
    currency_cols = currency_cols or set()
    date_cols = date_cols or set()

    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="left", vertical="center")
        cell.border = THIN_BORDER
    ws.row_dimensions[1].height = 24

    for r_idx, row_data in enumerate(rows, start=2):
        ws.append(row_data)
        for c_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=r_idx, column=c_idx)
            cell.font = BODY_FONT
            cell.border = THIN_BORDER
            if r_idx % 2 == 1:
                cell.fill = ALT_ROW_FILL
            if c_idx in currency_cols and isinstance(cell.value, (int, float)):
                cell.number_format = INR_FORMAT
                cell.alignment = Alignment(horizontal="right", vertical="center")
            elif c_idx in date_cols and isinstance(cell.value, (datetime, date)):
                cell.number_format = DATETIME_FORMAT if isinstance(cell.value, datetime) else DATE_FORMAT
                cell.alignment = Alignment(horizontal="left", vertical="center")
            else:
                cell.alignment = Alignment(horizontal="left", vertical="center")

    # Freeze header & add auto-filter
    ws.freeze_panes = "A2"
    last_col_letter = get_column_letter(len(headers))
    last_row = max(1, len(rows) + 1)
    ws.auto_filter.ref = f"A1:{last_col_letter}{last_row}"

    # Auto-calculate column widths
    for col_idx, header in enumerate(headers, start=1):
        max_len = len(str(header))
        for row_data in rows:
            val = row_data[col_idx - 1] if col_idx - 1 < len(row_data) else ""
            val_len = len(str(val or ""))
            if val_len > max_len:
                max_len = val_len
        ws.column_dimensions[get_column_letter(col_idx)].width = min(max(max_len + 4, 12), 45)


def _orders_sheet_data(start_dt=None, end_dt=None):
    headers = [
        "Order ID",
        "Order Date",
        "Customer Name",
        "Customer Email",
        "Phone",
        "Product Name",
        "SKU",
        "Size",
        "Quantity",
        "Unit Price",
        "Discount",
        "Shipping Charges",
        "Final Amount",
        "Payment Method",
        "Payment Status",
        "Order Status",
        "Shipping Address",
        "PIN Code",
    ]
    q = Order.query
    if start_dt:
        q = q.filter(Order.created_at >= start_dt)
    if end_dt:
        q = q.filter(Order.created_at <= end_dt)
    orders = q.order_by(Order.created_at.desc()).all()

    rows = []
    for o in orders:
        addr = f"{o.shipping_address}, {o.city}, {o.state}"
        for item in o.items:
            rows.append(
                [
                    o.order_number,
                    o.created_at,
                    o.full_name,
                    o.email,
                    o.phone,
                    item.product_name,
                    item.sku,
                    item.size,
                    item.quantity,
                    float(item.unit_price),
                    float(o.discount_amount),
                    float(o.shipping_charges),
                    float(o.total_amount),
                    o.payment_method,
                    o.payment_status.upper(),
                    o.order_status.upper(),
                    addr,
                    o.pin_code,
                ]
            )
    return headers, rows, {10, 11, 12, 13}, {2}


def _customers_sheet_data(start_dt=None, end_dt=None):
    headers = [
        "Customer ID",
        "Name",
        "Email",
        "Phone",
        "Registration Date",
        "Total Orders",
        "Total Spending",
        "Last Order Date",
    ]
    customer_role = Role.query.filter_by(name="customer").first()
    q = User.query.filter_by(role_id=customer_role.id) if customer_role else User.query
    if start_dt:
        q = q.filter(User.created_at >= start_dt)
    if end_dt:
        q = q.filter(User.created_at <= end_dt)
    users = q.order_by(User.created_at.desc()).all()

    rows = []
    for u in users:
        orders = u.orders.order_by(Order.created_at.desc()).all()
        valid_orders = [o for o in orders if o.order_status not in ("cancelled", "refunded")]
        total_spending = float(sum((o.total_amount for o in valid_orders), 0))
        last_order = orders[0].created_at if orders else None
        rows.append(
            [
                u.id,
                u.full_name,
                u.email,
                u.phone or "",
                u.created_at,
                len(orders),
                total_spending,
                last_order,
            ]
        )
    return headers, rows, {7}, {5, 8}


def _products_sheet_data(start_dt=None, end_dt=None):
    headers = [
        "Product ID",
        "SKU",
        "Product Name",
        "Category",
        "Cost Price",
        "Selling Price",
        "Discount Price",
        "Total Stock",
        "Status",
        "Featured",
        "Created Date",
    ]
    q = Product.query
    if start_dt:
        q = q.filter(Product.created_at >= start_dt)
    if end_dt:
        q = q.filter(Product.created_at <= end_dt)
    products = q.order_by(Product.created_at.desc()).all()
    rows = [
        [
            p.id,
            p.sku,
            p.name,
            p.category.name if p.category else "",
            float(p.cost_price),
            float(p.selling_price),
            float(p.discount_price) if p.discount_price is not None else None,
            p.total_stock,
            p.status.upper(),
            "YES" if p.is_featured else "NO",
            p.created_at,
        ]
        for p in products
    ]
    return headers, rows, {5, 6, 7}, {11}


def _inventory_sheet_data():
    headers = [
        "Product ID",
        "SKU",
        "Product Name",
        "Category",
        "Size",
        "Cost Price",
        "Selling Price",
        "Available Stock",
        "Low Stock Threshold",
        "Units Sold",
        "Product Status",
    ]
    variants = ProductVariant.query.join(Product).order_by(Product.id.asc(), ProductVariant.id.asc()).all()
    rows = [
        [
            v.product_id,
            v.sku,
            v.product.name if v.product else "",
            v.product.category.name if v.product and v.product.category else "",
            v.size,
            float(v.product.cost_price) if v.product else 0.0,
            float(v.product.effective_price) if v.product else 0.0,
            v.stock_quantity,
            v.low_stock_threshold,
            v.units_sold,
            v.product.status.upper() if v.product else "",
        ]
        for v in variants
    ]
    return headers, rows, {6, 7}, set()


def _payments_sheet_data(start_dt=None, end_dt=None):
    headers = [
        "Transaction ID",
        "Order ID",
        "Payment Date",
        "Payment Method",
        "Amount",
        "Payment Status",
        "Payment Gateway",
        "Razorpay Payment ID",
    ]
    q = Payment.query
    if start_dt:
        q = q.filter(Payment.created_at >= start_dt)
    if end_dt:
        q = q.filter(Payment.created_at <= end_dt)
    payments = q.order_by(Payment.created_at.desc()).all()
    rows = [
        [
            p.transaction_id,
            p.order.order_number if p.order else str(p.order_id),
            p.paid_at or p.created_at,
            p.payment_method,
            float(p.amount),
            p.status.upper(),
            p.payment_gateway,
            p.razorpay_payment_id or "",
        ]
        for p in payments
    ]
    return headers, rows, {5}, {3}


def _expenses_sheet_data(start_dt=None, end_dt=None):
    headers = [
        "Expense ID",
        "Date",
        "Expense Category",
        "Description",
        "Vendor",
        "Amount",
        "Payment Method",
        "Notes",
    ]
    q = Expense.query
    if start_dt:
        q = q.filter(Expense.expense_date >= start_dt.date())
    if end_dt:
        q = q.filter(Expense.expense_date <= end_dt.date())
    expenses = q.order_by(Expense.expense_date.desc()).all()
    rows = [
        [
            e.expense_code,
            e.expense_date,
            e.category,
            e.description,
            e.vendor or "",
            float(e.amount),
            e.payment_method,
            e.notes or "",
        ]
        for e in expenses
    ]
    return headers, rows, {6}, {2}


def _summary_sheet_data(start_dt=None, end_dt=None):
    summary = get_financial_summary(start_date=start_dt, end_date=end_dt)
    headers = ["Business Metric", "Value", "Notes"]
    rows = [
        ["Today's Revenue", summary["today_revenue"], "Eligible orders placed today (INR)"],
        ["Weekly Revenue (7 Days)", summary["weekly_revenue"], "Eligible orders in past 7 days (INR)"],
        ["Monthly Revenue", summary["monthly_revenue"], "Eligible orders in current month (INR)"],
        ["Net Sales Revenue (Filtered)", summary["total_revenue"], "Total eligible sales revenue (INR)"],
        ["Cost of Goods Sold (COGS)", summary["cogs"], "Cost price x Units sold (INR)"],
        ["Estimated Gross Profit", summary["gross_profit"], "Net Sales Revenue - COGS (INR)"],
        ["Recorded Operating Expenses", summary["total_expenses"], "Sum of logged business expenses (INR)"],
        ["Estimated Net Profit", summary["estimated_net_profit"], "Gross Profit - Operating Expenses (INR)"],
        ["Total Orders", summary["total_orders"], "All orders placed"],
        ["Completed Orders", summary["completed_orders"], "Delivered orders"],
        ["Pending / In-Progress Orders", summary["pending_orders"], "Pending, confirmed, or processing"],
        ["Cancelled / Refunded Orders", summary["cancelled_orders"], "Cancelled or refunded orders"],
        ["Total Products Sold (Units)", summary["products_sold"], "Units sold in eligible orders"],
        ["Total Registered Customers", summary["total_customers"], "Active customer accounts"],
    ]
    return headers, rows, {2}, set()


def generate_excel_report(report_type: str, start_date: str = None, end_date: str = None) -> tuple[BytesIO, str]:
    start_dt, end_dt = _parse_dates(start_date, end_date)
    wb = Workbook()
    default_ws = wb.active

    report_type = report_type.strip().lower()
    if report_type == "orders":
        default_ws.title = "Orders"
        _style_worksheet(default_ws, *_orders_sheet_data(start_dt, end_dt))
        filename = "Orders.xlsx"
    elif report_type == "customers":
        default_ws.title = "Customers"
        _style_worksheet(default_ws, *_customers_sheet_data(start_dt, end_dt))
        filename = "Customers.xlsx"
    elif report_type == "products":
        default_ws.title = "Products"
        _style_worksheet(default_ws, *_products_sheet_data(start_dt, end_dt))
        filename = "Products.xlsx"
    elif report_type == "inventory":
        default_ws.title = "Inventory"
        _style_worksheet(default_ws, *_inventory_sheet_data())
        filename = "Inventory.xlsx"
    elif report_type == "payments":
        default_ws.title = "Payments"
        _style_worksheet(default_ws, *_payments_sheet_data(start_dt, end_dt))
        filename = "Payments.xlsx"
    elif report_type == "expenses":
        default_ws.title = "Expenses"
        _style_worksheet(default_ws, *_expenses_sheet_data(start_dt, end_dt))
        filename = "Expenses.xlsx"
    elif report_type in ("complete", "complete_business_report"):
        default_ws.title = "Sales Summary"
        _style_worksheet(default_ws, *_summary_sheet_data(start_dt, end_dt))

        sheets = [
            ("Orders", _orders_sheet_data(start_dt, end_dt)),
            ("Customers", _customers_sheet_data(start_dt, end_dt)),
            ("Products", _products_sheet_data(start_dt, end_dt)),
            ("Inventory", _inventory_sheet_data()),
            ("Payments", _payments_sheet_data(start_dt, end_dt)),
            ("Expenses", _expenses_sheet_data(start_dt, end_dt)),
        ]
        for title, data_tuple in sheets:
            ws = wb.create_sheet(title=title)
            _style_worksheet(ws, *data_tuple)
        filename = "Complete_Business_Report.xlsx"
    else:
        raise ValueError(f"Unknown Excel report type: {report_type}")

    stream = BytesIO()
    wb.save(stream)
    stream.seek(0)
    return stream, filename
