from io import BytesIO
from openpyxl import load_workbook
from app.extensions import db
from app.models import Product, SyncQueue, SyncLog
from app.services import google_sheets_service as gs


class FakeValuesResource:
    def __init__(self, store):
        self.store = store

    def get(self, spreadsheetId, range):
        sheet_name = range.split("!")[0].strip("'")
        rows = self.store["sheets"].get(sheet_name, [])
        class Exec:
            def __init__(self, v): self._v = v
            def execute(self): return {"values": self._v}
        return Exec(rows)

    def clear(self, spreadsheetId, range, body):
        sheet_name = range.split("!")[0].strip("'")
        self.store["sheets"][sheet_name] = []
        class Exec:
            def execute(self): return {}
        return Exec()

    def update(self, spreadsheetId, range, valueInputOption, body):
        sheet_name = range.split("!")[0].strip("'")
        self.store["sheets"][sheet_name] = body.get("values", [])
        class Exec:
            def execute(self): return {}
        return Exec()


class FakeSpreadsheetsResource:
    def __init__(self, store):
        self.store = store
        self._values = FakeValuesResource(store)

    def values(self):
        return self._values

    def get(self, spreadsheetId):
        store = self.store
        class Exec:
            def execute(self):
                return {
                    "properties": {"title": "OREVO Test Spreadsheet"},
                    "sheets": [{"properties": {"title": t, "sheetId": idx}} for idx, t in enumerate(store["sheets"].keys())],
                }
        return Exec()

    def batchUpdate(self, spreadsheetId, body):
        for req in body.get("requests", []):
            title = req["addSheet"]["properties"]["title"]
            self.store["sheets"].setdefault(title, [])
        class Exec:
            def execute(self): return {}
        return Exec()


class FakeSheetsService:
    def __init__(self, store):
        self._ss = FakeSpreadsheetsResource(store)

    def spreadsheets(self):
        return self._ss


def test_expenses_profit_and_excel_exports(admin_client):
    # Create an expense
    exp_res = admin_client.post(
        "/api/admin/expenses",
        json={
            "expense_date": "2026-12-20",
            "category": "Printing",
            "description": "Screen printing batch 01",
            "vendor": "Mumbai Print Works",
            "amount": 3500,
            "payment_method": "UPI",
        },
    )
    assert exp_res.status_code == 201

    analytics = admin_client.get("/api/admin/analytics")
    assert analytics.status_code == 200
    summary = analytics.get_json()["summary"]
    assert summary["total_expenses"] >= 3500.0
    assert "estimated_net_profit" in summary

    # Test all 7 Excel exports
    for report_key in ["orders", "customers", "products", "inventory", "payments", "expenses", "complete"]:
        resp = admin_client.get(f"/api/admin/exports/{report_key}")
        assert resp.status_code == 200
        wb = load_workbook(BytesIO(resp.data))
        assert len(wb.sheetnames) >= 1
        if report_key == "complete":
            assert "Sales Summary" in wb.sheetnames
            assert "Orders" in wb.sheetnames
            assert "Expenses" in wb.sheetnames


def test_google_sheets_idempotent_sync_and_retry_and_e2e(app, client, admin_client, monkeypatch):
    fake_store = {"sheets": {}}
    fake_svc = FakeSheetsService(fake_store)

    monkeypatch.setattr(
        gs,
        "get_sheets_config",
        lambda: {
            "enabled": True,
            "service_account_file": "fake.json",
            "resolved_service_account_file": "fake.json",
            "credentials_exists": True,
            "spreadsheet_id": "test_sheet_123",
            "configured": True,
        },
    )
    monkeypatch.setattr(gs, "_build_services", lambda cfg=None: (fake_svc, None, "test_sheet_123"))

    # End-to-End Customer Workflow: Register -> Browse -> Add 2 products -> Checkout -> Sync -> Admin Dashboard -> Excel
    reg = client.post(
        "/api/auth/register",
        json={"full_name": "E2E Streetwear Buyer", "email": "e2e@orevo.in", "phone": "+91 9900112233", "password": "Password@123"},
    )
    assert reg.status_code == 201

    prods = client.get("/api/products").get_json()["products"]
    p1, p2 = prods[0], prods[1]

    assert client.post("/api/cart/add", json={"product_id": p1["id"], "size": "S", "quantity": 1}).status_code == 200
    assert client.post("/api/cart/add", json={"product_id": p2["id"], "size": "M", "quantity": 2}).status_code == 200

    order_res = client.post(
        "/api/orders/create",
        json={
            "full_name": "E2E Streetwear Buyer",
            "email": "e2e@orevo.in",
            "phone": "+91 9900112233",
            "address": "77 Tonk Road, Malviya Nagar",
            "city": "Jaipur",
            "state": "Rajasthan",
            "pin_code": "302017",
            "payment_method": "COD",
        },
    )
    assert order_res.status_code == 201
    order_number = order_res.get_json()["order"]["order_number"]

    # Verify multi-product order created 2 rows in ORDERS sheet (no duplicates)
    orders_rows = fake_store["sheets"]["ORDERS"]
    matching_order_rows = [r for r in orders_rows if r and r[0] == order_number]
    assert len(matching_order_rows) == 2

    # Run manual full sync twice -> verify duplicate prevention (row counts stay identical!)
    sync_1 = admin_client.post("/api/admin/sheets/sync")
    assert sync_1.status_code == 200
    count_after_1 = len(fake_store["sheets"]["ORDERS"])

    sync_2 = admin_client.post("/api/admin/sheets/sync")
    assert sync_2.status_code == 200
    assert len(fake_store["sheets"]["ORDERS"]) == count_after_1

    # Simulate failed sync queue task and verify retry succeeds
    with app.app_context():
        failed_task = SyncQueue(
            entity_type="summary",
            entity_id="global",
            action="refresh_summary",
            status="failed",
            retry_count=5,
            max_retries=5,
            last_error="Simulated outage",
        )
        db.session.add(failed_task)
        db.session.commit()
        task_id = failed_task.id

    retry_res = admin_client.post("/api/admin/sheets/retry")
    assert retry_res.status_code == 200
    with app.app_context():
        refreshed = db.session.get(SyncQueue, task_id)
        assert refreshed.status == "completed"
        assert SyncLog.query.filter_by(status="success").count() >= 1
