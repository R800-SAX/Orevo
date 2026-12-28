import secrets
from urllib.parse import urlencode
import requests as http_requests
from flask import Blueprint, request, jsonify, current_app, redirect, url_for, session
from flask_login import login_user, logout_user, login_required, current_user
from app.extensions import db
from app.models import (
    User,
    Role,
    Address,
    Cart,
    UserSession,
    CustomerNotification,
)
from app.models.user import utcnow
from app.services.auth_service import (
    get_google_oauth_status,
    create_user_session,
    revoke_current_user_session,
    issue_email_verification,
    verify_email_token_or_otp,
    issue_phone_verification_otp,
    verify_phone_otp,
    issue_password_reset,
    reset_password_with_token_or_otp,
    link_verified_guest_orders,
)
from app.services.otp_service import get_otp_services_status
from app.utils.security import is_valid_email, is_valid_phone, is_valid_pin_code, rate_limit, log_audit

auth_bp = Blueprint("auth", __name__, url_prefix="/api/auth")


def _merge_guest_cart_into_user(user: User, guest_token: str):
    if not guest_token:
        return
    guest_cart = Cart.query.filter_by(session_token=guest_token).first()
    if not guest_cart:
        return
    user_cart = Cart.query.filter_by(user_id=user.id).first()
    if not user_cart:
        guest_cart.user_id = user.id
        guest_cart.session_token = None
        return
    for g_item in list(guest_cart.items):
        existing = next((i for i in user_cart.items if i.variant_id == g_item.variant_id), None)
        if existing:
            max_qty = g_item.variant.stock_quantity if g_item.variant else existing.quantity + g_item.quantity
            existing.quantity = min(existing.quantity + g_item.quantity, max(max_qty, 1))
            if not existing.selected_color and g_item.selected_color:
                existing.selected_color = g_item.selected_color
            if not existing.customization_details and g_item.customization_details:
                existing.customization_details = g_item.customization_details
            if not existing.custom_design_url and g_item.custom_design_url:
                existing.custom_design_url = g_item.custom_design_url
            if not existing.custom_order_id and g_item.custom_order_id:
                existing.custom_order_id = g_item.custom_order_id
        else:
            g_item.cart_id = user_cart.id
    db.session.flush()
    db.session.delete(guest_cart)


def _enqueue_customer_sync(user_id: int):
    try:
        from app.services.google_sheets_service import enqueue_sync_task
        enqueue_sync_task("customer", user_id, action="upsert")
    except Exception as exc:
        current_app.logger.warning(f"Customer sync enqueue failed: {exc}")


@auth_bp.route("/register", methods=["POST"])
@rate_limit(max_calls=20, window_seconds=60)
def register():
    data = request.get_json(silent=True) or {}
    full_name = (data.get("full_name") or "").strip()
    email = (data.get("email") or "").strip().lower()
    phone = (data.get("phone") or "").strip() or None
    password = data.get("password") or ""
    confirm_password = data.get("confirm_password")

    if len(full_name) < 2:
        return jsonify({"error": "Full name must be at least 2 characters."}), 400
    if not is_valid_email(email):
        return jsonify({"error": "Please provide a valid email address."}), 400
    if phone and not is_valid_phone(phone):
        return jsonify({"error": "Please provide a valid mobile number."}), 400
    if len(password) < 8:
        return jsonify({"error": "Password must be at least 8 characters."}), 400
    if confirm_password is not None and password != confirm_password:
        return jsonify({"error": "Password and Confirm Password do not match."}), 400

    if User.query.filter_by(email=email).first():
        return jsonify({"error": "An account with this email already exists."}), 409

    customer_role = Role.query.filter_by(name="customer").first()
    if not customer_role:
        customer_role = Role(name="customer", description="Standard OREVO customer")
        db.session.add(customer_role)
        db.session.flush()

    user = User(
        role_id=customer_role.id,
        full_name=full_name,
        email=email,
        phone=phone,
        is_active=True,
        is_email_verified=False,
        is_phone_verified=False,
        last_login_at=utcnow(),
    )
    user.set_password(password)
    db.session.add(user)
    db.session.flush()

    guest_token = request.cookies.get("orevo_cart_token")
    _merge_guest_cart_into_user(user, guest_token)
    create_user_session(user, remember=True)
    log_audit("customer_registered", "user", user.id, f"Registered {email}", user_id=user.id)
    db.session.commit()

    verification_result = issue_email_verification(user, target_email=email, purpose="signup_verify")
    login_user(user, remember=True)
    _enqueue_customer_sync(user.id)

    msg = (
        "Account created! We've sent a verification code & link to your email."
        if verification_result.get("sent")
        else "Account created! Verify your email in My Account once SMTP email delivery is configured."
    )
    return jsonify(
        {
            "message": msg,
            "verification_email_sent": bool(verification_result.get("sent")),
            "user": user.to_dict(include_stats=True),
        }
    ), 201


@auth_bp.route("/verify-email", methods=["POST"])
@rate_limit(max_calls=15, window_seconds=60)
def verify_email():
    data = request.get_json(silent=True) or {}
    token = (data.get("token") or "").strip() or None
    otp = (data.get("otp") or "").strip() or None
    email = (data.get("email") or "").strip().lower() or None
    user_obj = current_user if current_user.is_authenticated else None

    try:
        result = verify_email_token_or_otp(token=token, otp=otp, email=email, current_user_obj=user_obj)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    linked = result["linked_orders"]
    msg = "Email verified successfully."
    if linked > 0:
        msg += f" {linked} past guest order(s) linked to your account."
    return jsonify({"message": msg, "linked_orders": linked, "user": result["user"].to_dict(include_stats=True)}), 200


@auth_bp.route("/resend-verification", methods=["POST"])
@rate_limit(max_calls=6, window_seconds=60)
def resend_verification():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip().lower()
    user = None
    target_email = None
    purpose = "signup_verify"

    if current_user.is_authenticated:
        user = current_user
        if user.pending_email:
            target_email = user.pending_email
            purpose = "email_change"
        else:
            target_email = user.email
    elif email:
        user = User.query.filter_by(email=email).first()
        target_email = email

    if not user:
        return jsonify({"message": "If an account exists for that email, a verification link has been sent."}), 200
    if user.is_email_verified and not user.pending_email:
        return jsonify({"message": "Your email address is already verified."}), 200

    res = issue_email_verification(user, target_email=target_email, purpose=purpose)
    return jsonify(
        {
            "message": (
                f"Verification code and link sent to {target_email}."
                if res.get("sent")
                else "Verification token generated, but email delivery is Pending Configuration (SMTP)."
            ),
            "sent": bool(res.get("sent")),
        }
    ), 200


@auth_bp.route("/otp/status", methods=["GET"])
def otp_services_status():
    return jsonify({"otp_services": get_otp_services_status()}), 200


@auth_bp.route("/phone/send-otp", methods=["POST"])
@login_required
@rate_limit(max_calls=6, window_seconds=60)
def send_phone_otp():
    data = request.get_json(silent=True) or {}
    phone = (data.get("phone") or current_user.phone or "").strip()
    if not is_valid_phone(phone):
        return jsonify({"error": "Please enter a valid 10-digit mobile number."}), 400
    try:
        res = issue_phone_verification_otp(current_user, target_phone=phone)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    provider_labels = {
        "twilio": "Twilio SMS",
        "twilio_verify": "Twilio Verify",
        "fast2sms": "Fast2SMS",
        "msg91": "MSG91 SMS",
        "whatsapp": "WhatsApp",
    }
    if res.get("sent"):
        lbl = provider_labels.get(res.get("provider"), "OTP service")
        return jsonify({"message": f"Verification OTP sent via {lbl} to {phone}.", "sent": True, "provider": res.get("provider")}), 200
    return jsonify(
        {
            "message": "Mobile OTP queued, but SMS / WhatsApp OTP delivery is Pending Configuration (set Twilio, Fast2SMS, MSG91, or WhatsApp keys in .env).",
            "sent": False,
            "provider": None,
        }
    ), 200


@auth_bp.route("/phone/verify", methods=["POST"])
@login_required
@rate_limit(max_calls=12, window_seconds=60)
def verify_phone():
    data = request.get_json(silent=True) or {}
    otp = (data.get("otp") or "").strip()
    if not otp:
        return jsonify({"error": "OTP code is required."}), 400
    try:
        res = verify_phone_otp(current_user, otp=otp)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    _enqueue_customer_sync(current_user.id)
    msg = "Mobile number verified successfully."
    if res["linked_orders"] > 0:
        msg += f" {res['linked_orders']} past order(s) linked to your account."
    return jsonify({"message": msg, "linked_orders": res["linked_orders"], "user": current_user.to_dict(include_stats=True)}), 200


@auth_bp.route("/forgot-password", methods=["POST"])
@rate_limit(max_calls=8, window_seconds=60)
def forgot_password():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip().lower()
    if not is_valid_email(email):
        return jsonify({"error": "Please enter a valid email address."}), 400
    res = issue_password_reset(email)
    msg = "If an OREVO account exists for this email, password reset instructions have been sent."
    if not res.get("sent") and User.query.filter_by(email=email).first():
        msg += " (Note: SMTP email delivery is Pending Configuration in .env.)"
    return jsonify({"message": msg, "sent": bool(res.get("sent"))}), 200


@auth_bp.route("/reset-password", methods=["POST"])
@rate_limit(max_calls=12, window_seconds=60)
def reset_password():
    data = request.get_json(silent=True) or {}
    token = (data.get("token") or "").strip() or None
    email = (data.get("email") or "").strip().lower() or None
    otp = (data.get("otp") or "").strip() or None
    new_password = data.get("new_password") or ""
    confirm_password = data.get("confirm_password")
    if confirm_password is not None and new_password != confirm_password:
        return jsonify({"error": "Passwords do not match."}), 400

    try:
        reset_password_with_token_or_otp(new_password=new_password, token=token, email=email, otp=otp)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    return jsonify({"message": "Password reset successfully. Please sign in with your new password."}), 200


@auth_bp.route("/login", methods=["POST"])
@rate_limit(max_calls=25, window_seconds=60)
def login():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""
    remember = bool(data.get("remember", True))

    if not email or not password:
        return jsonify({"error": "Email and password are required."}), 400

    user = User.query.filter_by(email=email).first()
    if not user or not user.check_password(password):
        return jsonify({"error": "Invalid email or password."}), 401
    if not user.is_active:
        return jsonify({"error": "Your account has been deactivated. Contact support."}), 403

    user.last_login_at = utcnow()
    guest_token = request.cookies.get("orevo_cart_token")
    _merge_guest_cart_into_user(user, guest_token)
    create_user_session(user, remember=remember)
    log_audit("user_login", "user", user.id, f"Login {email}", user_id=user.id)
    db.session.commit()

    login_user(user, remember=remember)
    return jsonify({"message": "Signed in successfully.", "user": user.to_dict(include_stats=True)}), 200


@auth_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    log_audit("user_logout", "user", current_user.id, f"Logout {current_user.email}", user_id=current_user.id)
    revoke_current_user_session()
    db.session.commit()
    logout_user()
    return jsonify({"message": "Signed out successfully."}), 200


# ---------------- OPTIONAL GOOGLE OAUTH 2.0 ----------------

@auth_bp.route("/google/status", methods=["GET"])
def google_oauth_status():
    return jsonify({"google_oauth": get_google_oauth_status()}), 200


@auth_bp.route("/google/start", methods=["GET"])
def google_oauth_start():
    st = get_google_oauth_status()
    if not st["configured"]:
        return redirect(url_for("web.login_page", error="Google Sign-In is Pending Configuration."))

    state = secrets.token_urlsafe(24)
    session["google_oauth_state"] = state
    redirect_uri = url_for("auth.google_oauth_callback", _external=True)
    params = urlencode(
        {
            "client_id": current_app.config["GOOGLE_OAUTH_CLIENT_ID"].strip(),
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "prompt": "select_account",
        }
    )
    return redirect(f"https://accounts.google.com/o/oauth2/v2/auth?{params}")


@auth_bp.route("/google/callback", methods=["GET"])
def google_oauth_callback():
    st = get_google_oauth_status()
    if not st["configured"]:
        return redirect(url_for("web.login_page", error="Google Sign-In is Pending Configuration."))

    state = request.args.get("state", "")
    code = request.args.get("code", "")
    expected_state = session.pop("google_oauth_state", None)
    if not state or not expected_state or state != expected_state or not code:
        return redirect(url_for("web.login_page", error="Invalid Google authentication state."))

    redirect_uri = url_for("auth.google_oauth_callback", _external=True)
    token_resp = http_requests.post(
        "https://oauth2.googleapis.com/token",
        data={
            "code": code,
            "client_id": current_app.config["GOOGLE_OAUTH_CLIENT_ID"].strip(),
            "client_secret": current_app.config["GOOGLE_OAUTH_CLIENT_SECRET"].strip(),
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        },
        timeout=15,
    )
    if token_resp.status_code >= 400:
        return redirect(url_for("web.login_page", error="Failed to exchange Google login code."))

    access_token = token_resp.json().get("access_token")
    info_resp = http_requests.get(
        "https://openidconnect.googleapis.com/v1/userinfo",
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=15,
    )
    if info_resp.status_code >= 400:
        return redirect(url_for("web.login_page", error="Unable to fetch verified Google profile."))

    info = info_resp.json()
    email = (info.get("email") or "").strip().lower()
    sub = (info.get("sub") or "").strip()
    if not email or not info.get("email_verified") or not sub:
        return redirect(url_for("web.login_page", error="Google account email is not verified."))

    user = User.query.filter((User.google_sub == sub) | (User.email == email)).first()
    if not user:
        customer_role = Role.query.filter_by(name="customer").first()
        user = User(
            role_id=customer_role.id,
            full_name=(info.get("name") or email.split("@")[0])[:120],
            email=email,
            google_sub=sub,
            avatar_url=info.get("picture"),
            is_active=True,
            is_email_verified=True,
            email_verified_at=utcnow(),
            last_login_at=utcnow(),
        )
        user.set_password(secrets.token_urlsafe(32))
        db.session.add(user)
        db.session.flush()
    else:
        if not user.is_active:
            return redirect(url_for("web.login_page", error="Your account is deactivated."))
        user.google_sub = user.google_sub or sub
        user.avatar_url = info.get("picture") or user.avatar_url
        user.is_email_verified = True
        user.email_verified_at = user.email_verified_at or utcnow()
        user.last_login_at = utcnow()

    guest_token = request.cookies.get("orevo_cart_token")
    _merge_guest_cart_into_user(user, guest_token)
    create_user_session(user, remember=True)
    log_audit("google_oauth_login", "user", user.id, f"Google login {email}", user_id=user.id)
    db.session.commit()

    link_verified_guest_orders(user)
    login_user(user, remember=True)
    _enqueue_customer_sync(user.id)
    return redirect(url_for("web.account_page"))


# ---------------- PROFILE, ADDRESSES, SESSIONS & NOTIFICATIONS ----------------

@auth_bp.route("/profile", methods=["GET"])
@login_required
def get_profile():
    addresses = [
        a.to_dict()
        for a in current_user.addresses.order_by(Address.is_default.desc(), Address.id.desc()).all()
    ]
    current_sid = session.get("orevo_sid")
    sessions = [
        s.to_dict(current_token=current_sid)
        for s in current_user.sessions.filter_by(is_active=True).order_by(UserSession.last_seen_at.desc()).all()
    ]
    user_data = current_user.to_dict(include_stats=True)
    user_data["addresses"] = addresses
    user_data["sessions"] = sessions
    return jsonify({"user": user_data}), 200


@auth_bp.route("/profile", methods=["PUT"])
@login_required
def update_profile():
    data = request.get_json(silent=True) or {}
    full_name = (data.get("full_name") or current_user.full_name).strip()
    phone = data.get("phone", current_user.phone)
    if phone is not None:
        phone = phone.strip() or None

    if len(full_name) < 2:
        return jsonify({"error": "Full name must be at least 2 characters."}), 400
    if phone and not is_valid_phone(phone):
        return jsonify({"error": "Please provide a valid phone number."}), 400

    current_user.full_name = full_name
    if phone != current_user.phone:
        current_user.phone = phone
        current_user.is_phone_verified = False
        current_user.phone_verified_at = None

    email_change_triggered = False
    new_email = (data.get("email") or "").strip().lower()
    if new_email and new_email != current_user.email.lower():
        if not is_valid_email(new_email):
            return jsonify({"error": "Please enter a valid new email address."}), 400
        if User.query.filter(db.func.lower(User.email) == new_email, User.id != current_user.id).first():
            return jsonify({"error": "That email address is already registered to another account."}), 409
        current_user.pending_email = new_email
        email_change_triggered = True

    # Optional password change
    new_password = data.get("new_password")
    if new_password:
        current_password = data.get("current_password") or ""
        confirm_new = data.get("confirm_new_password")
        if not current_user.check_password(current_password):
            return jsonify({"error": "Current password is incorrect."}), 400
        if len(new_password) < 8:
            return jsonify({"error": "New password must be at least 8 characters."}), 400
        if confirm_new is not None and new_password != confirm_new:
            return jsonify({"error": "New password and confirmation do not match."}), 400
        current_user.set_password(new_password)

    # Optional inline address save (kept for backward compatibility)
    address_payload = data.get("address")
    if isinstance(address_payload, dict) and (address_payload.get("address_line") or address_payload.get("street_area")):
        pin_code = (address_payload.get("pin_code") or "").strip()
        if not is_valid_pin_code(pin_code):
            return jsonify({"error": "PIN code must be a valid 6-digit Indian PIN code."}), 400
        house_flat = (address_payload.get("house_flat") or "").strip() or None
        street_area = (address_payload.get("street_area") or "").strip() or None
        addr_line = (address_payload.get("address_line") or f"{house_flat or ''}, {street_area or ''}".strip(", ")).strip()
        addr = Address(
            user_id=current_user.id,
            full_name=(address_payload.get("full_name") or full_name).strip(),
            phone=(address_payload.get("phone") or phone or "").strip(),
            house_flat=house_flat,
            street_area=street_area,
            address_line=addr_line,
            city=(address_payload.get("city") or "").strip(),
            state=(address_payload.get("state") or "").strip(),
            pin_code=pin_code,
            is_default=bool(address_payload.get("is_default", True)),
        )
        if addr.is_default:
            Address.query.filter_by(user_id=current_user.id).update({"is_default": False})
        db.session.add(addr)

    log_audit("profile_updated", "user", current_user.id, "Updated profile")
    db.session.commit()

    email_change_sent = False
    if email_change_triggered and current_user.pending_email:
        res = issue_email_verification(current_user, target_email=current_user.pending_email, purpose="email_change")
        email_change_sent = bool(res.get("sent"))

    _enqueue_customer_sync(current_user.id)

    addresses = [
        a.to_dict()
        for a in current_user.addresses.order_by(Address.is_default.desc(), Address.id.desc()).all()
    ]
    user_data = current_user.to_dict(include_stats=True)
    user_data["addresses"] = addresses
    msg = "Profile updated successfully."
    if email_change_triggered:
        msg = (
            f"Profile saved. Verification email sent to {current_user.pending_email} to confirm your new email."
            if email_change_sent
            else f"Profile saved. Verify {current_user.pending_email} via OTP once email delivery is configured."
        )
    return jsonify({"message": msg, "email_change_pending": email_change_triggered, "user": user_data}), 200


@auth_bp.route("/addresses", methods=["GET"])
@login_required
def list_addresses():
    rows = current_user.addresses.order_by(Address.is_default.desc(), Address.id.desc()).all()
    return jsonify({"addresses": [a.to_dict() for a in rows]}), 200


@auth_bp.route("/addresses", methods=["POST"])
@login_required
def create_address():
    data = request.get_json(silent=True) or {}
    full_name = (data.get("full_name") or current_user.full_name).strip()
    phone = (data.get("phone") or current_user.phone or "").strip()
    house_flat = (data.get("house_flat") or "").strip() or None
    street_area = (data.get("street_area") or "").strip() or None
    address_line = (data.get("address_line") or f"{house_flat or ''}, {street_area or ''}".strip(", ")).strip()
    city = (data.get("city") or "").strip()
    state = (data.get("state") or "").strip()
    pin_code = (data.get("pin_code") or "").strip()
    is_default = bool(data.get("is_default", False))

    if len(full_name) < 2 or not is_valid_phone(phone):
        return jsonify({"error": "Valid recipient name and 10-digit mobile number are required."}), 400
    if len(address_line) < 4 or len(city) < 2 or len(state) < 2:
        return jsonify({"error": "Complete house/flat, street/area, city, and state are required."}), 400
    if not is_valid_pin_code(pin_code):
        return jsonify({"error": "Please enter a valid 6-digit Indian PIN code."}), 400

    if is_default or current_user.addresses.count() == 0:
        Address.query.filter_by(user_id=current_user.id).update({"is_default": False})
        is_default = True

    addr = Address(
        user_id=current_user.id,
        full_name=full_name,
        phone=phone,
        house_flat=house_flat,
        street_area=street_area,
        address_line=address_line,
        city=city,
        state=state,
        pin_code=pin_code,
        is_default=is_default,
    )
    db.session.add(addr)
    db.session.commit()
    return jsonify({"message": "Delivery address saved.", "address": addr.to_dict()}), 201


@auth_bp.route("/addresses/<int:addr_id>", methods=["PUT"])
@login_required
def update_address(addr_id):
    addr = Address.query.filter_by(id=addr_id, user_id=current_user.id).first()
    if not addr:
        return jsonify({"error": "Address not found."}), 404

    data = request.get_json(silent=True) or {}
    if "full_name" in data and data["full_name"].strip():
        addr.full_name = data["full_name"].strip()
    if "phone" in data:
        if not is_valid_phone(data["phone"]):
            return jsonify({"error": "Invalid mobile number."}), 400
        addr.phone = data["phone"].strip()
    if "house_flat" in data:
        addr.house_flat = (data["house_flat"] or "").strip() or None
    if "street_area" in data:
        addr.street_area = (data["street_area"] or "").strip() or None
    if "address_line" in data and data["address_line"].strip():
        addr.address_line = data["address_line"].strip()
    elif addr.house_flat or addr.street_area:
        addr.address_line = f"{addr.house_flat or ''}, {addr.street_area or ''}".strip(", ")
    if "city" in data and data["city"].strip():
        addr.city = data["city"].strip()
    if "state" in data and data["state"].strip():
        addr.state = data["state"].strip()
    if "pin_code" in data:
        if not is_valid_pin_code(data["pin_code"]):
            return jsonify({"error": "Invalid 6-digit PIN code."}), 400
        addr.pin_code = data["pin_code"].strip()
    if data.get("is_default"):
        Address.query.filter(Address.user_id == current_user.id, Address.id != addr.id).update({"is_default": False})
        addr.is_default = True

    db.session.commit()
    return jsonify({"message": "Address updated.", "address": addr.to_dict()}), 200


@auth_bp.route("/addresses/<int:addr_id>", methods=["DELETE"])
@login_required
def delete_address(addr_id):
    addr = Address.query.filter_by(id=addr_id, user_id=current_user.id).first()
    if not addr:
        return jsonify({"error": "Address not found."}), 404
    was_default = addr.is_default
    db.session.delete(addr)
    db.session.flush()
    if was_default:
        next_addr = current_user.addresses.order_by(Address.id.desc()).first()
        if next_addr:
            next_addr.is_default = True
    db.session.commit()
    return jsonify({"message": "Address deleted."}), 200


@auth_bp.route("/sessions", methods=["GET"])
@login_required
def list_sessions():
    current_sid = session.get("orevo_sid")
    rows = current_user.sessions.filter_by(is_active=True).order_by(UserSession.last_seen_at.desc()).all()
    return jsonify({"sessions": [s.to_dict(current_token=current_sid) for s in rows]}), 200


@auth_bp.route("/sessions/<int:session_id>", methods=["DELETE"])
@login_required
def revoke_session(session_id):
    row = UserSession.query.filter_by(id=session_id, user_id=current_user.id).first()
    if not row:
        return jsonify({"error": "Session not found."}), 404
    row.is_active = False
    db.session.commit()
    return jsonify({"message": "Session revoked."}), 200


@auth_bp.route("/notifications", methods=["GET"])
@login_required
def list_customer_notifications():
    rows = (
        CustomerNotification.query.filter(
            (CustomerNotification.user_id == current_user.id) | (CustomerNotification.user_id.is_(None))
        )
        .order_by(CustomerNotification.created_at.desc())
        .limit(50)
        .all()
    )
    unread_count = sum(1 for n in rows if not n.is_read and n.user_id == current_user.id)
    return jsonify({"notifications": [n.to_dict() for n in rows], "unread_count": unread_count}), 200


@auth_bp.route("/notifications/<int:notif_id>/read", methods=["POST"])
@login_required
def mark_notification_read(notif_id):
    notif = CustomerNotification.query.filter_by(id=notif_id, user_id=current_user.id).first()
    if not notif:
        return jsonify({"error": "Notification not found."}), 404
    if not notif.is_read:
        notif.is_read = True
        notif.read_at = utcnow()
        db.session.commit()
    return jsonify({"message": "Notification marked as read.", "notification": notif.to_dict()}), 200


@auth_bp.route("/notifications/read-all", methods=["POST"])
@login_required
def mark_all_notifications_read():
    CustomerNotification.query.filter_by(user_id=current_user.id, is_read=False).update(
        {"is_read": True, "read_at": utcnow()}
    )
    db.session.commit()
    return jsonify({"message": "All notifications marked as read."}), 200
