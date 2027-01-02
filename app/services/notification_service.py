import html
import json
import os
import re
import smtplib
from email.message import EmailMessage
from email.utils import make_msgid
import requests
from flask import current_app
from sqlalchemy.exc import IntegrityError
from app.extensions import db
from app.models import (
    Order,
    OrderNotification,
    CustomerNotification,
    BusinessSetting,
    CustomOrder,
    ORDER_STATUS_LABELS,
)
from app.models.user import utcnow
from app.utils.security import log_audit


STATUS_CUSTOMER_MESSAGES = {
    "pending": "Your order has been received and is awaiting payment verification.",
    "confirmed": "Your OREVO order is confirmed and queued for fulfillment.",
    "processing": "Your order is now being processed by the OREVO fulfillment studio.",
    "customization_in_progress": "Your customized T-shirt is being prepared by our custom print team.",
    "ready_to_ship": "Your OREVO order is packed, quality-checked, and ready to ship.",
    "shipped": "Your OREVO order has been shipped and is on its way to you.",
    "delivered": "Your OREVO order has been delivered. Tag us when you wear your identity.",
    "cancelled": "Your OREVO order has been cancelled. Reach out to our support desk if you have any questions.",
    "refunded": "A refund has been processed for your OREVO order.",
}


def infer_product_color(text: str) -> str:
    """Infer an apparel shade from product name/description when no explicit color column is set."""
    s = (text or "").lower()
    palette = [
        ("washed black", "Washed Black"),
        ("vintage cream", "Vintage Cream"),
        ("raw cream", "Raw Cream"),
        ("off-white", "Off-White"),
        ("off white", "Off-White"),
        ("charcoal", "Charcoal"),
        ("beige", "Beige"),
        ("sand", "Sand"),
        ("olive", "Olive"),
        ("ash", "Ash Grey"),
        ("grey", "Grey"),
        ("gray", "Grey"),
        ("black", "Black"),
        ("cream", "Cream"),
        ("white", "White"),
    ]
    for token, label in palette:
        if token in s:
            return label
    return "Signature Shade"


def normalize_whatsapp_phone(phone: str) -> str:
    """Normalize a phone string to E.164 numeric digits (without leading '+') for WhatsApp Cloud API."""
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) == 10 and digits[0] in "6789":
        return "91" + digits
    if len(digits) == 11 and digits.startswith("0") and digits[1] in "6789":
        return "91" + digits[1:]
    return digits


def _base_url() -> str:
    return (current_app.config.get("APP_BASE_URL") or "http://127.0.0.1:5000").rstrip("/")


def _absolute_url(path_or_url: str) -> str:
    if not path_or_url:
        return ""
    if path_or_url.startswith("http://") or path_or_url.startswith("https://"):
        return path_or_url
    if not path_or_url.startswith("/"):
        path_or_url = "/" + path_or_url
    return f"{_base_url()}{path_or_url}"


def _get_support_and_delivery_settings(order: Order = None) -> dict:
    keys = {"support_email", "support_phone", "estimated_delivery_timeframe"}
    rows = {r.setting_key: r.setting_value for r in BusinessSetting.query.filter(BusinessSetting.setting_key.in_(keys)).all()}
    est_delivery = ""
    if order and order.estimated_delivery:
        est_delivery = order.estimated_delivery.strip()
    elif (rows.get("estimated_delivery_timeframe") or "").strip():
        est_delivery = rows["estimated_delivery_timeframe"].strip()
    elif (current_app.config.get("ESTIMATED_DELIVERY_TIMEFRAME") or "").strip():
        est_delivery = current_app.config["ESTIMATED_DELIVERY_TIMEFRAME"].strip()

    return {
        "support_email": (rows.get("support_email") or "rajya.sax2004@gmail.com").strip(),
        "support_phone": (rows.get("support_phone") or "+91 8000495747").strip(),
        "estimated_delivery": est_delivery,
    }


def get_email_integration_status() -> dict:
    host = (current_app.config.get("SMTP_HOST") or "").strip()
    port = int(current_app.config.get("SMTP_PORT") or 587)
    username = (current_app.config.get("SMTP_USERNAME") or "").strip()
    password = (current_app.config.get("SMTP_PASSWORD") or "").strip()
    from_email = (current_app.config.get("MAIL_FROM_EMAIL") or username or "").strip()
    use_tls = bool(current_app.config.get("SMTP_USE_TLS", True))
    use_ssl = bool(current_app.config.get("SMTP_USE_SSL", False))

    configured = bool(host and from_email and ((username and password) or ("localhost" in host or "127.0.0.1" in host)))
    return {
        "configured": configured,
        "status_label": "Configured" if configured else "Pending Configuration",
        "host": host or None,
        "port": port,
        "from_email": from_email or None,
        "use_tls": use_tls,
        "use_ssl": use_ssl,
        "message": (
            f"SMTP configured via {host}:{port} ({from_email})."
            if configured
            else "SMTP credentials not configured. Set SMTP_HOST, SMTP_PORT, SMTP_USERNAME, SMTP_PASSWORD, and MAIL_FROM_EMAIL in .env."
        ),
    }


def get_whatsapp_integration_status() -> dict:
    token = (current_app.config.get("WHATSAPP_ACCESS_TOKEN") or "").strip()
    phone_id = (current_app.config.get("WHATSAPP_PHONE_NUMBER_ID") or "").strip()
    api_ver = (current_app.config.get("WHATSAPP_API_VERSION") or "v20.0").strip()
    use_templates = bool(current_app.config.get("WHATSAPP_USE_TEMPLATES", False))
    conf_tpl = (current_app.config.get("WHATSAPP_CONFIRMATION_TEMPLATE") or "orevo_order_confirmed").strip()
    stat_tpl = (current_app.config.get("WHATSAPP_STATUS_TEMPLATE") or "orevo_order_status_update").strip()

    configured = bool(token and phone_id)
    masked_pid = f"••••{phone_id[-4:]}" if len(phone_id) > 4 else ("Configured" if phone_id else None)
    return {
        "configured": configured,
        "status_label": "Configured" if configured else "Pending Configuration",
        "phone_number_id_masked": masked_pid,
        "api_version": api_ver,
        "use_templates": use_templates,
        "confirmation_template": conf_tpl,
        "status_template": stat_tpl,
        "message": (
            f"WhatsApp Business Cloud API ({api_ver}) connected."
            if configured
            else "WhatsApp Business Cloud API is not configured. Set WHATSAPP_ACCESS_TOKEN and WHATSAPP_PHONE_NUMBER_ID in .env."
        ),
    }


def _latest_payment_ref(order: Order, payment=None) -> str:
    if payment and (payment.razorpay_payment_id or payment.transaction_id):
        return payment.razorpay_payment_id or payment.transaction_id
    for p in reversed(order.payments or []):
        if p.razorpay_payment_id:
            return p.razorpay_payment_id
        if p.transaction_id:
            return p.transaction_id
    return "Verified" if order.payment_status == "paid" else "Pending"


def _load_linked_custom_order(order: Order):
    if order.custom_order_ref:
        return CustomOrder.query.filter_by(reference_number=order.custom_order_ref).first()
    for item in order.items:
        if item.custom_order_id:
            co = db.session.get(CustomOrder, item.custom_order_id)
            if co:
                return co
    return None


def _logo_bytes():
    logo_path = os.path.join(current_app.root_path, "static", "images", "orevo-logo-light.png")
    if os.path.isfile(logo_path):
        try:
            with open(logo_path, "rb") as f:
                return f.read()
        except Exception:
            return None
    return None


def _render_orevo_email_html(
    order: Order,
    heading: str,
    intro_text: str,
    payment_ref: str,
    logo_src: str,
    support_info: dict,
    custom_order=None,
) -> str:
    esc = html.escape
    order_dt = order.created_at.strftime("%d %b %Y, %I:%M %p UTC") if order.created_at else utcnow().strftime("%d %b %Y")
    order_link = f"{_base_url()}/order-confirmation/{order.order_number}"
    track_link = f"{_base_url()}/track-order"

    item_rows_html = []
    for item in order.items:
        color_txt = esc(item.color or infer_product_color(item.product_name))
        design_txt = esc(item.design_name or item.product_name)
        custom_bits = []
        if item.customization_details:
            custom_bits.append(f"<div><strong>Customization:</strong> {esc(item.customization_details)}</div>")
        if item.custom_design_url:
            abs_design = _absolute_url(item.custom_design_url)
            custom_bits.append(
                f'<div><strong>Custom Design Reference:</strong> <a href="{esc(abs_design)}" style="color:#111111;text-decoration:underline;">View Design File</a></div>'
            )
        custom_block = (
            f'<div style="margin-top:6px;padding:8px 10px;background:#F5F2EB;border-left:2px solid #111111;font-size:12px;color:#3A3732;">{"".join(custom_bits)}</div>'
            if custom_bits
            else ""
        )
        item_rows_html.append(
            f"""
            <tr>
              <td style="padding:14px 0;border-bottom:1px solid #E5DFD2;vertical-align:top;">
                <div style="font-weight:700;font-size:14px;color:#111111;">{esc(item.product_name)}</div>
                <div style="font-size:12px;color:#5B574F;margin-top:3px;">
                  Design: {design_txt} &middot; Size: <strong>{esc(item.size)}</strong> &middot; Colour: <strong>{color_txt}</strong> &middot; Qty: <strong>{item.quantity}</strong>
                </div>
                <div style="font-size:11px;color:#78736A;font-family:monospace;margin-top:2px;">SKU: {esc(item.sku)} &middot; Unit Price: &#8377;{float(item.unit_price):,.2f}</div>
                {custom_block}
              </td>
              <td style="padding:14px 0;border-bottom:1px solid #E5DFD2;text-align:right;vertical-align:top;font-family:monospace;font-weight:700;font-size:14px;color:#111111;white-space:nowrap;">
                &#8377;{float(item.line_total):,.2f}
              </td>
            </tr>
            """
        )

    custom_studio_block = ""
    if custom_order:
        preview_links = []
        if custom_order.front_preview_url:
            preview_links.append(f'<a href="{esc(_absolute_url(custom_order.front_preview_url))}" style="color:#111111;text-decoration:underline;margin-right:12px;">Front Preview</a>')
        if custom_order.back_preview_url:
            preview_links.append(f'<a href="{esc(_absolute_url(custom_order.back_preview_url))}" style="color:#111111;text-decoration:underline;">Back Preview</a>')
        custom_studio_block = f"""
        <div style="margin:18px 0;padding:14px 16px;background:#F5F2EB;border:1px solid #DFD9CC;">
          <div style="font-size:11px;letter-spacing:1.4px;text-transform:uppercase;color:#6E6A63;font-weight:700;margin-bottom:6px;">LINKED CUSTOM DESIGN ({esc(custom_order.reference_number)})</div>
          <div style="font-size:13px;color:#111111;">
            Style: <strong>{esc(custom_order.tshirt_type)}</strong> &middot; Colour: <strong>{esc(custom_order.tshirt_color)}</strong> &middot; Size: <strong>{esc(custom_order.size)}</strong> &middot; Placement: <strong>{esc(custom_order.print_placement)}</strong>
          </div>
          {f'<div style="font-size:12px;color:#44403A;margin-top:4px;">Notes: {esc(custom_order.custom_instructions)}</div>' if custom_order.custom_instructions else ''}
          {f'<div style="font-size:12px;margin-top:6px;">{"".join(preview_links)}</div>' if preview_links else ''}
        </div>
        """

    est_delivery_row = ""
    if support_info.get("estimated_delivery"):
        est_delivery_row = f"""
        <tr>
          <td style="padding:4px 0;color:#6E6A63;font-size:12px;">Estimated Delivery</td>
          <td style="padding:4px 0;color:#111111;font-size:12px;font-weight:600;text-align:right;">{esc(support_info['estimated_delivery'])}</td>
        </tr>
        """

    discount_row = ""
    if float(order.discount_amount or 0) > 0:
        discount_row = f"""
        <tr>
          <td style="padding:4px 0;color:#2E6B3E;font-size:13px;">Discount ({esc(order.coupon_code or 'PROMO')})</td>
          <td style="padding:4px 0;color:#2E6B3E;font-size:13px;font-family:monospace;text-align:right;">-&#8377;{float(order.discount_amount):,.2f}</td>
        </tr>
        """

    shipping_val = "FREE" if float(order.shipping_charges or 0) == 0 else f"&#8377;{float(order.shipping_charges):,.2f}"
    status_label = ORDER_STATUS_LABELS.get(order.order_status, order.order_status.replace("_", " ").title())

    return f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1.0"></head>
<body style="margin:0;padding:0;background-color:#F5F2EB;font-family:'Helvetica Neue',Helvetica,Arial,sans-serif;color:#111111;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background-color:#F5F2EB;padding:28px 12px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:640px;background-color:#FCFBF8;border:1px solid #DFD9CC;">
          <tr>
            <td style="background-color:#111111;padding:26px 32px;text-align:left;">
              <img src="{esc(logo_src)}" alt="OREVO" style="height:24px;width:auto;display:block;border:0;">
              <div style="font-size:10px;letter-spacing:2.4px;color:#B9B2A4;margin-top:8px;text-transform:uppercase;">WEAR YOUR IDENTITY.</div>
            </td>
          </tr>
          <tr>
            <td style="padding:32px;">
              <div style="font-size:11px;letter-spacing:2px;color:#6E6A63;text-transform:uppercase;margin-bottom:6px;">ORDER #{esc(order.order_number)}</div>
              <h1 style="margin:0 0 12px 0;font-size:24px;line-height:1.2;letter-spacing:-0.3px;color:#111111;">{esc(heading)}</h1>
              <p style="margin:0 0 22px 0;font-size:14px;line-height:1.6;color:#3A3732;">Hello <strong>{esc(order.full_name)}</strong>,<br>{esc(intro_text)}</p>

              <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#F5F2EB;border:1px solid #E5DFD2;padding:14px 16px;margin-bottom:22px;">
                <tr>
                  <td style="padding:4px 0;color:#6E6A63;font-size:12px;">Order ID</td>
                  <td style="padding:4px 0;color:#111111;font-size:12px;font-family:monospace;font-weight:700;text-align:right;">{esc(order.order_number)}</td>
                </tr>
                <tr>
                  <td style="padding:4px 0;color:#6E6A63;font-size:12px;">Order Date &amp; Time</td>
                  <td style="padding:4px 0;color:#111111;font-size:12px;text-align:right;">{esc(order_dt)}</td>
                </tr>
                <tr>
                  <td style="padding:4px 0;color:#6E6A63;font-size:12px;">Order Status</td>
                  <td style="padding:4px 0;color:#111111;font-size:12px;font-weight:700;text-transform:uppercase;text-align:right;">{esc(status_label)}</td>
                </tr>
                <tr>
                  <td style="padding:4px 0;color:#6E6A63;font-size:12px;">Payment Status</td>
                  <td style="padding:4px 0;color:#111111;font-size:12px;font-weight:700;text-transform:uppercase;text-align:right;">{esc(order.payment_method)} &middot; {esc(order.payment_status.upper())}</td>
                </tr>
                <tr>
                  <td style="padding:4px 0;color:#6E6A63;font-size:12px;">{esc('Transaction Reference' if order.payment_method == 'COD' else 'Razorpay Payment ID')}</td>
                  <td style="padding:4px 0;color:#111111;font-size:12px;font-family:monospace;text-align:right;">{esc(payment_ref)}</td>
                </tr>
                {est_delivery_row}
              </table>

              <div style="font-size:11px;letter-spacing:1.8px;text-transform:uppercase;color:#111111;font-weight:700;border-bottom:2px solid #111111;padding-bottom:6px;margin-bottom:4px;">ITEMS IN YOUR ORDER</div>
              <table role="presentation" width="100%" cellspacing="0" cellpadding="0">
                {"".join(item_rows_html)}
              </table>

              {custom_studio_block}

              <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="margin-top:16px;">
                <tr>
                  <td style="padding:4px 0;color:#6E6A63;font-size:13px;">Subtotal</td>
                  <td style="padding:4px 0;color:#111111;font-size:13px;font-family:monospace;text-align:right;">&#8377;{float(order.subtotal):,.2f}</td>
                </tr>
                {discount_row}
                <tr>
                  <td style="padding:4px 0;color:#6E6A63;font-size:13px;">Shipping</td>
                  <td style="padding:4px 0;color:#111111;font-size:13px;font-family:monospace;text-align:right;">{shipping_val}</td>
                </tr>
                <tr>
                  <td style="padding:10px 0 4px 0;border-top:2px solid #111111;color:#111111;font-size:16px;font-weight:700;">Total Amount Paid</td>
                  <td style="padding:10px 0 4px 0;border-top:2px solid #111111;color:#111111;font-size:16px;font-family:monospace;font-weight:700;text-align:right;">&#8377;{float(order.total_amount):,.2f}</td>
                </tr>
              </table>

              <div style="margin-top:24px;padding:16px;background:#F5F2EB;border:1px solid #E5DFD2;">
                <div style="font-size:11px;letter-spacing:1.6px;text-transform:uppercase;color:#6E6A63;font-weight:700;margin-bottom:6px;">SHIPPING ADDRESS &amp; CONTACT</div>
                <div style="font-size:13px;line-height:1.55;color:#111111;">
                  <strong>{esc(order.full_name)}</strong><br>
                  {esc(order.shipping_address)}<br>
                  {esc(order.city)}, {esc(order.state)} - {esc(order.pin_code)}<br>
                  Phone: <span style="font-family:monospace;">{esc(order.phone)}</span>
                </div>
              </div>

              <div style="margin-top:26px;text-align:left;">
                <a href="{esc(order_link)}" style="display:inline-block;background:#111111;color:#FCFBF8;text-decoration:none;padding:12px 24px;font-size:12px;letter-spacing:1.6px;font-weight:700;text-transform:uppercase;">VIEW ORDER DETAILS</a>
                <a href="{esc(track_link)}" style="display:inline-block;margin-left:10px;border:1px solid #111111;color:#111111;text-decoration:none;padding:11px 22px;font-size:12px;letter-spacing:1.6px;font-weight:700;text-transform:uppercase;">TRACK ORDER</a>
              </div>
            </td>
          </tr>
          <tr>
            <td style="background-color:#111111;padding:20px 32px;color:#B9B2A4;font-size:12px;line-height:1.6;">
              <strong style="color:#FFFFFF;">OREVO STUDIO SUPPORT</strong><br>
              Email: <a href="mailto:{esc(support_info['support_email'])}" style="color:#EAE5DA;">{esc(support_info['support_email'])}</a> &middot;
              Phone: <span style="color:#EAE5DA;">{esc(support_info['support_phone'])}</span>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""


def build_order_confirmation_email(order: Order, payment=None) -> dict:
    support_info = _get_support_and_delivery_settings(order)
    payment_ref = _latest_payment_ref(order, payment)
    custom_order = _load_linked_custom_order(order)
    logo_bytes = _logo_bytes()
    logo_cid = make_msgid(domain="orevo.in").strip("<>") if logo_bytes else None
    logo_src = f"cid:{logo_cid}" if logo_cid else f"{_base_url()}/static/images/orevo-logo-light.png"

    subject = f"Your OREVO Order is Confirmed! | Order #{order.order_number}"
    heading = "YOUR OREVO ORDER IS CONFIRMED."
    intro = (
        f"Thank you for choosing OREVO. Your payment ({payment_ref}) has been verified and "
        "your order is now confirmed for fulfillment."
    )
    html_body = _render_orevo_email_html(
        order=order,
        heading=heading,
        intro_text=intro,
        payment_ref=payment_ref,
        logo_src=logo_src,
        support_info=support_info,
        custom_order=custom_order,
    )

    lines = [
        f"OREVO — {heading}",
        f"Customer: {order.full_name}",
        f"Order ID: {order.order_number}",
        f"Order Date: {order.created_at.strftime('%d %b %Y, %I:%M %p UTC') if order.created_at else ''}",
        f"Payment Status: {order.payment_method} - {order.payment_status.upper()}",
        f"Razorpay Payment ID: {payment_ref}",
        "",
        "Items:",
    ]
    for item in order.items:
        color_txt = item.color or infer_product_color(item.product_name)
        line = f"- {item.product_name} | Size: {item.size} | Colour: {color_txt} | Qty: {item.quantity} | Unit: ₹{float(item.unit_price):,.2f} | Total: ₹{float(item.line_total):,.2f}"
        if item.customization_details:
            line += f" | Customization: {item.customization_details}"
        lines.append(line)
    if custom_order:
        lines.append(f"Linked Custom Design: {custom_order.reference_number} ({custom_order.tshirt_type}, {custom_order.tshirt_color}, {custom_order.print_placement})")
    lines.extend(
        [
            "",
            f"Subtotal: ₹{float(order.subtotal):,.2f}",
            f"Total Paid: ₹{float(order.total_amount):,.2f}",
            f"Shipping To: {order.shipping_address}, {order.city}, {order.state} - {order.pin_code}",
            f"Contact Phone: {order.phone}",
        ]
    )
    if support_info.get("estimated_delivery"):
        lines.append(f"Estimated Delivery: {support_info['estimated_delivery']}")
    lines.extend(
        [
            f"View Order: {_base_url()}/order-confirmation/{order.order_number}",
            f"Support: {support_info['support_email']} | {support_info['support_phone']}",
        ]
    )
    return {
        "subject": subject,
        "html_body": html_body,
        "text_body": "\n".join(lines),
        "logo_bytes": logo_bytes,
        "logo_cid": logo_cid,
    }


def build_order_status_email(order: Order, new_status: str, note: str = "") -> dict:
    support_info = _get_support_and_delivery_settings(order)
    payment_ref = _latest_payment_ref(order)
    custom_order = _load_linked_custom_order(order)
    logo_bytes = _logo_bytes()
    logo_cid = make_msgid(domain="orevo.in").strip("<>") if logo_bytes else None
    logo_src = f"cid:{logo_cid}" if logo_cid else f"{_base_url()}/static/images/orevo-logo-light.png"

    status_label = ORDER_STATUS_LABELS.get(new_status, new_status.replace("_", " ").title())
    status_msg = STATUS_CUSTOMER_MESSAGES.get(new_status, f"Your OREVO order status has been updated to {status_label}.")
    if note:
        status_msg = f"{status_msg} Note from studio: {note}"

    subject = f"OREVO Order Update: {status_label} | Order #{order.order_number}"
    heading = f"ORDER STATUS: {status_label.upper()}"
    html_body = _render_orevo_email_html(
        order=order,
        heading=heading,
        intro_text=status_msg,
        payment_ref=payment_ref,
        logo_src=logo_src,
        support_info=support_info,
        custom_order=custom_order,
    )
    text_body = (
        f"OREVO Order Update\n"
        f"Hello {order.full_name},\n\n"
        f"{status_msg}\n\n"
        f"Order ID: {order.order_number}\n"
        f"Current Status: {status_label}\n"
        f"Total Amount: ₹{float(order.total_amount):,.2f}\n"
        f"View Order: {_base_url()}/order-confirmation/{order.order_number}\n"
        f"Support: {support_info['support_email']} | {support_info['support_phone']}"
    )
    return {
        "subject": subject,
        "html_body": html_body,
        "text_body": text_body,
        "logo_bytes": logo_bytes,
        "logo_cid": logo_cid,
    }


def _items_whatsapp_summary(order: Order) -> str:
    parts = []
    for item in order.items:
        color_txt = item.color or infer_product_color(item.product_name)
        s = f"{item.product_name} ({item.size}, {color_txt} x {item.quantity})"
        if item.customization_details:
            s += f" [Custom: {item.customization_details}]"
        parts.append(s)
    return "; ".join(parts)


def build_order_confirmation_whatsapp(order: Order, payment=None) -> dict:
    support_info = _get_support_and_delivery_settings(order)
    payment_ref = _latest_payment_ref(order, payment)
    custom_order = _load_linked_custom_order(order)
    items_summary = _items_whatsapp_summary(order)
    if custom_order and f"CustomRef:{custom_order.reference_number}" not in items_summary:
        items_summary += f" | Custom Studio Ref: {custom_order.reference_number} ({custom_order.tshirt_type}, {custom_order.tshirt_color})"

    order_link = f"{_base_url()}/order-confirmation/{order.order_number}"
    address_line = f"{order.shipping_address}, {order.city}, {order.state} - {order.pin_code}"

    pay_state_lbl = "PAID" if order.payment_status == "paid" else ("CASH ON DELIVERY" if order.payment_method == "COD" else order.payment_status.upper())
    amt_lbl = "Amount Paid" if order.payment_status == "paid" else "Total Amount"
    text_body = (
        f"*OREVO — Order Confirmed* ({order.order_number})\n"
        f"Hi {order.full_name}, thank you for wearing your identity with OREVO!\n\n"
        f"*Items:* {items_summary}\n"
        f"*{amt_lbl}:* ₹{float(order.total_amount):,.2f} ({order.payment_method} - {pay_state_lbl})\n"
        f"*Payment Reference:* {payment_ref}\n"
        f"*Shipping To:* {address_line}\n\n"
        f"View full order details: {order_link}\n"
        f"Support: {support_info['support_email']} | {support_info['support_phone']}"
    )
    return {
        "template_name": (current_app.config.get("WHATSAPP_CONFIRMATION_TEMPLATE") or "orevo_order_confirmed").strip(),
        "template_params": [
            order.full_name,
            order.order_number,
            items_summary[:250],
            f"₹{float(order.total_amount):,.2f}",
            payment_ref,
            address_line[:200],
            order_link,
        ],
        "text_body": text_body,
    }


def build_order_status_whatsapp(order: Order, new_status: str, note: str = "") -> dict:
    support_info = _get_support_and_delivery_settings(order)
    status_label = ORDER_STATUS_LABELS.get(new_status, new_status.replace("_", " ").title())
    status_msg = STATUS_CUSTOMER_MESSAGES.get(new_status, f"Your OREVO order status is now {status_label}.")
    if note:
        status_msg = f"{status_msg} ({note})"
    order_link = f"{_base_url()}/order-confirmation/{order.order_number}"
    items_summary = _items_whatsapp_summary(order)

    text_body = (
        f"*OREVO Order Update* — #{order.order_number}\n"
        f"Hi {order.full_name},\n"
        f"*Status:* {status_label}\n"
        f"{status_msg}\n\n"
        f"*Items:* {items_summary}\n"
        f"Track your order: {order_link}\n"
        f"Support: {support_info['support_email']} | {support_info['support_phone']}"
    )
    return {
        "template_name": (current_app.config.get("WHATSAPP_STATUS_TEMPLATE") or "orevo_order_status_update").strip(),
        "template_params": [
            order.full_name,
            order.order_number,
            status_label,
            status_msg[:220],
            order_link,
        ],
        "text_body": text_body,
    }


def send_smtp_email(
    recipient: str,
    subject: str,
    html_body: str,
    text_body: str,
    logo_bytes: bytes = None,
    logo_cid: str = None,
) -> str:
    """Send transactional HTML email via SMTP and return message ID. Raises RuntimeError if unconfigured."""
    st = get_email_integration_status()
    if not st["configured"]:
        raise RuntimeError("Pending Configuration: " + st["message"])

    from_name = (current_app.config.get("MAIL_FROM_NAME") or "OREVO").strip()
    from_email = st["from_email"]
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"{from_name} <{from_email}>"
    msg["To"] = recipient
    msg_id = make_msgid(domain="orevo.in")
    msg["Message-ID"] = msg_id
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")

    if logo_bytes and logo_cid:
        html_part = msg.get_payload()[1]
        html_part.add_related(logo_bytes, maintype="image", subtype="png", cid=f"<{logo_cid}>")

    host = st["host"]
    port = st["port"]
    username = (current_app.config.get("SMTP_USERNAME") or "").strip()
    password = (current_app.config.get("SMTP_PASSWORD") or "").strip()

    if st["use_ssl"]:
        with smtplib.SMTP_SSL(host, port, timeout=15) as server:
            if username and password:
                server.login(username, password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=15) as server:
            if st["use_tls"]:
                server.starttls()
            if username and password:
                server.login(username, password)
            server.send_message(msg)

    return msg_id


def send_whatsapp_cloud_message(
    recipient_phone: str,
    text_body: str,
    template_name: str = None,
    template_params: list = None,
) -> str:
    """Send message via Meta WhatsApp Business Cloud API and return WhatsApp message ID."""
    st = get_whatsapp_integration_status()
    if not st["configured"]:
        raise RuntimeError("Pending Configuration: " + st["message"])

    normalized = normalize_whatsapp_phone(recipient_phone)
    if len(normalized) < 10:
        raise ValueError("Customer WhatsApp mobile number is invalid.")

    token = current_app.config["WHATSAPP_ACCESS_TOKEN"].strip()
    phone_number_id = current_app.config["WHATSAPP_PHONE_NUMBER_ID"].strip()
    api_ver = st["api_version"]
    url = f"https://graph.facebook.com/{api_ver}/{phone_number_id}/messages"

    use_templates = st["use_templates"] and bool(template_name)
    if use_templates:
        lang_code = (current_app.config.get("WHATSAPP_TEMPLATE_LANG") or "en").strip()
        payload = {
            "messaging_product": "whatsapp",
            "to": normalized,
            "type": "template",
            "template": {
                "name": template_name,
                "language": {"code": lang_code},
                "components": [
                    {
                        "type": "body",
                        "parameters": [{"type": "text", "text": str(p)} for p in (template_params or [])],
                    }
                ],
            },
        }
    else:
        payload = {
            "messaging_product": "whatsapp",
            "to": normalized,
            "type": "text",
            "text": {"preview_url": True, "body": text_body},
        }

    resp = requests.post(
        url,
        json=payload,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        timeout=15,
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"WhatsApp API error ({resp.status_code}): {resp.text[:300]}")

    body = resp.json() if resp.content else {}
    messages = body.get("messages") or []
    return messages[0].get("id") if messages else f"wa_{order_id_fallback()}"


def order_id_fallback() -> str:
    return utcnow().strftime("%Y%m%d%H%M%S")


def _execute_notification_record(notif: OrderNotification, order: Order, email_pkg: dict = None, wa_pkg: dict = None) -> OrderNotification:
    notif.attempt_count = (notif.attempt_count or 0) + 1
    notif.last_attempt_at = utcnow()

    if notif.channel == "email":
        if not email_pkg:
            if notif.event_type == "payment_confirmed":
                email_pkg = build_order_confirmation_email(order)
            else:
                payload = json.loads(notif.payload_json) if notif.payload_json else {}
                email_pkg = build_order_status_email(order, payload.get("status", order.order_status), payload.get("note", ""))
        try:
            msg_id = send_smtp_email(
                recipient=notif.recipient,
                subject=email_pkg["subject"],
                html_body=email_pkg["html_body"],
                text_body=email_pkg["text_body"],
                logo_bytes=email_pkg.get("logo_bytes"),
                logo_cid=email_pkg.get("logo_cid"),
            )
            notif.status = "sent"
            notif.provider_message_id = msg_id
            notif.error_message = None
            notif.sent_at = utcnow()
        except Exception as exc:
            notif.status = "failed"
            notif.error_message = str(exc)[:1000]

    elif notif.channel == "whatsapp":
        if not order.whatsapp_consent:
            notif.status = "skipped"
            notif.error_message = "Customer did not consent to WhatsApp notifications."
            db.session.commit()
            return notif

        if not wa_pkg:
            if notif.event_type == "payment_confirmed":
                wa_pkg = build_order_confirmation_whatsapp(order)
            else:
                payload = json.loads(notif.payload_json) if notif.payload_json else {}
                wa_pkg = build_order_status_whatsapp(order, payload.get("status", order.order_status), payload.get("note", ""))
        try:
            msg_id = send_whatsapp_cloud_message(
                recipient_phone=notif.recipient,
                text_body=wa_pkg["text_body"],
                template_name=wa_pkg.get("template_name"),
                template_params=wa_pkg.get("template_params"),
            )
            notif.status = "sent"
            notif.provider_message_id = msg_id
            notif.error_message = None
            notif.sent_at = utcnow()
        except Exception as exc:
            notif.status = "failed"
            notif.error_message = str(exc)[:1000]

    db.session.commit()
    return notif


def _get_or_create_notification(
    order: Order,
    channel: str,
    event_type: str,
    event_key: str,
    recipient: str,
    subject: str,
    payload_dict: dict,
    provider: str,
):
    existing = OrderNotification.query.filter_by(event_key=event_key, channel=channel).first()
    if existing:
        return existing, False

    row = OrderNotification(
        order_id=order.id,
        channel=channel,
        event_type=event_type,
        event_key=event_key,
        recipient=recipient,
        subject=subject,
        payload_json=json.dumps(payload_dict),
        status="pending",
        provider=provider,
    )
    db.session.add(row)
    try:
        db.session.commit()
        return row, True
    except IntegrityError:
        db.session.rollback()
        return OrderNotification.query.filter_by(event_key=event_key, channel=channel).first(), False


def dispatch_payment_confirmed_notifications(order: Order, payment=None) -> list:
    """
    Idempotently send confirmation email and WhatsApp message after verified payment.
    Unique event_key ensures duplicate webhooks never send duplicate notifications.
    """
    event_key = f"order:{order.id}:payment_confirmed"
    results = []

    email_pkg = build_order_confirmation_email(order, payment=payment)
    email_notif, created_email = _get_or_create_notification(
        order=order,
        channel="email",
        event_type="payment_confirmed",
        event_key=event_key,
        recipient=order.email,
        subject=email_pkg["subject"],
        payload_dict={"order_number": order.order_number, "payment_ref": _latest_payment_ref(order, payment)},
        provider="smtp",
    )
    if created_email and email_notif:
        results.append(_execute_notification_record(email_notif, order, email_pkg=email_pkg))
    elif email_notif:
        results.append(email_notif)

    wa_target = normalize_whatsapp_phone(order.whatsapp_number or order.phone)
    wa_pkg = build_order_confirmation_whatsapp(order, payment=payment)
    wa_notif, created_wa = _get_or_create_notification(
        order=order,
        channel="whatsapp",
        event_type="payment_confirmed",
        event_key=event_key,
        recipient=wa_target or order.phone,
        subject=f"WhatsApp Confirmation ({order.order_number})",
        payload_dict={"order_number": order.order_number, "template_name": wa_pkg["template_name"]},
        provider="whatsapp_cloud_api",
    )
    if created_wa and wa_notif:
        results.append(_execute_notification_record(wa_notif, order, wa_pkg=wa_pkg))
    elif wa_notif:
        results.append(wa_notif)

    if order.user_id and (created_email or created_wa):
        record_customer_notification(
            user_id=order.user_id,
            notification_type="payment_confirmed",
            title=f"Payment Confirmed · {order.order_number}",
            message=f"Payment ({_latest_payment_ref(order, payment)}) verified for ₹{float(order.total_amount):,.2f}. Your order is confirmed.",
            order_id=order.id,
            action_url=f"/account#orders?order={order.order_number}",
        )

    return results


def dispatch_order_status_notifications(order: Order, new_status: str, history_id: int = None, note: str = "") -> list:
    """Send customer email & WhatsApp status update whenever admin updates order status."""
    event_key = f"order:{order.id}:status:{new_status}:{history_id or utcnow().strftime('%Y%m%d%H%M%S%f')}"
    results = []

    email_pkg = build_order_status_email(order, new_status=new_status, note=note)
    email_notif, created_email = _get_or_create_notification(
        order=order,
        channel="email",
        event_type="status_update",
        event_key=event_key,
        recipient=order.email,
        subject=email_pkg["subject"],
        payload_dict={"status": new_status, "note": note},
        provider="smtp",
    )
    if created_email and email_notif:
        results.append(_execute_notification_record(email_notif, order, email_pkg=email_pkg))

    wa_target = normalize_whatsapp_phone(order.whatsapp_number or order.phone)
    wa_pkg = build_order_status_whatsapp(order, new_status=new_status, note=note)
    wa_notif, created_wa = _get_or_create_notification(
        order=order,
        channel="whatsapp",
        event_type="status_update",
        event_key=event_key,
        recipient=wa_target or order.phone,
        subject=f"WhatsApp Status ({ORDER_STATUS_LABELS.get(new_status, new_status)})",
        payload_dict={"status": new_status, "note": note, "template_name": wa_pkg["template_name"]},
        provider="whatsapp_cloud_api",
    )
    if created_wa and wa_notif:
        results.append(_execute_notification_record(wa_notif, order, wa_pkg=wa_pkg))

    if order.user_id and (created_email or created_wa):
        label = ORDER_STATUS_LABELS.get(new_status, new_status.replace("_", " ").title())
        msg = STATUS_CUSTOMER_MESSAGES.get(new_status, f"Order status updated to {label}.")
        if note:
            msg = f"{msg} ({note})"
        record_customer_notification(
            user_id=order.user_id,
            notification_type=new_status,
            title=f"{label} · {order.order_number}",
            message=msg,
            order_id=order.id,
            action_url=f"/account#tracking?order={order.order_number}",
        )

    return results


def record_customer_notification(
    user_id: int,
    notification_type: str,
    title: str,
    message: str,
    order_id: int = None,
    action_url: str = None,
):
    """Persist an in-account customer notification in MySQL (`notifications` table)."""
    if not user_id:
        return None
    row = CustomerNotification(
        user_id=user_id,
        order_id=order_id,
        notification_type=notification_type,
        title=title[:180],
        message=message,
        action_url=action_url,
        is_read=False,
    )
    db.session.add(row)
    db.session.commit()
    return row


def send_email_verification_message(user, target_email: str, otp_code: str, raw_token: str, purpose: str = "signup_verify") -> dict:
    """Send branded OREVO email containing both 6-digit OTP and one-click verification link."""
    esc = html.escape
    support_info = _get_support_and_delivery_settings()
    logo_bytes = _logo_bytes()
    logo_cid = make_msgid(domain="orevo.in").strip("<>") if logo_bytes else None
    logo_src = f"cid:{logo_cid}" if logo_cid else f"{_base_url()}/static/images/orevo-logo-light.png"
    verify_url = f"{_base_url()}/verify-email?token={raw_token}"

    heading = "VERIFY YOUR EMAIL ADDRESS." if purpose == "signup_verify" else "CONFIRM YOUR NEW EMAIL."
    subject = "Verify Your OREVO Account Email" if purpose == "signup_verify" else "Confirm Your New OREVO Email Address"
    html_body = f"""<!DOCTYPE html>
<html><body style="margin:0;padding:24px;background:#F5F2EB;font-family:Helvetica,Arial,sans-serif;color:#111111;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:580px;margin:0 auto;background:#FCFBF8;border:1px solid #DFD9CC;">
    <tr><td style="background:#111111;padding:24px 28px;"><img src="{esc(logo_src)}" alt="OREVO" style="height:22px;width:auto;display:block;"><div style="font-size:10px;letter-spacing:2px;color:#B9B2A4;margin-top:8px;">BEYOND BASIC.</div></td></tr>
    <tr><td style="padding:28px;">
      <h2 style="margin:0 0 12px 0;font-size:20px;">{esc(heading)}</h2>
      <p style="font-size:14px;line-height:1.6;color:#3A3732;">Hello <strong>{esc(user.full_name)}</strong>,<br>Use the verification code below or click the button to verify your email address and unlock your linked OREVO order history.</p>
      <div style="margin:20px 0;padding:16px;background:#F5F2EB;border:1px solid #DFD9CC;text-align:center;">
        <div style="font-size:11px;letter-spacing:1.6px;color:#6E6A63;margin-bottom:6px;">ONE-TIME VERIFICATION CODE</div>
        <div style="font-size:28px;font-weight:700;letter-spacing:6px;font-family:monospace;">{esc(otp_code)}</div>
      </div>
      <a href="{esc(verify_url)}" style="display:inline-block;background:#111111;color:#FCFBF8;text-decoration:none;padding:12px 24px;font-size:12px;letter-spacing:1.6px;font-weight:700;">VERIFY EMAIL NOW</a>
      <p style="font-size:12px;color:#6E6A63;margin-top:20px;">If you did not request this, you can safely ignore this email. Support: {esc(support_info['support_email'])}</p>
    </td></tr>
  </table>
</body></html>"""
    text_body = (
        f"OREVO — {heading}\n\n"
        f"Hello {user.full_name},\n"
        f"Verification Code (OTP): {otp_code}\n"
        f"Or verify via link: {verify_url}\n"
    )
    try:
        msg_id = send_smtp_email(target_email, subject, html_body, text_body, logo_bytes=logo_bytes, logo_cid=logo_cid)
        return {"sent": True, "message_id": msg_id}
    except Exception as exc:
        return {"sent": False, "error": str(exc)}


def send_password_reset_message(user, otp_code: str, raw_token: str) -> dict:
    """Send branded OREVO password reset link and code."""
    esc = html.escape
    support_info = _get_support_and_delivery_settings()
    logo_bytes = _logo_bytes()
    logo_cid = make_msgid(domain="orevo.in").strip("<>") if logo_bytes else None
    logo_src = f"cid:{logo_cid}" if logo_cid else f"{_base_url()}/static/images/orevo-logo-light.png"
    reset_url = f"{_base_url()}/reset-password?token={raw_token}"

    subject = "Reset Your OREVO Account Password"
    html_body = f"""<!DOCTYPE html>
<html><body style="margin:0;padding:24px;background:#F5F2EB;font-family:Helvetica,Arial,sans-serif;color:#111111;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:580px;margin:0 auto;background:#FCFBF8;border:1px solid #DFD9CC;">
    <tr><td style="background:#111111;padding:24px 28px;"><img src="{esc(logo_src)}" alt="OREVO" style="height:22px;width:auto;display:block;"><div style="font-size:10px;letter-spacing:2px;color:#B9B2A4;margin-top:8px;">WEAR YOUR IDENTITY.</div></td></tr>
    <tr><td style="padding:28px;">
      <h2 style="margin:0 0 12px 0;font-size:20px;">RESET YOUR PASSWORD.</h2>
      <p style="font-size:14px;line-height:1.6;color:#3A3732;">Hello <strong>{esc(user.full_name)}</strong>,<br>We received a request to reset your OREVO password. This link and code expire in 60 minutes.</p>
      <div style="margin:20px 0;padding:16px;background:#F5F2EB;border:1px solid #DFD9CC;text-align:center;">
        <div style="font-size:11px;letter-spacing:1.6px;color:#6E6A63;margin-bottom:6px;">RESET CODE</div>
        <div style="font-size:28px;font-weight:700;letter-spacing:6px;font-family:monospace;">{esc(otp_code)}</div>
      </div>
      <a href="{esc(reset_url)}" style="display:inline-block;background:#111111;color:#FCFBF8;text-decoration:none;padding:12px 24px;font-size:12px;letter-spacing:1.6px;font-weight:700;">RESET PASSWORD</a>
      <p style="font-size:12px;color:#6E6A63;margin-top:20px;">If you did not request a reset, your password remains unchanged. Support: {esc(support_info['support_email'])}</p>
    </td></tr>
  </table>
</body></html>"""
    text_body = (
        f"OREVO Password Reset\n\n"
        f"Hello {user.full_name},\n"
        f"Reset Code: {otp_code}\n"
        f"Reset Link: {reset_url}\n"
    )
    try:
        msg_id = send_smtp_email(user.email, subject, html_body, text_body, logo_bytes=logo_bytes, logo_cid=logo_cid)
        return {"sent": True, "message_id": msg_id}
    except Exception as exc:
        return {"sent": False, "error": str(exc)}


def retry_failed_notifications_for_order(order: Order) -> dict:
    """Retry any failed/pending notifications for an order without creating duplicate orders."""
    retried = []
    # If paid order somehow lacks confirmation logs (e.g., created prior to migration), backfill once idempotently
    if order.payment_status == "paid":
        existing_conf = OrderNotification.query.filter_by(
            order_id=order.id, event_key=f"order:{order.id}:payment_confirmed"
        ).count()
        if existing_conf == 0:
            backfilled = dispatch_payment_confirmed_notifications(order)
            retried.extend([n.to_dict() for n in backfilled])

    pending_or_failed = OrderNotification.query.filter(
        OrderNotification.order_id == order.id,
        OrderNotification.status.in_(["failed", "pending"]),
    ).all()
    for notif in pending_or_failed:
        # Avoid double-executing something just created by backfill above
        if any(r["id"] == notif.id for r in retried):
            continue
        updated = _execute_notification_record(notif, order)
        retried.append(updated.to_dict())

    log_audit(
        "order_notifications_retried",
        "order",
        order.id,
        f"Retried {len(retried)} notifications for {order.order_number}",
    )
    db.session.commit()
    return {
        "order_number": order.order_number,
        "retried_count": len(retried),
        "notifications": [n.to_dict() for n in OrderNotification.query.filter_by(order_id=order.id).order_by(OrderNotification.created_at.desc()).all()],
    }


def retry_single_notification(notif: OrderNotification) -> OrderNotification:
    if notif.status == "sent":
        raise ValueError("This notification was already sent.")
    order = notif.order
    return _execute_notification_record(notif, order)
