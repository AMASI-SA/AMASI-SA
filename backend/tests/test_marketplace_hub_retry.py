from datetime import datetime, timezone
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from marketplace_hub.retry import read_retry_plan


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_only_explicit_read_operations_can_plan_a_retry(status):
    assert read_retry_plan(status, attempt=0).retry is False
    assert read_retry_plan(status, attempt=0, read_only=True).delay_seconds == 1


@pytest.mark.parametrize("status", [200, 400, 401, 403, 404, 409, 422])
def test_permanent_or_auth_errors_never_retry(status):
    assert read_retry_plan(status, attempt=0, read_only=True).retry is False


def test_retry_after_and_attempt_budget_are_honored_without_sleeping():
    assert read_retry_plan(429, attempt=1, read_only=True, retry_after="12").delay_seconds == 12
    assert read_retry_plan(503, attempt=4, read_only=True).retry is False
    assert read_retry_plan(429, attempt=0, read_only=True, retry_after="61").reason == "retry_after_exceeds_inline_budget"
    clock = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
    assert read_retry_plan(429, attempt=0, read_only=True, retry_after="Wed, 30 Dec 2026 12:00:30 GMT", now=clock).delay_seconds == 30


@pytest.mark.parametrize("value", ["NaN", "garbage", "-1", "inf", "9" * 101])
def test_invalid_provider_retry_metadata_is_not_echoed_or_used(value):
    result = read_retry_plan(429, attempt=0, read_only=True, retry_after=value)
    assert result.retry is False
    assert result.reason == "invalid_retry_after"
