"""Normalize public Retry-After directives without retaining response headers."""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import math
import re


def retry_after_seconds(value, *, now=None):
    """Return the complete announced wait, or None; never shorten a long wait."""
    if not isinstance(value, str) or len(value) > 128:
        return None
    value = value.strip(" \t")
    if re.fullmatch(r"[0-9]+", value):
        return int(value)
    try:
        deadline = parsedate_to_datetime(value)
        if deadline.tzinfo is None or deadline.utcoffset() is None:
            return None
        current = now if now is not None else datetime.now(timezone.utc)
        if current.tzinfo is None or current.utcoffset() is None:
            return None
        return max(0, math.ceil((deadline - current).total_seconds()))
    except (ValueError, TypeError, OverflowError):
        return None
