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


def navigation_refusal(value):
    if (not isinstance(value, dict) or value.get("kind") != "navigation_http_error"
            or type(value.get("status")) is not int or value["status"] != 429):
        return None
    clean = {"kind": "navigation_http_error", "status": 429}
    delay = value.get("retry_after_seconds")
    if type(delay) is int and 0 <= delay < 10 ** 128:
        clean["retry_after_seconds"] = delay
    return clean


def observed_rate_limit(result):
    """Return only a refusal flag and the longest typed wait from this capture."""
    evidence = result.get("evidence") if isinstance(result, dict) else None
    facts = evidence.get("observation_facts") if isinstance(evidence, dict) else None
    errors = facts.get("errors") if isinstance(facts, dict) else None
    refusal = navigation_refusal(evidence.get("provider_refusal")) if isinstance(evidence, dict) else None
    limited = refusal is not None
    waits = [refusal["retry_after_seconds"]] if refusal and "retry_after_seconds" in refusal else []
    for error in errors[:20] if isinstance(errors, list) else []:
        if (isinstance(error, dict) and error.get("kind") == "list_http_error"
                and type(error.get("status")) is int and error["status"] == 429):
            limited = True
            delay = error.get("retry_after_seconds")
            if type(delay) is int and 0 <= delay < 10 ** 128:
                waits.append(delay)
    return limited, max(waits) if waits else None
