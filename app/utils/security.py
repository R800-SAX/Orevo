import os
import re
import time
import uuid
import threading
from functools import wraps
from collections import defaultdict
from flask import request, jsonify, current_app, abort
from flask_login import current_user
from PIL import Image
from werkzeug.utils import secure_filename
from app.extensions import db
from app.models import AuditLog


_RATE_LOCK = threading.Lock()
_RATE_BUCKETS = defaultdict(list)

EMAIL_REGEX = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
PHONE_REGEX = re.compile(r"^[+]?[0-9\s\-]{10,16}$")
PIN_REGEX = re.compile(r"^[1-9][0-9]{5}$")


def is_valid_email(email: str) -> bool:
    return bool(email and EMAIL_REGEX.match(email.strip()))


def is_valid_phone(phone: str) -> bool:
    if not phone:
        return False
    digits = re.sub(r"\D", "", phone)
    return 10 <= len(digits) <= 13


def is_valid_pin_code(pin_code: str) -> bool:
    return bool(pin_code and PIN_REGEX.match(pin_code.strip()))


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text.strip().lower()).strip("-")
    return slug or f"item-{uuid.uuid4().hex[:6]}"


def log_audit(action: str, entity_type: str, entity_id=None, details: str = None, user_id=None):
    try:
        uid = user_id if user_id is not None else (current_user.id if current_user.is_authenticated else None)
        entry = AuditLog(
            user_id=uid,
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id) if entity_id is not None else None,
            details=details,
            ip_address=request.remote_addr if request else None,
        )
        db.session.add(entry)
    except Exception:
        pass


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not current_user.is_authenticated:
            if request.path.startswith("/api/"):
                return jsonify({"error": "Authentication required."}), 401
            abort(401)
        if not current_user.is_admin:
            if request.path.startswith("/api/"):
                return jsonify({"error": "Admin privileges required."}), 403
            abort(403)
        return fn(*args, **kwargs)
    return wrapper


def rate_limit(max_calls: int = 30, window_seconds: int = 60):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if current_app.config.get("TESTING"):
                return fn(*args, **kwargs)
            key = f"{request.endpoint}:{request.remote_addr or 'local'}"
            now = time.time()
            with _RATE_LOCK:
                bucket = [t for t in _RATE_BUCKETS[key] if now - t < window_seconds]
                if len(bucket) >= max_calls:
                    _RATE_BUCKETS[key] = bucket
                    return jsonify({"error": "Too many requests. Please slow down."}), 429
                bucket.append(now)
                _RATE_BUCKETS[key] = bucket
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def save_uploaded_image(file_storage, subfolder: str = "products") -> str:
    """Validate and persist an uploaded image inside app/static/uploads/<subfolder>."""
    if not file_storage or not file_storage.filename:
        raise ValueError("No image file provided.")

    filename = secure_filename(file_storage.filename)
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    allowed = current_app.config.get("ALLOWED_IMAGE_EXTENSIONS", {"png", "jpg", "jpeg", "webp"})
    if ext not in allowed:
        raise ValueError(f"Unsupported image extension '.{ext}'. Allowed: {', '.join(sorted(allowed))}")

    # Verify actual image payload using Pillow
    file_storage.stream.seek(0)
    try:
        img = Image.open(file_storage.stream)
        img.verify()
    except Exception as exc:
        raise ValueError("Uploaded file is not a valid image.") from exc

    file_storage.stream.seek(0)
    target_dir = os.path.join(current_app.config["UPLOAD_FOLDER"], subfolder)
    os.makedirs(target_dir, exist_ok=True)
    unique_name = f"{uuid.uuid4().hex}.{ext}"
    save_path = os.path.join(target_dir, unique_name)
    file_storage.save(save_path)
    return f"/static/uploads/{subfolder}/{unique_name}"


def save_design_upload(file_storage) -> dict:
    """
    Validate and save a customer-uploaded artwork/design reference (PNG, JPG, JPEG, SVG, WEBP, or PDF).
    Returns file metadata dict for storing in `uploaded_designs`.
    """
    if not file_storage or not file_storage.filename:
        raise ValueError("No design file provided.")

    original_name = secure_filename(file_storage.filename)
    ext = original_name.rsplit(".", 1)[-1].lower() if "." in original_name else ""
    allowed_design_exts = {"png", "jpg", "jpeg", "svg", "webp", "pdf"}
    if ext not in allowed_design_exts:
        raise ValueError(
            f"Unsupported design file '.{ext}'. Allowed formats: PNG, JPG, JPEG, SVG, WEBP, PDF."
        )

    file_storage.stream.seek(0, os.SEEK_END)
    size_bytes = file_storage.stream.tell()
    file_storage.stream.seek(0)
    if size_bytes <= 0:
        raise ValueError("Uploaded design file is empty.")
    if size_bytes > 10 * 1024 * 1024:
        raise ValueError("Uploaded design file must not exceed 10 MB.")

    if ext == "pdf":
        header = file_storage.stream.read(5)
        file_storage.stream.seek(0)
        if header != b"%PDF-":
            raise ValueError("Uploaded PDF file is invalid.")
    elif ext == "svg":
        raw_svg = file_storage.stream.read().decode("utf-8", errors="ignore")
        file_storage.stream.seek(0)
        lowered = raw_svg.lower()
        if "<svg" not in lowered:
            raise ValueError("Uploaded SVG file is invalid.")
        if any(bad in lowered for bad in ("<script", "javascript:", "onload=", "onerror=", "onclick=")):
            raise ValueError("SVG contains disallowed executable content.")
    else:
        try:
            img = Image.open(file_storage.stream)
            img.verify()
        except Exception as exc:
            raise ValueError("Uploaded image file is invalid or corrupted.") from exc
        file_storage.stream.seek(0)

    target_dir = os.path.join(current_app.config["UPLOAD_FOLDER"], "designs")
    os.makedirs(target_dir, exist_ok=True)
    stored_filename = f"{uuid.uuid4().hex}.{ext}"
    abs_path = os.path.join(target_dir, stored_filename)
    file_storage.save(abs_path)

    return {
        "original_filename": original_name,
        "stored_filename": stored_filename,
        "file_path": abs_path,
        "file_url": f"/media/uploads/designs/{stored_filename}",
        "file_type": ext,
        "file_size_bytes": size_bytes,
    }


def save_base64_preview_png(data_url: str, side: str = "front") -> str:
    """Decode and validate a base64 PNG preview image from the Design Studio canvas."""
    import base64
    from io import BytesIO

    if not data_url or not isinstance(data_url, str):
        return None
    if "," in data_url:
        header, b64_payload = data_url.split(",", 1)
        if "image/png" not in header and "image/jpeg" not in header:
            raise ValueError("Invalid preview image format.")
    else:
        b64_payload = data_url

    raw = base64.b64decode(b64_payload)
    if len(raw) > 8 * 1024 * 1024:
        raise ValueError("Preview image exceeds maximum size.")

    img = Image.open(BytesIO(raw))
    img.verify()

    target_dir = os.path.join(current_app.config["UPLOAD_FOLDER"], "previews")
    os.makedirs(target_dir, exist_ok=True)
    filename = f"{side}_{uuid.uuid4().hex}.png"
    abs_path = os.path.join(target_dir, filename)
    with open(abs_path, "wb") as f:
        f.write(raw)
    return f"/media/uploads/previews/{filename}"
