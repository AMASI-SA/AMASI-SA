"""Offline read-retry decisions; no scheduler, transport, credential or sleep.

A future approved read transport may consume this plan. Writes cannot opt in by
mistaking HTTP POST for a mutation: Noon read RPCs also use POST. The operation's
approved semantic classification must establish read_only explicitly.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import math


@dataclass(frozen=True)
class RetryDecision:
    retry: bool
    delay_seconds: float | None
    reason: str


def read_retry_plan(status, *, attempt, read_only=False, retry_after=None, now=None):
    if read_only is not True:
        return RetryDecision(False, None, "operation_not_approved_read")
    if type(attempt) is not int or not 0 <= attempt < 4:
        return RetryDecision(False, None, "attempt_limit")
    if type(status) is not int or status not in {429, 500, 502, 503, 504}:
        return RetryDecision(False, None, "not_retryable")
    delay = float(2 ** attempt)
    if retry_after is not None:
        try:
            if not isinstance(retry_after, str) or len(retry_after) > 100:
                raise ValueError()
            if retry_after.isascii() and retry_after.isdigit():
                requested = float(retry_after)
            else:
                stamp = parsedate_to_datetime(retry_after)
                clock = now or datetime.now(timezone.utc)
                if stamp.utcoffset() is None or clock.utcoffset() is None:
                    raise ValueError()
                requested = max(0, (stamp - clock).total_seconds())
            if not math.isfinite(requested) or requested > 60:
                return RetryDecision(False, None, "retry_after_exceeds_inline_budget")
            delay = max(delay, requested)
        except (ValueError, TypeError, OverflowError):
            return RetryDecision(False, None, "invalid_retry_after")
    return RetryDecision(True, delay, "bounded_read_retry")
