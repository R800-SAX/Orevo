import os
import pytest
from app import create_app
from app.extensions import db
from app.seed import seed_initial_data


@pytest.fixture(scope="session")
def app():
    os.environ.setdefault("FLASK_ENV", "testing")
    application = create_app("testing")
    application.config.update(
        TESTING=True,
        WTF_CSRF_ENABLED=False,
        RAZORPAY_KEY_ID="rzp_test_orevo_key",
        RAZORPAY_KEY_SECRET="orevo_test_secret_12345",
        RAZORPAY_WEBHOOK_SECRET="orevo_webhook_secret_12345",
    )

    with application.app_context():
        db.drop_all()
        db.create_all()
        seed_initial_data()

    yield application

    with application.app_context():
        db.session.remove()
        db.drop_all()


@pytest.fixture(autouse=True)
def clean_transactional_data(app):
    """Ensure test isolation while preserving seeded catalog/roles."""
    yield
    with app.app_context():
        db.session.rollback()


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def admin_client(app):
    c = app.test_client()
    admin_email = os.environ.get("DEFAULT_ADMIN_EMAIL", "admin@orevo.in")
    admin_pwd = os.environ.get("DEFAULT_ADMIN_PASSWORD", "ChangeMe@123")
    res = c.post("/api/auth/login", json={"email": admin_email, "password": admin_pwd})
    assert res.status_code == 200
    return c
