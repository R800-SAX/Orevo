# OREVO — Premium Streetwear E-Commerce & Business Management Platform

**Tagline:** `WEAR YOUR IDENTITY.`

OREVO is a full-stack production-oriented streetwear e-commerce and business operations platform built with **Python Flask**, **MySQL**, **Bootstrap 5**, **Razorpay**, **Google Sheets API**, and **OpenPyXL**.

---

## Key Capabilities Implemented

- **Customer Storefront (20+ Pages):** Editorial homepage with **THE FIRST DROP** debut sample capsule, catalog filtering & sorting, new arrivals, collections, size-aware product details with Front/Back galleries & stock labels, live search, slide-over shopping bag, guest + authenticated cart merge, coupon engine (`OREVO10`), wishlist, checkout (Razorpay Test Mode + COD), order confirmation, account management, order history, order tracking, full **About** page (Story, Vision, Mission, `"WEAR YOUR IDENTITY."`), **Contact** page (`rajya.sax2004@gmail.com`, `+91 8000495747`, MySQL persistence), and store policies.
- **THE FIRST DROP Sample Capsule:** Includes provisional sample products `AFTER DARK – Washed Black Oversized Graphic Tee` (₹899) and `NO LIMITS – Vintage Cream Oversized Tee` (₹799) with Front/Back image switching, `S`–`XXL` sizing, and sample catalogue notices.
- **Empty Image Placeholders:** Any product or category without uploaded photos renders an intentional cream/beige/black **`COMING SOON`** (`OREVO — FIRST DROP`) placeholder without altering existing images.
- **Photorealistic Campaign & Lookbook Assets:** Includes web-optimized progressive JPEGs (`hero-editorial-campaign.jpg`, `lookbook-charcoal-front.jpg`, `lookbook-cream-back.jpg`, `lifestyle-street-cafe.jpg`) alongside studio product assets in `app/static/images/`.
- **Admin Console (17 Pages):** KPI dashboard with live MySQL + Razorpay + Google Sheets status strip, Chart.js analytics from live MySQL records, product & multi-image management, `S/M/L/XL/XXL` variant stock tracking, category management, order fulfillment & refund/cancellation stock restoration, customer directory, inventory transaction ledger, coupon management, business expense logging, gross/net profit analytics, **OREVO Business Records**, Google Sheets hub, Excel Export Center, **Integrations & DB Status** (`/admin/integrations`), and website settings.
- **MySQL Primary Source of Truth:** 24 normalized relational tables with primary/foreign keys, unique constraints, `DECIMAL(12, 2)` financial columns, row-level locking (`SELECT ... FOR UPDATE`) to prevent overselling, and Alembic migration `731564a980c9_initial_orevo_mysql_schema.py`.
- **Razorpay Demonstration Guard:** Strictly restricted to Test Mode (`rzp_test_*`). Live Mode keys (`rzp_live_*`) are blocked, and missing credentials display **`Pending Configuration`** on checkout and in `/admin/integrations` (never faking payment success).
- **Automated Google Sheets Mirror:** Non-blocking, idempotent queue-based synchronization across 6 worksheets (`ORDERS`, `CUSTOMERS`, `PRODUCTS AND INVENTORY`, `PAYMENTS`, `EXPENSES`, `SALES SUMMARY`) with automatic retries and sync logs.
- **Excel Export Center:** Formatted `.xlsx` downloads (`Orders.xlsx`, `Customers.xlsx`, `Products.xlsx`, `Inventory.xlsx`, `Payments.xlsx`, `Expenses.xlsx`, and multi-sheet `Complete_Business_Report.xlsx`) with INR currency formatting, frozen headers, auto-filters, auto-fit column widths, and date-range filtering.
- **Verified Test Suite:** All 10 `pytest` test cases in `tests/` pass against live MySQL (`orevo_test_db`), covering auth, RBAC, catalog, cart, coupons, COD & Razorpay HMAC verification, inventory locking & restoration, Google Sheets sync & retry, all 7 Excel exports, and all customer/admin page routes.

---

## Project Structure

```
OREVO/
├── app/
│   ├── __init__.py
│   ├── extensions.py
│   ├── seed.py
│   ├── models/
│   ├── routes/
│   ├── services/
│   │   ├── analytics_service.py
│   │   ├── google_sheets_service.py
│   │   ├── excel_export_service.py
│   │   ├── payment_service.py
│   │   ├── inventory_service.py
│   │   └── order_service.py
│   ├── utils/
│   ├── templates/
│   └── static/
│       ├── css/
│       ├── js/
│       ├── images/
│       └── uploads/
├── migrations/
├── tests/
├── config.py
├── run.py
├── requirements.txt
├── .env.example
├── .gitignore
└── README.md
```

---

## Local Windows Setup Instructions

### 1. Prerequisites
- Python 3.11+
- MySQL Server 8.0+ (running on `127.0.0.1:3306`)

### 2. Install Python Dependencies
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 3. Create MySQL Databases
Open MySQL Shell or MySQL Workbench and create the main and test databases:
```sql
CREATE DATABASE orevo_db CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE DATABASE orevo_test_db CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
```

### 4. Configure Environment Variables
Copy `.env.example` to `.env` and update your secrets:
```powershell
Copy-Item .env.example .env
```
Edit `.env`:
- Set `SECRET_KEY` to a strong random value
- Set `MYSQL_USER`, `MYSQL_PASSWORD`, `MYSQL_DB=orevo_db`, `MYSQL_TEST_DB=orevo_test_db`
- Set `DEFAULT_ADMIN_EMAIL` and `DEFAULT_ADMIN_PASSWORD`
- Set Razorpay test keys (`RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET`)
- Set Google Sheets variables (`GOOGLE_SERVICE_ACCOUNT_FILE`, `GOOGLE_SPREADSHEET_ID`)

### 5. Run Database Migrations & Seed Initial Catalog
```powershell
$env:FLASK_APP = "run.py"
flask db upgrade
flask seed-db
```
*(If running without existing `migrations/`, run `flask db init`, `flask db migrate -m "Initial OREVO schema"`, `flask db upgrade`, and `flask seed-db`.)*

### 6. Start the Application
```powershell
python run.py
```
- **Customer Storefront:** http://127.0.0.1:5000/
- **Admin Portal:** http://127.0.0.1:5000/admin/login

---

## Google Cloud & Google Sheets Setup Guide

Follow these steps to connect OREVO's automated live Google Sheets business records:

1. **Create a Google Cloud Project**
   - Go to [Google Cloud Console](https://console.cloud.google.com/).
   - Click **Select a project -> New Project**, name it `OREVO-Business-Records`, and click **Create**.
2. **Enable Google Sheets API**
   - Navigate to **APIs & Services -> Library**.
   - Search for **Google Sheets API** and click **Enable**.
3. **Enable Google Drive API**
   - Return to **APIs & Services -> Library**.
   - Search for **Google Drive API** and click **Enable**.
4. **Create a Service Account**
   - Go to **APIs & Services -> Credentials -> Create Credentials -> Service Account**.
   - Name it `orevo-sheets-sync` and click **Create and Continue -> Done**.
5. **Generate Service Account JSON Credentials**
   - Click on the newly created service account -> **Keys** tab -> **Add Key -> Create new key -> JSON**.
   - Save the downloaded file locally inside `OREVO/credentials/google-service-account.json`.
   - **NEVER commit this JSON file to Git** (it is already excluded in `.gitignore`).
6. **Share Your Google Spreadsheet with the Service Account**
   - Create a new Google Sheet (e.g., `OREVO Business Records`) in Google Drive.
   - Copy the **Spreadsheet ID** from the URL: `https://docs.google.com/spreadsheets/d/<SPREADSHEET_ID>/edit`.
   - Click **Share** on the spreadsheet, paste the service account's `client_email` (found inside the JSON file), grant **Editor** access, and click **Send**.
7. **Set Environment Variables**
   In `.env`:
   ```env
   GOOGLE_SERVICE_ACCOUNT_FILE=credentials/google-service-account.json
   GOOGLE_SPREADSHEET_ID=your_copied_spreadsheet_id
   GOOGLE_SYNC_ENABLED=true
   ```
8. **Test the Connection**
   - Log into `/admin/login` -> go to **Google Sheets** (`/admin/google-sheets`).
   - Click **Test Connection** to verify live authentication and spreadsheet access.
   - Click **Manual Full Sync** to automatically create all 6 worksheets (`ORDERS`, `CUSTOMERS`, `PRODUCTS AND INVENTORY`, `PAYMENTS`, `EXPENSES`, `SALES SUMMARY`) and populate initial records.

---

## Razorpay Integration Setup (Test Mode)

1. Sign up / log in to the [Razorpay Dashboard](https://dashboard.razorpay.com/) and switch to **Test Mode**.
2. Go to **Account & Settings -> API Keys -> Generate Test Key**.
3. Add `RAZORPAY_KEY_ID` and `RAZORPAY_KEY_SECRET` to `.env`.
4. Under **Webhooks**, add your server endpoint `/api/payments/webhook`, subscribe to `payment.captured`, `payment.failed`, `order.paid`, and `refund.processed`, and set `RAZORPAY_WEBHOOK_SECRET` in `.env`.

---

## Running Tests

Ensure `orevo_test_db` exists in MySQL and `.env` has valid MySQL credentials, then run:
```powershell
pytest -v
```

---

## Deploying OREVO on Render

OREVO includes a ready-to-deploy [`render.yaml`](render.yaml), [`Procfile`](Procfile), [`.python-version`](.python-version) (`3.12.4`), `ProxyFix` reverse-proxy handling, `gunicorn`, and a `/healthz` health check endpoint.

### 1. Provision an External MySQL 8 Database
Render natively hosts PostgreSQL rather than MySQL, so connect a managed cloud MySQL database (for example **Aiven for MySQL**, **TiDB Serverless**, or **Railway MySQL**):
1. Create a MySQL database named `orevo_db` (`utf8mb4`).
2. Copy its connection URI, e.g.:
   `mysql+pymysql://USER:PASSWORD@HOST:PORT/orevo_db`
   *(Standard `mysql://...` URIs and `ssl-mode=REQUIRED` parameters are automatically normalized for PyMySQL with SSL enabled via `MYSQL_SSL=true`.)*

### 2. Push the Project to GitHub
```powershell
git init
git add .
git commit -m "OREVO storefront and business management platform"
git branch -M main
git remote add origin https://github.com/<your-username>/orevo.git
git push -u origin main
```
*(Ensure `.env` and `credentials/` remain untracked — they are already excluded in `.gitignore`.)*

### 3. Deploy via Render Blueprint
1. Sign in to [Render](https://dashboard.render.com/) -> **New +** -> **Blueprint**.
2. Connect your GitHub `orevo` repository (`render.yaml` is detected automatically).
3. Fill in the prompted environment variables:
   - **`DATABASE_URL`**: Your managed MySQL URI (`mysql+pymysql://...`)
   - **`APP_BASE_URL`**: Your Render service URL (`https://orevo-storefront.onrender.com`)
   - **`DEFAULT_ADMIN_PASSWORD`**: Strong password for the seeded admin account
   - **`RAZORPAY_PAYMENT_LINK`**: `https://razorpay.me/@rajyawardhanorevo` (pre-filled)
   - Optional integrations (`RAZORPAY_KEY_ID` / `RAZORPAY_KEY_SECRET` / `RAZORPAY_WEBHOOK_SECRET`, `SMTP_*`, `WHATSAPP_*`, `GOOGLE_SPREADSHEET_ID`, `GOOGLE_SERVICE_ACCOUNT_JSON`, `GOOGLE_OAUTH_*`)
4. Click **Apply** — Render installs dependencies, runs `flask --app run db upgrade && flask --app run seed-db`, boots `gunicorn`, and checks `/healthz`.

> **Note on Persistent File Uploads:** Render Free Web Services use an ephemeral filesystem. For permanent retention of customer-uploaded custom tee designs on Render, attach a **Render Persistent Disk** (Starter plan or higher) and set `PERSISTENT_UPLOAD_DIR=/var/data/orevo_uploads`.

---

## Local Deployment Preparation

- Set `FLASK_ENV=production` and `SESSION_COOKIE_SECURE=true` behind HTTPS.
- Generate a cryptographically strong `SECRET_KEY`.
- Use a production WSGI server (`waitress-serve` on Windows or `gunicorn` on Linux).
- Run `flask db upgrade` during deployment before starting workers.
- Ensure `credentials/` and `.env` are mounted securely as runtime secrets, never baked into source control.
