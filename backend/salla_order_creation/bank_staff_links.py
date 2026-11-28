"""Read-only staff navigation from verified source IDs (ADR-001: 9, 11, 14).

The origin and native account/inbox come from protected operator configuration.
No receipt URL, message text, signed attachment URL or bank data is embedded.
Chatwoot retains authentication and its own staff conversation/attachment ACL.
Legacy rows without a stored native account receive no fabricated link.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}\Z", re.ASCII)


def _number(value: Any) -> int | None:
    if type(value) is int and 0 < value < 2**63:
        return value
    if type(value) is str and re.fullmatch(r"[1-9][0-9]{0,18}", value, re.ASCII):
        number = int(value)
        return number if number < 2**63 else None
    return None


def _origin(value: Any) -> str | None:
    if (type(value) is not str or len(value) > 255
            or value != value.strip() or any(c in value for c in "\\\r\n\t%")):
        return None
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        if (parsed.scheme != "https" or not host or not _HOST.fullmatch(host)
                or parsed.username or parsed.password or parsed.port not in (None, 443)
                or parsed.query or parsed.fragment or parsed.path not in ("", "/")
                or host.endswith((".localhost", ".local"))):
            return None
    except ValueError:
        return None
    return "https://" + host


def attach_bank_staff_links(
    payload: dict, *, chatwoot_origin: str | None,
    expected_account_id: Any, expected_inbox_id: Any,
) -> dict:
    """Add trusted same-conversation links to a redacted worklist response.

    Invalid/unconfigured scope simply leaves navigation unavailable. It does
    not authorize any cross-account lookup or proxy private receipt content.
    """
    origin = _origin(chatwoot_origin)
    account = _number(expected_account_id)
    inbox = _number(expected_inbox_id)
    result = {**payload, "items": []}
    for item in payload.get("items", []):
        row = {**item, "staff_conversation_url": None}
        conversation = _number(item.get("conversation_id"))
        if (origin and account and inbox and conversation
                and _number(item.get("account_id")) == account
                and _number(item.get("inbox_id")) == inbox):
            row["staff_conversation_url"] = (
                f"{origin}/app/accounts/{account}/conversations/{conversation}"
            )
        result["items"].append(row)
    return result
