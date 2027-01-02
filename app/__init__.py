import logging
import os
from flask import Flask, request, jsonify, render_template, session
from flask_login import current_user, logout_user
from flask_wtf.csrf import generate_csrf
from werkzeug.middleware.proxy_fix import ProxyFix
from config import config_by_name
from app.extensions import db, migrate, login_manager, csrf


def create_app(config_name: str = None) -> Flask:
    if not config_name:
        config_name = os.environ.get("FLASK_ENV", "development")
    cfg_class = config_by_name.get(config_name, config_by_name["development"])

    app = Flask(__name__)
    app.config.from_object(cfg_class)
    if not app.config.get("TESTING"):
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=1)
        if not app.logger.handlers:
            handler = logging.StreamHandler()
            handler.setLevel(logging.INFO)
            app.logger.addHandler(handler)
        app.logger.setLevel(logging.INFO)

    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
    os.makedirs(os.path.join(app.root_path, "static", "images"), exist_ok=True)

    # Initialize Extensions
    db.init_app(app)
    migrate.init_app(app, db)
    login_manager.init_app(app)
    csrf.init_app(app)

    from app.models import User, BusinessSetting, UserSession
    from app.models.user import utcnow

    @login_manager.user_loader
    def load_user(user_id):
        try:
            return db.session.get(User, int(user_id))
        except Exception:
            db.session.rollback()
            return None

    @app.before_request
    def validate_active_user_session():
        if current_user.is_authenticated:
            sid = session.get("orevo_sid")
            if sid:
                sess_row = UserSession.query.filter_by(session_token=sid).first()
                if not sess_row or not sess_row.is_active or sess_row.expires_at < utcnow():
                    logout_user()
                    session.pop("orevo_sid", None)
                else:
                    # Update last_seen at most every 5 minutes to avoid excessive writes
                    if (utcnow() - sess_row.last_seen_at).total_seconds() > 300:
                        sess_row.last_seen_at = utcnow()
                        db.session.commit()

    @login_manager.unauthorized_handler
    def handle_unauthorized():
        if request.path.startswith("/api/"):
            return jsonify({"error": "Authentication required."}), 401
        if request.path.startswith("/admin"):
            from flask import redirect, url_for
            return redirect(url_for("web.admin_login", next=request.full_path))
        from flask import redirect, url_for
        return redirect(url_for("web.login_page", next=request.full_path))

    # Register Blueprints
    from app.routes.auth import auth_bp
    from app.routes.products import products_bp
    from app.routes.cart import cart_bp
    from app.routes.orders import orders_bp
    from app.routes.payments import payments_bp
    from app.routes.admin_api import admin_api_bp
    from app.routes.custom_bulk import custom_bulk_bp
    from app.routes.web import web_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(products_bp)
    app.register_blueprint(cart_bp)
    app.register_blueprint(orders_bp)
    app.register_blueprint(payments_bp)
    app.register_blueprint(admin_api_bp)
    app.register_blueprint(custom_bulk_bp)
    app.register_blueprint(web_bp)

    # Global Context Processor
    @app.context_processor
    def inject_globals():
        announcement = "INTRODUCING OREVO — NEW ERA OF STREETWEAR"
        support_email = "rajya.sax2004@gmail.com"
        support_phone = "+91 8000495747"
        instagram_url = "https://www.instagram.com/orevo.wear?lqvp=c2M0YTRicmd0NTQy"
        try:
            settings = {r.setting_key: r.setting_value for r in BusinessSetting.query.all() if r.setting_value}
            announcement = settings.get("announcement_text", announcement)
            support_email = settings.get("support_email", support_email)
            support_phone = settings.get("support_phone", support_phone)
            instagram_url = settings.get("instagram_url", instagram_url)
        except Exception:
            pass
        return {
            "csrf_token_value": generate_csrf,
            "announcement_text": announcement,
            "support_email": support_email,
            "support_phone": support_phone,
            "instagram_url": instagram_url,
            "currency_symbol": app.config.get("CURRENCY_SYMBOL", "₹"),
            "google_oauth_configured": bool(
                (app.config.get("GOOGLE_OAUTH_CLIENT_ID") or "").strip()
                and (app.config.get("GOOGLE_OAUTH_CLIENT_SECRET") or "").strip()
            ),
        }

    # Security Headers
    @app.after_request
    def apply_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response

    # Error Handlers
    @app.errorhandler(400)
    def bad_request(err):
        if request.path.startswith("/api/"):
            return jsonify({"error": str(err)}), 400
        return render_template("store/error.html", code=400, title="Bad Request", message="The request could not be processed."), 400

    @app.errorhandler(403)
    def forbidden(err):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Access forbidden."}), 403
        return render_template("store/error.html", code=403, title="Access Denied", message="You do not have permission to view this page."), 403

    @app.errorhandler(404)
    def not_found(err):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Resource not found."}), 404
        return render_template("store/error.html", code=404, title="Page Not Found", message="The streetwear piece or page you're looking for doesn't exist."), 404

    @app.errorhandler(413)
    def payload_too_large(err):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Uploaded file exceeds 10 MB limit."}), 413
        return render_template("store/error.html", code=413, title="File Too Large", message="Uploaded file exceeds 10 MB."), 413

    def _db_diag():
        source = (
            "DATABASE_URL"
            if os.environ.get("DATABASE_URL")
            else (
                f"MYSQL_HOST ({os.environ.get('MYSQL_HOST')})"
                if os.environ.get("MYSQL_HOST")
                else "default_localhost (no DATABASE_URL or MYSQL_HOST set)"
            )
        )
        scheme_err = os.environ.get("OREVO_DB_SCHEME_ERROR")
        if scheme_err:
            return False, source, scheme_err
        try:
            from sqlalchemy import text
            db.session.execute(text("SELECT 1"))
            return True, source, None
        except Exception as exc:
            db.session.rollback()
            err_txt = f"{type(exc).__name__}: {str(exc).splitlines()[0][:240]}"
            return False, source, err_txt

    @app.errorhandler(500)
    def internal_error(err):
        app.logger.exception("Unhandled 500 error: %s", err)
        db.session.rollback()
        ok, source, db_err = _db_diag()
        if not ok:
            title = "Database Connection Pending"
            db_msg = (
                f"MySQL database is not connected ({source}). {db_err} "
                "— Set a valid MySQL DATABASE_URL (and MYSQL_SSL=true for cloud MySQL) in Render Environment Variables."
            )
        else:
            title = "Server Error"
            db_msg = f"Unexpected server error ({type(err).__name__}): {str(err).splitlines()[0][:200]}"

        if request.path.startswith("/api/"):
            return jsonify({"error": db_msg}), 500
        return render_template("store/error.html", code=500, title=title, message=db_msg), 500

    # CLI Commands & Health Check
    @app.route("/healthz")
    def healthz():
        ok, source, db_err = _db_diag()
        payload = {
            "status": "ok",
            "service": "orevo",
            "database": "connected" if ok else "pending_configuration",
            "connection_source": source,
        }
        if db_err:
            payload["database_error"] = db_err
        if _startup_migration_error:
            payload["migration_error"] = _startup_migration_error
        return jsonify(payload), 200

    @app.cli.command("init-db")
    def init_db_command():
        """Create tables and seed initial OREVO data."""
        db.create_all()
        from app.seed import seed_initial_data
        seed_initial_data()
        print("OREVO database initialized and seeded.")

    @app.cli.command("seed-db")
    def seed_db_command():
        """Seed roles, admin user, categories, and initial streetwear products."""
        from app.seed import seed_initial_data
        seed_initial_data()
        print("OREVO seed data applied.")

    @app.cli.command("sync-sheets")
    def sync_sheets_command():
        """Process all pending and failed Google Sheets sync queue items."""
        from app.services.google_sheets_service import retry_failed_sync_tasks
        res = retry_failed_sync_tasks()
        print("Google Sheets queue recovery result:", res)

    @app.cli.command("setup-mysql")
    def setup_mysql_command():
        """Create local MySQL databases (orevo_db & orevo_test_db), tables, and initial seed data."""
        import pymysql
        host = os.environ.get("MYSQL_HOST") or os.environ.get("DB_HOST", "127.0.0.1")
        port = int(os.environ.get("MYSQL_PORT") or os.environ.get("DB_PORT", "3306"))
        user = os.environ.get("MYSQL_USER") or os.environ.get("DB_USER", "root")
        password = os.environ.get("MYSQL_PASSWORD") or os.environ.get("DB_PASSWORD", "")
        main_db = os.environ.get("MYSQL_DB") or os.environ.get("DB_NAME", "orevo_db")
        test_db = os.environ.get("MYSQL_TEST_DB", "orevo_test_db")

        conn = pymysql.connect(host=host, port=port, user=user, password=password, charset="utf8mb4")
        try:
            with conn.cursor() as cur:
                cur.execute(f"CREATE DATABASE IF NOT EXISTS `{main_db}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;")
                cur.execute(f"CREATE DATABASE IF NOT EXISTS `{test_db}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;")
            conn.commit()
        finally:
            conn.close()

        db.create_all()
        from app.seed import seed_initial_data
        seed_initial_data()
        print(f"MySQL databases '{main_db}' & '{test_db}' initialized and seeded.")

    return app


_wsgi_app = None
_startup_migration_error = None


def __getattr__(name):
    """Support Render's default `gunicorn app:app` WSGI entrypoint lazily."""
    global _wsgi_app, _startup_migration_error
    if name == "app":
        if _wsgi_app is None:
            env_name = os.environ.get("FLASK_ENV", "production")
            application = create_app(env_name)
            if env_name != "testing":
                with application.app_context():
                    try:
                        from flask_migrate import upgrade as _migrate_upgrade
                        migrations_dir = os.path.join(os.path.dirname(application.root_path), "migrations")
                        _migrate_upgrade(directory=migrations_dir)
                        from app.seed import seed_initial_data
                        seed_initial_data()
                        _startup_migration_error = None
                    except Exception as exc:
                        _startup_migration_error = f"{type(exc).__name__}: {str(exc).splitlines()[0][:240]}"
                        application.logger.warning(f"Startup migration/seed skipped: {exc}")
            _wsgi_app = application
        return _wsgi_app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
