"""Keep the first native header while verifying Salla's remaining seconds."""
from urllib.parse import urlsplit

from .vendor.salla_original_order_reader import (
    API_PREFIX, SallaOriginalOrderReader, SallaReadError, _canonical,
)

_FIELD = "pending_payment_ends_at"


# Return only fixed protocol labels. Never serialize a provider key or value.
_FIELDS = frozenset("""
    id reference_id urls date updated_at source draft read source_details status
    payment_method payment_methods receipt_image currency amounts exchange_rate
    scope_exchange_rate campaign gateway delivery_method shipping_status
    pending_payment_ends_at has_customer_session features receiver actions
    accepted_payment_methods payment_actions customer notes cod tags items
    is_pending_payment total shipping shipments packages invoice invoices
    checkout_id address_incomplete order_branches total_weight
""".split())
FIELD_CODES = _FIELDS | {"other", "multiple"}


def _changed_field(first, current):
    changed = [name for name in first.keys() | current.keys()
               if name not in first or name not in current
               or _canonical(first[name]) != _canonical(current[name])]
    if len(changed) != 1:
        return "multiple" if changed else "other"
    return changed[0] if changed[0] in _FIELDS else "other"


def _link_origin(value):
    if (type(value) is not str or not value.startswith("https://")
            or "\\" in value or any(ord(c) <= 32 or ord(c) == 127 for c in value)):
        return None
    try:
        link = urlsplit(value)
        if (link.hostname and link.username is None and link.port in (None, 443)
                and link.netloc.isascii() and "%" not in link.netloc):
            return link.netloc
    except ValueError:
        pass
    return None


def _only_links_rotated(first, current):
    # Only flat navigation links can rotate. Never follow links or use their
    # values to infer a payment, order identity, or financial evidence.
    if type(first) is not dict or type(current) is not dict or first.keys() != current.keys():
        return False
    for key, before in first.items():
        after = current[key]
        if _canonical(before) == _canonical(after):
            continue
        origin = _link_origin(before)
        if not origin or origin != _link_origin(after):
            return False
    return True


class CountdownReader(SallaOriginalOrderReader):
    def _fetch(self, path, session):
        result = self._normalized_fetch(path, session)
        if path.startswith(API_PREFIX + "/orders/") and path.endswith("?format=light"):
            header = result["data"]
            self._scope(header, order_id=path.split("/")[-1].split("?")[0])
            first = session.setdefault("first_checked_header", header)
            if first is not header and _canonical(first) != _canonical(header):
                field = _changed_field(first, header)
                if field == "urls" and _only_links_rotated(first.get("urls"), header.get("urls")):
                    # Return the exact first header for the vendor comparison,
                    # hashes and signature. Every later pass still checks it.
                    return {**result, "data": first}
                error = SallaReadError("salla_reader_order_changed")
                error.field_code = field
                raise error
        return result

    def _normalized_fetch(self, path, session):
        start = self._tick()
        result = super()._fetch(path, session)
        if not (path.startswith(API_PREFIX + "/orders/") and path.endswith("?format=light")):
            return result
        header = result["data"]
        seconds = header.get(_FIELD) if type(header) is dict else None
        if type(seconds) is not int or seconds <= 0:
            # Native equality still rejects disappearance, expiry and type changes.
            return result

        # Integer seconds measured anywhere in the HTTP round trip imply a
        # one-second quantization interval. All observations must admit ONE
        # common deadline. Never compare against a sliding tolerance.
        low, high = start + seconds, session["last_tick"] + seconds + 1
        previous = session.get("payment_deadline")
        if previous is None:
            session["payment_deadline"] = (seconds, seconds, low, high)
            return result
        first, last, earliest, latest = previous
        low, high = max(low, earliest), min(high, latest)
        if seconds > last or low >= high:
            raise SallaReadError("salla_reader_deadline_changed")
        session["payment_deadline"] = (first, seconds, low, high)
        # The signed order and its hashes retain the exact first value.
        # The outer comparison checks every other field, including payment state.
        return {**result, "data": {**header, _FIELD: first}}
