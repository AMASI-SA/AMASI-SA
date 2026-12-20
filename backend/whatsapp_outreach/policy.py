"""Closed template/market policy. No model chooses recipients or prices."""
import hashlib
import hmac
import os
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

# Conservative whole-halalas allowance: Saudi Cloud API marketing at the
# reviewed December 2026 rate, including up to 15% VAT, rounded upwards.
# Both templates reserve this amount, even if Meta bills the utility lower.
# Stop ahead of the next quarterly rate boundary; never infer future rates.
MESSAGE_ALLOWANCE_HALALAS = 25
RATE_VALID_UNTIL = datetime(2026, 12, 31, tzinfo=timezone.utc)
RATE_SOURCE = "https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing"
TEMPLATES = {
    "cart": {"name": "amasi_abandoned_cart_ar", "body_count": 1,
             "body_text": "مرحبًا {{1}}، بقيت منتجات في سلتك لدى متجر أماسي. يمكنك العودة وإكمال طلبك من الزر أدناه. إذا احتجت مساعدة، رد علينا."},
    "review": {"name": "amasi_delivered_order_review_ar", "body_count": 2,
               "body_text": "مرحبًا {{1}}، نود معرفة رأيك في المنتجات التي استلمتها ضمن طلبك رقم {{2}} من متجر أماسي. شاركنا تقييمك عبر الزر أدناه."},
}
STOP_PAYLOAD = "mezan_outreach_stop_v1"


def phone(value, code=None):
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise ValueError("recipient_phone_missing")
    result = re.sub(r"[+\s()-]", "", str(value))
    if result.startswith("00"):
        result = result[2:]
    if result.startswith("05") and len(result) == 10:
        result = "966" + result[1:]
    elif result.startswith("5") and len(result) == 9 and str(code or "").lstrip("+") == "966":
        result = "966" + result
    if not re.fullmatch(r"9665[0-9]{8}", result):
        raise ValueError("recipient_market_not_priced")
    return result


def customer_key(owner: str, recipient: str) -> str:
    key = os.environ.get("MEZAN_CHANNEL_BINDING_HMAC_KEY", "")
    if len(key) < 32:
        raise ValueError("channel_binding_key_missing")
    raw = f"mezan-outreach-recipient-v1\x1f{owner}\x1f{phone(recipient)}".encode()
    return hmac.new(key.encode(), raw, hashlib.sha256).hexdigest()


def origin(value: str) -> str:
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username
                or parsed.password or parsed.port or parsed.path not in {"", "/"}
                or parsed.query or parsed.fragment or not re.fullmatch(r"[a-z0-9.-]+", parsed.hostname)):
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError("invalid_store_origin") from None
    return f"https://{parsed.hostname}"


def link_suffix(value, expected_origin: str) -> str:
    if not isinstance(value, str) or len(value) > 4096 or any(ord(c) < 32 for c in value):
        raise ValueError("private_link_missing")
    parsed = urlsplit(value)
    if (f"{parsed.scheme}://{parsed.netloc}" != origin(expected_origin)
            or parsed.username or parsed.password or parsed.fragment):
        raise ValueError("private_link_origin_mismatch")
    if (parsed.path.rstrip("/") in {"", "/cart", "/account/rating"}
            and not parsed.query):
        raise ValueError("per_customer_link_required")
    suffix = parsed.path.lstrip("/") + ("?" + parsed.query if parsed.query else "")
    if not suffix or suffix.startswith(("/", "\\")):
        raise ValueError("private_link_missing")
    return suffix


def message_body(kind: str, *, recipient: str, first_name: str, suffix: str, order_number=""):
    item = TEMPLATES[kind]
    texts = [first_name]
    if kind == "review":
        if not str(order_number).strip():
            raise ValueError("order_number_missing")
        texts.append(str(order_number))
    if any(not isinstance(t, str) or not 1 <= len(t) <= 120 for t in texts):
        raise ValueError("template_parameter_invalid")
    return {
        "messaging_product": "whatsapp", "to": phone(recipient), "type": "template",
        "template": {"name": item["name"], "language": {"code": "ar"}, "components": [
            {"type": "body", "parameters": [{"type": "text", "text": t} for t in texts]},
            {"type": "button", "sub_type": "url", "index": "0",
             "parameters": [{"type": "text", "text": suffix}]},
            {"type": "button", "sub_type": "quick_reply", "index": "1",
             "parameters": [{"type": "payload", "payload": STOP_PAYLOAD}]},
        ]},
    }
