import hashlib
import hmac
import re
import secrets
from datetime import timedelta
from flask import current_app, request, session
from app.extensions import db
from app.models import (
    User,
    Order,
    UserSession,
    EmailVerificationToken,
    PasswordResetToken,
)
from app.models.user import utcnow
from app.services.notification_service import (
    normalize_whatsapp_phone,
    record_customer_notification,
    send_email_verification_message,
    send_password_reset_message,
)
from app.services.otp_service import check_twilio_verify_otp, send_mobile_otp
from app.utils.security import log_audit


def _hash_token(raw: str) -> str:
    return hashlib.sha256((raw or "").encode("utf-8")).hexdigest()


def _digits_tail10(phone: str) -> str:
    digits = re.sub(r"\D", "", phone or "")
    return digits[-10:] if len(digits) >= 10 else digits


def get_google_oauth_status() -> dict:
    cid = (current_app.config.get("GOOGLE_OAUTH_CLIENT_ID") or "").strip()
    csec = (current_app.config.get("GOOGLE_OAUTH_CLIENT_SECRET") or "").strip()
    configured = bool(cid and csec)
    return {
        "configured": configured,
        "status_label": "Configured" if configured else "Pending Configuration",
        "client_id_masked": f"{cid[:10]}••••" if len(cid) > 14 else ("Configured" if cid else None),
        "message": (
            "Google OAuth 2.0 Sign-In is active."
            if configured
            else "Set GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET in .env to enable Google Sign-In."
        ),
    }


def create_user_session(user: User, remember: bool = True) -> UserSession:
    raw_sid = secrets.token_urlsafe(32)
    lifetime = (
        current_app.config.get("REMEMBER_COOKIE_DURATION", timedelta(days=14))
        if remember
        else current_app.config.get("PERMANENT_SESSION_LIFETIME", timedelta(days=7))
    )
    sess = UserSession(
        user_id=user.id,
        session_token=raw_sid,
        ip_address=request.remote_addr if request else None,
        user_agent=(request.headers.get("User-Agent") or "")[:250] if request else None,
        is_active=True,
        expires_at=utcnow() + lifetime,
        last_seen_at=utcnow(),
    )
    db.session.add(sess)
    session["orevo_sid"] = raw_sid
    session.permanent = bool(remember)
    return sess


def revoke_current_user_session():
    raw_sid = session.pop("orevo_sid", None)
    if raw_sid:
        row = UserSession.query.filter_by(session_token=raw_sid, is_active=True).first()
        if row:
            row.is_active = False


def link_verified_guest_orders(user: User) -> int:
    """
    Securely attach past guest orders ONLY after email or phone is verified.
    Never links orders based on unverified contact values.
    """
    if not user:
        return 0

    linked_orders = []
    guest_orders = Order.query.filter(Order.user_id.is_(None)).all()
    user_email_lower = (user.email or "").strip().lower()
    user_phone_tail = _digits_tail10(user.phone) if user.is_phone_verified and user.phone else ""

    for order in guest_orders:
        matched = False
        if user.is_email_verified and (order.email or "").strip().lower() == user_email_lower:
            matched = True
        elif user.is_phone_verified and user_phone_tail and _digits_tail10(order.phone) == user_phone_tail:
            matched = True

        if matched:
            order.user_id = user.id
            linked_orders.append(order)

    if linked_orders:
        db.session.commit()
        for o in linked_orders:
            record_customer_notification(
                user_id=user.id,
                notification_type="order_linked",
                title=f"Previous Order Linked · {o.order_number}",
                message=f"Guest order {o.order_number} (₹{float(o.total_amount):,.2f}) was securely linked to your verified account.",
                order_id=o.id,
                action_url=f"/account#orders?order={o.order_number}",
            )
        log_audit(
            "guest_orders_linked",
            "user",
            user.id,
            f"Linked {len(linked_orders)} verified guest order(s) to {user.email}",
            user_id=user.id,
        )
        db.session.commit()

    return len(linked_orders)


def issue_email_verification(user: User, target_email: str = None, purpose: str = "signup_verify") -> dict:
    email = (target_email or user.email).strip().lower()
    EmailVerificationToken.query.filter_by(
        user_id=user.id, channel="email", purpose=purpose, used_at=None
    ).update({"used_at": utcnow()})

    otp_code = f"{secrets.randbelow(900000) + 100000}"
    raw_token = secrets.token_urlsafe(32)
    expiry_mins = int(current_app.config.get("EMAIL_VERIFICATION_EXPIRY_MINUTES", 1440))

    token_row = EmailVerificationToken(
        user_id=user.id,
        channel="email",
        target_value=email,
        purpose=purpose,
        otp_hash=_hash_token(otp_code),
        token_hash=_hash_token(raw_token),
        expires_at=utcnow() + timedelta(minutes=expiry_mins),
    )
    db.session.add(token_row)
    db.session.commit()

    delivery = send_email_verification_message(user, target_email=email, otp_code=otp_code, raw_token=raw_token, purpose=purpose)
    return {
        "sent": delivery.get("sent", False),
        "target_email": email,
        "error": delivery.get("error"),
    }


def verify_email_token_or_otp(token: str = None, otp: str = None, email: str = None, current_user_obj: User = None) -> dict:
    now = utcnow()
    rec = None

    if token:
        rec = EmailVerificationToken.query.filter_by(
            channel="email", token_hash=_hash_token(token.strip()), used_at=None
        ).first()
    elif otp:
        clean_otp = otp.strip()
        query = EmailVerificationToken.query.filter_by(
            channel="email", otp_hash=_hash_token(clean_otp), used_at=None
        )
        if current_user_obj is not None:
            query = query.filter_by(user_id=current_user_obj.id)
        elif email:
            query = query.filter_by(target_value=email.strip().lower())
        else:
            raise ValueError("Email or active login session is required with OTP.")
        rec = query.order_by(EmailVerificationToken.created_at.desc()).first()

    if not rec:
        raise ValueError("Invalid or already used verification token/code.")
    if rec.expires_at < now:
        raise ValueError("Verification token/code has expired. Request a new one.")

    user = db.session.get(User, rec.user_id)
    if not user:
        raise ValueError("User account not found.")

    if rec.purpose == "email_change":
        existing_owner = User.query.filter(
            db.func.lower(User.email) == rec.target_value.lower(),
            User.id != user.id,
        ).first()
        if existing_owner:
            raise ValueError("This email address is already registered to another account.")
        user.email = rec.target_value
        user.pending_email = None

    rec.used_at = now
    user.is_email_verified = True
    user.email_verified_at = now
    log_audit("email_verified", "user", user.id, f"Verified email {user.email}", user_id=user.id)
    db.session.commit()

    linked_count = link_verified_guest_orders(user)
    return {"user": user, "linked_orders": linked_count}


def issue_phone_verification_otp(user: User, target_phone: str = None) -> dict:
    phone = (target_phone or user.phone or "").strip()
    normalized = normalize_whatsapp_phone(phone)
    if len(normalized) < 10:
        raise ValueError("Please provide a valid mobile number first.")

    EmailVerificationToken.query.filter_by(
        user_id=user.id, channel="phone", purpose="phone_verify", used_at=None
    ).update({"used_at": utcnow()})

    otp_code = f"{secrets.randbelow(900000) + 100000}"
    raw_token = secrets.token_urlsafe(24)
    otp_mins = int(current_app.config.get("OTP_EXPIRY_MINUTES", 15))

    rec = EmailVerificationToken(
        user_id=user.id,
        channel="phone",
        target_value=phone,
        purpose="phone_verify",
        otp_hash=_hash_token(otp_code),
        token_hash=_hash_token(raw_token),
        expires_at=utcnow() + timedelta(minutes=otp_mins),
    )
    db.session.add(rec)
    db.session.commit()

    try:
        dispatch = send_mobile_otp(phone=phone, otp_code=otp_code, expiry_mins=otp_mins)
        if dispatch.get("provider") == "twilio_verify":
            rec.token_hash = "TWILIO_VERIFY"
            db.session.commit()
        return {
            "sent": True,
            "provider": dispatch.get("provider"),
            "message_id": dispatch.get("message_id"),
            "phone": phone,
        }
    except Exception as exc:
        return {"sent": False, "provider": None, "error": str(exc), "phone": phone}


def verify_phone_otp(user: User, otp: str) -> dict:
    now = utcnow()
    clean_otp = (otp or "").strip()
    latest = (
        EmailVerificationToken.query.filter_by(
            user_id=user.id,
            channel="phone",
            purpose="phone_verify",
            used_at=None,
        )
        .order_by(EmailVerificationToken.created_at.desc())
        .first()
    )
    if not latest:
        raise ValueError("Invalid mobile verification code.")
    if latest.expires_at < now:
        raise ValueError("Verification code expired. Please request a new OTP.")

    if latest.token_hash == "TWILIO_VERIFY":
        if not check_twilio_verify_otp(latest.target_value, clean_otp):
            raise ValueError("Invalid mobile verification code.")
        rec = latest
    else:
        rec = (
            EmailVerificationToken.query.filter_by(
                user_id=user.id,
                channel="phone",
                purpose="phone_verify",
                otp_hash=_hash_token(clean_otp),
                used_at=None,
            )
            .order_by(EmailVerificationToken.created_at.desc())
            .first()
        )
        if not rec:
            raise ValueError("Invalid mobile verification code.")
        if rec.expires_at < now:
            raise ValueError("Verification code expired. Please request a new OTP.")

    rec.used_at = now
    user.phone = rec.target_value
    user.is_phone_verified = True
    user.phone_verified_at = now
    log_audit("phone_verified", "user", user.id, f"Verified phone {user.phone}", user_id=user.id)
    db.session.commit()

    linked_count = link_verified_guest_orders(user)
    return {"user": user, "linked_orders": linked_count}


def issue_password_reset(email: str) -> dict:
    clean_email = (email or "").strip().lower()
    user = User.query.filter_by(email=clean_email).first()
    if not user or not user.is_active:
        return {"accepted": True, "sent": False}

    PasswordResetToken.query.filter_by(user_id=user.id, used_at=None).update({"used_at": utcnow()})
    otp_code = f"{secrets.randbelow(900000) + 100000}"
    raw_token = secrets.token_urlsafe(32)
    expiry_mins = int(current_app.config.get("PASSWORD_RESET_EXPIRY_MINUTES", 60))

    row = PasswordResetToken(
        user_id=user.id,
        token_hash=_hash_token(raw_token),
        otp_hash=_hash_token(otp_code),
        expires_at=utcnow() + timedelta(minutes=expiry_mins),
        ip_address=request.remote_addr if request else None,
    )
    db.session.add(row)
    db.session.commit()

    delivery = send_password_reset_message(user, otp_code=otp_code, raw_token=raw_token)
    log_audit("password_reset_requested", "user", user.id, f"Reset requested for {user.email}", user_id=user.id)
    db.session.commit()
    return {"accepted": True, "sent": delivery.get("sent", False), "error": delivery.get("error")}


def reset_password_with_token_or_otp(new_password: str, token: str = None, email: str = None, otp: str = None) -> User:
    if len(new_password or "") < 8:
        raise ValueError("Password must be at least 8 characters.")

    now = utcnow()
    rec = None
    if token:
        rec = PasswordResetToken.query.filter_by(token_hash=_hash_token(token.strip()), used_at=None).first()
    elif email and otp:
        user = User.query.filter_by(email=email.strip().lower()).first()
        if user:
            rec = (
                PasswordResetToken.query.filter_by(
                    user_id=user.id, otp_hash=_hash_token(otp.strip()), used_at=None
                )
                .order_by(PasswordResetToken.created_at.desc())
                .first()
            )

    if not rec:
        raise ValueError("Invalid or already used password reset token/code.")
    if rec.expires_at < now:
        raise ValueError("Password reset token/code has expired.")

    user = db.session.get(User, rec.user_id)
    if not user:
        raise ValueError("Account not found.")

    rec.used_at = now
    user.set_password(new_password)
    # Invalidate all existing sessions on password reset
    UserSession.query.filter_by(user_id=user.id, is_active=True).update({"is_active": False})
    log_audit("password_reset_completed", "user", user.id, "Password updated via reset flow", user_id=user.id)
    db.session.commit()
    return user
