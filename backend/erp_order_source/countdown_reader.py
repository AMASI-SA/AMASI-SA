"""Keep the first native header while verifying Salla's remaining seconds."""
from .vendor.salla_original_order_reader import (
    API_PREFIX, SallaOriginalOrderReader, SallaReadError,
)

_FIELD = "pending_payment_ends_at"


class CountdownReader(SallaOriginalOrderReader):
    def _fetch(self, path, session):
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
        # All other fields, including payment state, still compare byte-for-byte.
        return {**result, "data": {**header, _FIELD: first}}
