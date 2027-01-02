import json
import os
from datetime import timedelta
from flask import current_app
from app.extensions import db
from app.models import (
    Order,
    User,
    Role,
    Product,
    ProductVariant,
    Payment,
    Expense,
    SyncLog,
    SyncQueue,
    BusinessSetting,
)
from app.models.user import utcnow
from app.services.analytics_service import get_financial_summary

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

SHEET_HEADERS = {
    "ORDERS": [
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
    ],
    "CUSTOMERS": [
        "Customer ID",
        "Name",
        "Email",
        "Phone",
        "Registration Date",
        "Total Orders",
        "Total Spending",
        "Last Order Date",
    ],
    "PRODUCTS AND INVENTORY": [
        "Product ID",
        "SKU",
        "Product Name",
        "Category",
        "Size",
        "Cost Price",
        "Selling Price",
        "Available Stock",
        "Units Sold",
        "Product Status",
    ],
    "PAYMENTS": [
        "Transaction ID",
        "Order ID",
        "Payment Date",
        "Payment Method",
        "Amount",
        "Payment Status",
        "Payment Gateway",
    ],
    "EXPENSES": [
        "Expense ID",
        "Date",
        "Expense Category",
        "Description",
        "Vendor",
        "Amount",
        "Payment Method",
        "Notes",
    ],
    "SALES SUMMARY": [
        "Metric",
        "Value",
        "Currency / Unit",
        "Last Updated (UTC)",
    ],
}


def _get_setting(key: str, default: str = "") -> str:
    row = BusinessSetting.query.filter_by(setting_key=key).first()
    if row and row.setting_value is not None and str(row.setting_value).strip() != "":
        return str(row.setting_value).strip()
    return default


def _set_setting(key: str, value: str, description: str = None):
    row = BusinessSetting.query.filter_by(setting_key=key).first()
    if row:
        row.setting_value = value
    else:
        row = BusinessSetting(setting_key=key, setting_value=value, description=description)
        db.session.add(row)


def get_sheets_config() -> dict:
    sa_file = _get_setting(
        "google_service_account_file",
        current_app.config.get("GOOGLE_SERVICE_ACCOUNT_FILE", ""),
    )
    sa_json = (current_app.config.get("GOOGLE_SERVICE_ACCOUNT_JSON") or "").strip()
    spreadsheet_id = _get_setting(
        "google_spreadsheet_id",
        current_app.config.get("GOOGLE_SPREADSHEET_ID", ""),
    )
    enabled = current_app.config.get("GOOGLE_SYNC_ENABLED", True)
    setting_enabled = _get_setting("google_sync_enabled", "")
    if setting_enabled:
        enabled = setting_enabled.lower() == "true"

    resolved_sa = sa_file
    if sa_file and not os.path.isabs(sa_file):
        resolved_sa = os.path.abspath(os.path.join(current_app.root_path, "..", sa_file))

    has_file = bool(resolved_sa and os.path.isfile(resolved_sa))
    has_json = bool(sa_json and sa_json.startswith("{"))

    return {
        "enabled": enabled,
        "service_account_file": sa_file,
        "resolved_service_account_file": resolved_sa,
        "has_inline_json": has_json,
        "credentials_exists": has_file or has_json,
        "spreadsheet_id": spreadsheet_id,
        "configured": bool(enabled and (has_file or has_json) and spreadsheet_id),
    }


def _build_services(cfg: dict = None):
    cfg = cfg or get_sheets_config()
    if not cfg["credentials_exists"]:
        raise RuntimeError(
            "Google service account credentials not found. Set GOOGLE_SERVICE_ACCOUNT_FILE or GOOGLE_SERVICE_ACCOUNT_JSON."
        )
    if not cfg["spreadsheet_id"]:
        raise RuntimeError(
            "Google Spreadsheet ID not configured. Set GOOGLE_SPREADSHEET_ID."
        )

    from google.oauth2.service_account import Credentials
    from googleapiclient.discovery import build

    sa_json = (current_app.config.get("GOOGLE_SERVICE_ACCOUNT_JSON") or "").strip()
    if cfg.get("has_inline_json") and sa_json:
        creds = Credentials.from_service_account_info(json.loads(sa_json), scopes=SCOPES)
    else:
        creds = Credentials.from_service_account_file(
            cfg["resolved_service_account_file"], scopes=SCOPES
        )
    sheets_service = build("sheets", "v4", credentials=creds, cache_discovery=False)
    drive_service = build("drive", "v3", credentials=creds, cache_discovery=False)
    return sheets_service, drive_service, cfg["spreadsheet_id"]


def test_connection() -> dict:
    cfg = get_sheets_config()
    if not cfg["enabled"]:
        return {
            "connected": False,
            "configured": False,
            "status": "disabled",
            "message": "Google Sheets synchronization is currently disabled.",
            "spreadsheet_name": _get_setting("google_spreadsheet_name", "Not connected"),
            "spreadsheet_id": cfg["spreadsheet_id"],
        }
    if not cfg["credentials_exists"] or not cfg["spreadsheet_id"]:
        return {
            "connected": False,
            "configured": False,
            "status": "not_configured",
            "message": "Configure GOOGLE_SERVICE_ACCOUNT_FILE and GOOGLE_SPREADSHEET_ID to connect Google Sheets.",
            "spreadsheet_name": _get_setting("google_spreadsheet_name", "Not configured"),
            "spreadsheet_id": cfg["spreadsheet_id"],
        }

    try:
        sheets_svc, _, spreadsheet_id = _build_services(cfg)
        meta = sheets_svc.spreadsheets().get(spreadsheetId=spreadsheet_id).execute()
        title = meta.get("properties", {}).get("title", "OREVO Business Records")
        _set_setting("google_spreadsheet_name", title, "Connected Google Spreadsheet title")
        db.session.commit()
        return {
            "connected": True,
            "configured": True,
            "status": "connected",
            "message": f"Connected to '{title}'.",
            "spreadsheet_name": title,
            "spreadsheet_id": spreadsheet_id,
            "spreadsheet_url": f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/edit",
            "sheets": [s["properties"]["title"] for s in meta.get("sheets", [])],
        }
    except Exception as exc:
        return {
            "connected": False,
            "configured": True,
            "status": "error",
            "message": f"Connection failed: {exc}",
            "spreadsheet_name": _get_setting("google_spreadsheet_name", "Connection Error"),
            "spreadsheet_id": cfg["spreadsheet_id"],
        }


def ensure_worksheets_exist(sheets_svc, spreadsheet_id: str):
    meta = sheets_svc.spreadsheets().get(spreadsheetId=spreadsheet_id).execute()
    existing_titles = {s["properties"]["title"]: s["properties"]["sheetId"] for s in meta.get("sheets", [])}

    requests_batch = []
    for title in SHEET_HEADERS:
        if title not in existing_titles:
            requests_batch.append({"addSheet": {"properties": {"title": title}}})

    if requests_batch:
        sheets_svc.spreadsheets().batchUpdate(
            spreadsheetId=spreadsheet_id, body={"requests": requests_batch}
        ).execute()

    # Ensure header row on each sheet
    for title, headers in SHEET_HEADERS.items():
        range_ref = f"'{title}'!A1:Z1"
        res = sheets_svc.spreadsheets().values().get(
            spreadsheetId=spreadsheet_id, range=range_ref
        ).execute()
        values = res.get("values", [])
        if not values or values[0] != headers:
            sheets_svc.spreadsheets().values().update(
                spreadsheetId=spreadsheet_id,
                range=f"'{title}'!A1",
                valueInputOption="USER_ENTERED",
                body={"values": [headers]},
            ).execute()


def _read_sheet_rows(sheets_svc, spreadsheet_id: str, sheet_name: str) -> list:
    res = sheets_svc.spreadsheets().values().get(
        spreadsheetId=spreadsheet_id, range=f"'{sheet_name}'!A:Z"
    ).execute()
    return res.get("values", [])


def _write_full_sheet(sheets_svc, spreadsheet_id: str, sheet_name: str, rows: list):
    sheets_svc.spreadsheets().values().clear(
        spreadsheetId=spreadsheet_id, range=f"'{sheet_name}'!A:Z", body={}
    ).execute()
    payload = [SHEET_HEADERS[sheet_name]] + rows
    sheets_svc.spreadsheets().values().update(
        spreadsheetId=spreadsheet_id,
        range=f"'{sheet_name}'!A1",
        valueInputOption="USER_ENTERED",
        body={"values": payload},
    ).execute()


def _upsert_rows_by_key(
    sheets_svc,
    spreadsheet_id: str,
    sheet_name: str,
    key_matcher,
    new_rows: list,
):
    """
    Idempotent upsert on a worksheet: removes any existing rows matching `key_matcher(row)`
    and appends/updates with `new_rows` cleanly so duplicates are never created.
    """
    existing = _read_sheet_rows(sheets_svc, spreadsheet_id, sheet_name)
    headers = SHEET_HEADERS[sheet_name]
    body_rows = existing[1:] if len(existing) > 1 else []

    filtered = [r for r in body_rows if not key_matcher(r)]
    updated_body = filtered + new_rows
    if len(filtered) == len(body_rows) and not new_rows:
        return
    # If single key replacement & count matches, update in-place; otherwise rewrite cleanly without duplicates
    _write_full_sheet(sheets_svc, spreadsheet_id, sheet_name, updated_body)


# ---------------- ROW BUILDERS ----------------

def _order_rows(order: Order) -> list:
    full_addr = f"{order.shipping_address}, {order.city}, {order.state}"
    order_date = order.created_at.strftime("%Y-%m-%d %H:%M:%S") if order.created_at else ""
    rows = []
    for item in order.items:
        rows.append(
            [
                order.order_number,
                order_date,
                order.full_name,
                order.email,
                order.phone,
                item.product_name,
                item.sku,
                item.size,
                item.quantity,
                float(item.unit_price),
                float(order.discount_amount),
                float(order.shipping_charges),
                float(order.total_amount),
                order.payment_method,
                order.payment_status.upper(),
                order.order_status.upper(),
                full_addr,
                order.pin_code,
            ]
        )
    return rows


def _customer_row(user: User) -> list:
    orders = user.orders.order_by(Order.created_at.desc()).all()
    valid_orders = [o for o in orders if o.order_status not in ("cancelled", "refunded")]
    total_spending = float(sum((o.total_amount for o in valid_orders), 0))
    last_order_date = orders[0].created_at.strftime("%Y-%m-%d %H:%M:%S") if orders else ""
    return [
        str(user.id),
        user.full_name,
        user.email,
        user.phone or "",
        user.created_at.strftime("%Y-%m-%d %H:%M:%S") if user.created_at else "",
        len(orders),
        total_spending,
        last_order_date,
    ]


def _product_rows(product: Product) -> list:
    cat_name = product.category.name if product.category else ""
    rows = []
    for variant in product.variants:
        rows.append(
            [
                str(product.id),
                variant.sku,
                product.name,
                cat_name,
                variant.size,
                float(product.cost_price),
                float(product.effective_price),
                variant.stock_quantity,
                variant.units_sold,
                product.status.upper(),
            ]
        )
    return rows


def _payment_row(payment: Payment) -> list:
    p_date = (payment.paid_at or payment.created_at)
    return [
        payment.transaction_id,
        payment.order.order_number if payment.order else str(payment.order_id),
        p_date.strftime("%Y-%m-%d %H:%M:%S") if p_date else "",
        payment.payment_method,
        float(payment.amount),
        payment.status.upper(),
        payment.payment_gateway,
    ]


def _expense_row(expense: Expense) -> list:
    return [
        expense.expense_code,
        expense.expense_date.strftime("%Y-%m-%d") if expense.expense_date else "",
        expense.category,
        expense.description,
        expense.vendor or "",
        float(expense.amount),
        expense.payment_method,
        expense.notes or "",
    ]


def _sales_summary_rows() -> list:
    summary = get_financial_summary()
    ts = utcnow().strftime("%Y-%m-%d %H:%M:%S")
    return [
        ["Today's Revenue", summary["today_revenue"], "INR", ts],
        ["Weekly Revenue", summary["weekly_revenue"], "INR", ts],
        ["Monthly Revenue", summary["monthly_revenue"], "INR", ts],
        ["Total Revenue", summary["total_revenue"], "INR", ts],
        ["Total Orders", summary["total_orders"], "Orders", ts],
        ["Completed Orders", summary["completed_orders"], "Orders", ts],
        ["Cancelled Orders", summary["cancelled_orders"], "Orders", ts],
        ["Products Sold", summary["products_sold"], "Units", ts],
        ["Cost of Goods Sold (COGS)", summary["cogs"], "INR", ts],
        ["Estimated Gross Profit", summary["gross_profit"], "INR", ts],
        ["Total Expenses", summary["total_expenses"], "INR", ts],
        ["Estimated Net Profit", summary["estimated_net_profit"], "INR", ts],
    ]


# ---------------- QUEUE & SYNC OPERATIONS ----------------

def enqueue_sync_task(entity_type: str, entity_id, action: str = "upsert", payload: dict = None):
    cfg = get_sheets_config()
    if not cfg["enabled"]:
        return None

    entity_id_str = str(entity_id)
    existing = SyncQueue.query.filter_by(
        entity_type=entity_type,
        entity_id=entity_id_str,
        action=action,
        status="pending",
    ).first()
    if existing:
        if payload is not None:
            existing.payload_json = json.dumps(payload)
        db.session.commit()
        return existing

    task = SyncQueue(
        entity_type=entity_type,
        entity_id=entity_id_str,
        action=action,
        payload_json=json.dumps(payload) if payload else None,
        status="pending",
        max_retries=current_app.config.get("GOOGLE_SYNC_MAX_RETRIES", 5),
    )
    db.session.add(task)
    db.session.commit()
    return task


def _log_sync(sync_type: str, entity_type: str, entity_id, worksheet: str, status: str, count: int, message: str):
    db.session.add(
        SyncLog(
            sync_type=sync_type,
            entity_type=entity_type,
            entity_id=str(entity_id) if entity_id is not None else None,
            worksheet_name=worksheet,
            status=status,
            records_synced=count,
            message=message,
        )
    )


def _execute_task(sheets_svc, spreadsheet_id: str, task: SyncQueue, sync_type: str = "auto"):
    ensure_worksheets_exist(sheets_svc, spreadsheet_id)

    if task.entity_type == "order":
        order = db.session.get(Order, int(task.entity_id))
        if not order:
            return 0, "ORDERS"
        new_rows = _order_rows(order)
        _upsert_rows_by_key(
            sheets_svc,
            spreadsheet_id,
            "ORDERS",
            lambda r: len(r) > 0 and r[0] == order.order_number,
            new_rows,
        )
        return len(new_rows), "ORDERS"

    if task.entity_type == "customer":
        user = db.session.get(User, int(task.entity_id))
        if not user:
            return 0, "CUSTOMERS"
        row = _customer_row(user)
        _upsert_rows_by_key(
            sheets_svc,
            spreadsheet_id,
            "CUSTOMERS",
            lambda r: len(r) > 0 and r[0] == str(user.id),
            [row],
        )
        return 1, "CUSTOMERS"

    if task.entity_type == "product":
        product = db.session.get(Product, int(task.entity_id))
        if not product:
            return 0, "PRODUCTS AND INVENTORY"
        rows = _product_rows(product)
        _upsert_rows_by_key(
            sheets_svc,
            spreadsheet_id,
            "PRODUCTS AND INVENTORY",
            lambda r: len(r) > 0 and r[0] == str(product.id),
            rows,
        )
        return len(rows), "PRODUCTS AND INVENTORY"

    if task.entity_type == "payment":
        payment = db.session.get(Payment, int(task.entity_id))
        if not payment:
            return 0, "PAYMENTS"
        row = _payment_row(payment)
        _upsert_rows_by_key(
            sheets_svc,
            spreadsheet_id,
            "PAYMENTS",
            lambda r: len(r) > 0 and r[0] == payment.transaction_id,
            [row],
        )
        return 1, "PAYMENTS"

    if task.entity_type == "expense":
        expense = db.session.get(Expense, int(task.entity_id))
        if not expense:
            # Handle deleted expense via payload expense_code
            payload = json.loads(task.payload_json) if task.payload_json else {}
            code = payload.get("expense_code")
            if code:
                _upsert_rows_by_key(
                    sheets_svc,
                    spreadsheet_id,
                    "EXPENSES",
                    lambda r: len(r) > 0 and r[0] == code,
                    [],
                )
            return 0, "EXPENSES"
        row = _expense_row(expense)
        _upsert_rows_by_key(
            sheets_svc,
            spreadsheet_id,
            "EXPENSES",
            lambda r: len(r) > 0 and r[0] == expense.expense_code,
            [row],
        )
        return 1, "EXPENSES"

    if task.entity_type == "summary":
        rows = _sales_summary_rows()
        _write_full_sheet(sheets_svc, spreadsheet_id, "SALES SUMMARY", rows)
        return len(rows), "SALES SUMMARY"

    return 0, "UNKNOWN"


def process_sync_queue(limit: int = 30, sync_type: str = "auto") -> dict:
    cfg = get_sheets_config()
    now = utcnow()
    pending_tasks = (
        SyncQueue.query.filter(
            SyncQueue.status == "pending",
            (SyncQueue.next_retry_at.is_(None)) | (SyncQueue.next_retry_at <= now),
        )
        .order_by(SyncQueue.created_at.asc())
        .limit(limit)
        .all()
    )

    if not pending_tasks:
        return {"processed": 0, "succeeded": 0, "failed": 0, "skipped": 0}

    if not cfg["configured"]:
        # Leave tasks queued so admin can sync later once credentials are configured
        return {
            "processed": 0,
            "succeeded": 0,
            "failed": 0,
            "skipped": len(pending_tasks),
            "message": "Google Sheets not configured; tasks remain safely queued.",
        }

    try:
        sheets_svc, _, spreadsheet_id = _build_services(cfg)
    except Exception as exc:
        for task in pending_tasks:
            task.retry_count += 1
            task.last_error = str(exc)
            task.next_retry_at = now + timedelta(minutes=min(30, 2 ** task.retry_count))
            if task.retry_count >= task.max_retries:
                task.status = "failed"
            _log_sync(sync_type, task.entity_type, task.entity_id, "ALL", "failed", 0, str(exc))
        db.session.commit()
        return {"processed": len(pending_tasks), "succeeded": 0, "failed": len(pending_tasks), "error": str(exc)}

    succeeded = 0
    failed = 0
    for task in pending_tasks:
        task.status = "processing"
        db.session.flush()
        try:
            count, sheet_name = _execute_task(sheets_svc, spreadsheet_id, task, sync_type=sync_type)
            task.status = "completed"
            task.last_error = None
            _log_sync(sync_type, task.entity_type, task.entity_id, sheet_name, "success", count, "Synchronized")
            succeeded += 1
        except Exception as exc:
            task.retry_count += 1
            task.last_error = str(exc)
            task.next_retry_at = utcnow() + timedelta(minutes=min(30, 2 ** task.retry_count))
            task.status = "failed" if task.retry_count >= task.max_retries else "pending"
            _log_sync(sync_type, task.entity_type, task.entity_id, "UNKNOWN", "failed", 0, str(exc))
            failed += 1

    if succeeded > 0:
        _set_setting("last_google_sync_at", utcnow().isoformat(), "Timestamp of last successful Google Sheets sync")
    db.session.commit()
    return {"processed": len(pending_tasks), "succeeded": succeeded, "failed": failed}


def retry_failed_sync_tasks() -> dict:
    """Recover all failed AND pending queued sync tasks (deduplicating identical targets cleanly)."""
    queued = SyncQueue.query.filter(SyncQueue.status.in_(["failed", "pending"])).order_by(SyncQueue.created_at.asc()).all()
    seen = set()
    for t in queued:
        key = (t.entity_type, str(t.entity_id), t.action)
        if key in seen:
            t.status = "completed"
            t.last_error = None
            continue
        seen.add(key)
        t.status = "pending"
        t.retry_count = 0
        t.next_retry_at = None
    db.session.commit()
    return process_sync_queue(limit=500, sync_type="retry")


def full_manual_sync() -> dict:
    cfg = get_sheets_config()
    if not cfg["configured"]:
        _log_sync("manual", "all", "global", "ALL", "skipped", 0, "Google Sheets credentials/spreadsheet ID not configured.")
        db.session.commit()
        raise RuntimeError(
            "Google Sheets is not configured. Please set GOOGLE_SERVICE_ACCOUNT_FILE and GOOGLE_SPREADSHEET_ID."
        )

    sheets_svc, _, spreadsheet_id = _build_services(cfg)
    ensure_worksheets_exist(sheets_svc, spreadsheet_id)

    # 1. ORDERS
    all_orders = Order.query.order_by(Order.created_at.desc()).all()
    order_rows = []
    for o in all_orders:
        order_rows.extend(_order_rows(o))
    _write_full_sheet(sheets_svc, spreadsheet_id, "ORDERS", order_rows)
    _log_sync("manual", "order", "all", "ORDERS", "success", len(order_rows), "Full sync completed")

    # 2. CUSTOMERS
    customer_role = Role.query.filter_by(name="customer").first()
    users = User.query.filter_by(role_id=customer_role.id).all() if customer_role else User.query.all()
    customer_rows = [_customer_row(u) for u in users]
    _write_full_sheet(sheets_svc, spreadsheet_id, "CUSTOMERS", customer_rows)
    _log_sync("manual", "customer", "all", "CUSTOMERS", "success", len(customer_rows), "Full sync completed")

    # 3. PRODUCTS AND INVENTORY
    products = Product.query.order_by(Product.id.asc()).all()
    product_rows = []
    for p in products:
        product_rows.extend(_product_rows(p))
    _write_full_sheet(sheets_svc, spreadsheet_id, "PRODUCTS AND INVENTORY", product_rows)
    _log_sync("manual", "product", "all", "PRODUCTS AND INVENTORY", "success", len(product_rows), "Full sync completed")

    # 4. PAYMENTS
    payments = Payment.query.order_by(Payment.created_at.desc()).all()
    payment_rows = [_payment_row(p) for p in payments]
    _write_full_sheet(sheets_svc, spreadsheet_id, "PAYMENTS", payment_rows)
    _log_sync("manual", "payment", "all", "PAYMENTS", "success", len(payment_rows), "Full sync completed")

    # 5. EXPENSES
    expenses = Expense.query.order_by(Expense.expense_date.desc()).all()
    expense_rows = [_expense_row(e) for e in expenses]
    _write_full_sheet(sheets_svc, spreadsheet_id, "EXPENSES", expense_rows)
    _log_sync("manual", "expense", "all", "EXPENSES", "success", len(expense_rows), "Full sync completed")

    # 6. SALES SUMMARY
    summary_rows = _sales_summary_rows()
    _write_full_sheet(sheets_svc, spreadsheet_id, "SALES SUMMARY", summary_rows)
    _log_sync("manual", "summary", "all", "SALES SUMMARY", "success", len(summary_rows), "Full sync completed")

    # Mark pending queue tasks completed since full sync covers current state
    SyncQueue.query.filter(SyncQueue.status.in_(["pending", "failed"])).update({"status": "completed"})
    _set_setting("last_google_sync_at", utcnow().isoformat(), "Timestamp of last successful Google Sheets sync")
    db.session.commit()

    return {
        "orders_rows": len(order_rows),
        "customers_rows": len(customer_rows),
        "products_rows": len(product_rows),
        "payments_rows": len(payment_rows),
        "expenses_rows": len(expense_rows),
        "summary_rows": len(summary_rows),
    }


def get_sync_status_summary() -> dict:
    cfg = get_sheets_config()
    pending_count = SyncQueue.query.filter_by(status="pending").count()
    failed_count = SyncQueue.query.filter_by(status="failed").count()
    last_sync_at = _get_setting("last_google_sync_at", "")
    spreadsheet_name = _get_setting("google_spreadsheet_name", "OREVO Business Records")
    recent_logs = [l.to_dict() for l in SyncLog.query.order_by(SyncLog.created_at.desc()).limit(25).all()]
    queue_items = [q.to_dict() for q in SyncQueue.query.filter(SyncQueue.status.in_(["pending", "failed"])).order_by(SyncQueue.created_at.desc()).limit(25).all()]

    return {
        "configured": cfg["configured"],
        "enabled": cfg["enabled"],
        "credentials_exists": cfg["credentials_exists"],
        "spreadsheet_id": cfg["spreadsheet_id"],
        "spreadsheet_name": spreadsheet_name,
        "spreadsheet_url": f"https://docs.google.com/spreadsheets/d/{cfg['spreadsheet_id']}/edit" if cfg["spreadsheet_id"] else None,
        "last_sync_at": last_sync_at or None,
        "pending_count": pending_count,
        "failed_count": failed_count,
        "recent_logs": recent_logs,
        "queue_items": queue_items,
    }
