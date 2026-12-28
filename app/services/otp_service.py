import re
import requests
from flask import current_app
from app.services.notification_service import (
    get_email_integration_status,
    get_whatsapp_integration_status,
    normalize_whatsapp_phone,
    send_whatsapp_cloud_message,
)


def _tail10(phone: str) -> str:
    digits = re.sub(r"\D", "", phone or "")
    return digits[-10:] if len(digits) >= 10 else digits


def _e164_phone(phone: str) -> str:
    digits = normalize_whatsapp_phone(phone)
    return f"+{digits}" if digits else ""


def _twilio_status() -> dict:
    sid = (current_app.config.get("TWILIO_ACCOUNT_SID") or "").strip()
    token = (current_app.config.get("TWILIO_AUTH_TOKEN") or "").strip()
    from_num = (current_app.config.get("TWILIO_FROM_NUMBER") or "").strip()
    verify_sid = (current_app.config.get("TWILIO_VERIFY_SERVICE_SID") or "").strip()
    configured = bool(sid and token and (from_num or verify_sid))
    mode = "verify" if (verify_sid and not from_num) else ("sms" if from_num else None)
    return {
        "configured": configured,
        "mode": mode,
        "sid_masked": f"{sid[:6]}••••{sid[-4:]}" if len(sid) > 10 else ("Configured" if sid else None),
    }


def _fast2sms_status() -> dict:
    key = (current_app.config.get("FAST2SMS_API_KEY") or "").strip()
    route = (current_app.config.get("FAST2SMS_ROUTE") or "otp").strip().lower()
    return {
        "configured": bool(key),
        "route": route or "otp",
        "key_masked": f"••••{key[-4:]}" if len(key) > 6 else ("Configured" if key else None),
    }


def _msg91_status() -> dict:
    key = (current_app.config.get("MSG91_AUTH_KEY") or "").strip()
    tpl = (current_app.config.get("MSG91_TEMPLATE_ID") or "").strip()
    return {
        "configured": bool(key and tpl),
        "key_masked": f"••••{key[-4:]}" if len(key) > 6 else ("Configured" if key else None),
    }


def get_otp_services_status() -> dict:
    """Return safe configuration diagnostics for Email & Mobile OTP providers."""
    preferred = (current_app.config.get("OTP_SMS_PROVIDER") or "auto").strip().lower()
    twilio = _twilio_status()
    fast2sms = _fast2sms_status()
    msg91 = _msg91_status()
    whatsapp = get_whatsapp_integration_status()
    email_smtp = get_email_integration_status()

    provider_map = {
        "twilio": twilio["configured"],
        "fast2sms": fast2sms["configured"],
        "msg91": msg91["configured"],
        "whatsapp": whatsapp["configured"],
    }
    order = (
        [preferred] + [p for p in ("twilio", "fast2sms", "msg91", "whatsapp") if p != preferred]
        if preferred in provider_map
        else ["twilio", "fast2sms", "msg91", "whatsapp"]
    )
    active_mobile = next((p for p in order if provider_map.get(p)), None)

    return {
        "preferred_sms_provider": preferred,
        "mobile_configured": bool(active_mobile),
        "active_mobile_provider": active_mobile,
        "email_configured": email_smtp["configured"],
        "status_label": (
            f"Active ({active_mobile.upper()})"
            if active_mobile
            else ("Email SMTP Only" if email_smtp["configured"] else "Pending Configuration")
        ),
        "providers": {
            "twilio": twilio,
            "fast2sms": fast2sms,
            "msg91": msg91,
            "whatsapp": {
                "configured": whatsapp["configured"],
                "status_label": whatsapp["status_label"],
            },
            "email_smtp": {
                "configured": email_smtp["configured"],
                "status_label": email_smtp["status_label"],
            },
        },
        "message": (
            f"Customer mobile OTP connected via {active_mobile.upper()}."
            if active_mobile
            else "Mobile SMS/WhatsApp OTP delivery is Pending Configuration. Set Twilio, Fast2SMS, MSG91, or WhatsApp keys in .env."
        ),
    }


def _send_twilio_otp(phone: str, otp_code: str, expiry_mins: int) -> dict:
    sid = current_app.config["TWILIO_ACCOUNT_SID"].strip()
    token = current_app.config["TWILIO_AUTH_TOKEN"].strip()
    from_num = (current_app.config.get("TWILIO_FROM_NUMBER") or "").strip()
    verify_sid = (current_app.config.get("TWILIO_VERIFY_SERVICE_SID") or "").strip()
    to_e164 = _e164_phone(phone)

    if verify_sid and not from_num:
        resp = requests.post(
            f"https://verify.twilio.com/v2/Services/{verify_sid}/Verifications",
            auth=(sid, token),
            data={"To": to_e164, "Channel": "sms"},
            timeout=15,
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Twilio Verify API error ({resp.status_code}): {resp.text[:250]}")
        data = resp.json() if resp.content else {}
        return {"provider": "twilio_verify", "message_id": data.get("sid") or "twilio_verify"}

    resp = requests.post(
        f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
        auth=(sid, token),
        data={
            "To": to_e164,
            "From": from_num,
            "Body": f"Your OREVO verification OTP is {otp_code}. Valid for {expiry_mins} minutes. Never share this code.",
        },
        timeout=15,
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"Twilio SMS error ({resp.status_code}): {resp.text[:250]}")
    data = resp.json() if resp.content else {}
    return {"provider": "twilio", "message_id": data.get("sid") or "twilio_sms"}


def check_twilio_verify_otp(phone: str, otp_code: str) -> bool:
    """Validate an OTP via Twilio Verify v2 when Twilio Verify service was used to issue it."""
    sid = (current_app.config.get("TWILIO_ACCOUNT_SID") or "").strip()
    token = (current_app.config.get("TWILIO_AUTH_TOKEN") or "").strip()
    verify_sid = (current_app.config.get("TWILIO_VERIFY_SERVICE_SID") or "").strip()
    if not (sid and token and verify_sid):
        return False

    resp = requests.post(
        f"https://verify.twilio.com/v2/Services/{verify_sid}/VerificationCheck",
        auth=(sid, token),
        data={"To": _e164_phone(phone), "Code": (otp_code or "").strip()},
        timeout=15,
    )
    if resp.status_code >= 400:
        return False
    data = resp.json() if resp.content else {}
    return data.get("status") == "approved"


def _send_fast2sms_otp(phone: str, otp_code: str, expiry_mins: int) -> dict:
    api_key = current_app.config["FAST2SMS_API_KEY"].strip()
    route = (current_app.config.get("FAST2SMS_ROUTE") or "otp").strip().lower()
    mobile10 = _tail10(phone)
    if len(mobile10) != 10:
        raise ValueError("Fast2SMS requires a valid 10-digit Indian mobile number.")

    payload = {
        "route": route,
        "numbers": mobile10,
    }
    if route == "otp":
        payload["variables_values"] = otp_code
    else:
        payload["message"] = f"Your OREVO verification OTP is {otp_code}. Valid for {expiry_mins} mins."

    sender_id = (current_app.config.get("FAST2SMS_SENDER_ID") or "").strip()
    if sender_id:
        payload["sender_id"] = sender_id

    resp = requests.post(
        "https://www.fast2sms.com/dev/bulkV2",
        headers={"authorization": api_key, "Content-Type": "application/json"},
        json=payload,
        timeout=15,
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"Fast2SMS API error ({resp.status_code}): {resp.text[:250]}")
    body = resp.json() if resp.content else {}
    if body.get("return") is False:
        raise RuntimeError(f"Fast2SMS rejected OTP: {body.get('message')}")
    return {"provider": "fast2sms", "message_id": body.get("request_id") or "fast2sms"}


def _send_msg91_otp(phone: str, otp_code: str, expiry_mins: int) -> dict:
    auth_key = current_app.config["MSG91_AUTH_KEY"].strip()
    template_id = current_app.config["MSG91_TEMPLATE_ID"].strip()
    mobile = normalize_whatsapp_phone(phone)
    if len(mobile) < 10:
        raise ValueError("Invalid mobile number for MSG91 OTP.")

    payload = {
        "template_id": template_id,
        "mobile": mobile,
        "otp": otp_code,
        "otp_expiry": expiry_mins,
    }
    sender_id = (current_app.config.get("MSG91_SENDER_ID") or "").strip()
    if sender_id:
        payload["sender"] = sender_id

    resp = requests.post(
        "https://control.msg91.com/api/v5/otp",
        headers={"authkey": auth_key, "Content-Type": "application/json"},
        json=payload,
        timeout=15,
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"MSG91 API error ({resp.status_code}): {resp.text[:250]}")
    body = resp.json() if resp.content else {}
    if body.get("type") == "error":
        raise RuntimeError(f"MSG91 error: {body.get('message')}")
    return {"provider": "msg91", "message_id": body.get("request_id") or "msg91"}


def send_mobile_otp(phone: str, otp_code: str, expiry_mins: int = 15) -> dict:
    """
    Dispatch a mobile verification OTP using the configured OTP provider
    (Twilio SMS/Verify, Fast2SMS, MSG91, or WhatsApp Cloud API).
    """
    status = get_otp_services_status()
    preferred = status["preferred_sms_provider"]
    providers = status["providers"]

    target_provider = None
    if preferred != "auto":
        if preferred in providers and providers[preferred]["configured"]:
            target_provider = preferred
        else:
            raise RuntimeError(f"Pending Configuration: OTP provider '{preferred}' credentials are missing in .env.")
    else:
        target_provider = status["active_mobile_provider"]

    if not target_provider:
        raise RuntimeError("Pending Configuration: No SMS/WhatsApp OTP service configured in .env.")

    if target_provider == "twilio":
        return _send_twilio_otp(phone, otp_code, expiry_mins)
    if target_provider == "fast2sms":
        return _send_fast2sms_otp(phone, otp_code, expiry_mins)
    if target_provider == "msg91":
        return _send_msg91_otp(phone, otp_code, expiry_mins)

    msg_id = send_whatsapp_cloud_message(
        recipient_phone=phone,
        text_body=f"Your OREVO mobile verification code is {otp_code}. Valid for {expiry_mins} minutes.",
    )
    return {"provider": "whatsapp", "message_id": msg_id}
