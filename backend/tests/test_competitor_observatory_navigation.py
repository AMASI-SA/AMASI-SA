"""Navigation retry contracts at a synthetic browser boundary; no live requests."""
import asyncio
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from competitor_observatory.collector import navigate_public_page


URL = "https://shop.example/all"


class Response:
    def __init__(self, status, headers=None):
        self.status, self.headers = status, headers or {}

    async def all_headers(self):
        return self.headers


class Page:
    def __init__(self, *outcomes, cancel_during_wait=False):
        self.outcomes = list(outcomes)
        self.calls, self.delays = [], []
        self.cancel_during_wait = cancel_during_wait

    async def goto(self, url, **kwargs):
        self.calls.append(url)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def wait_for_timeout(self, ms):
        self.delays.append(ms)
        if self.cancel_during_wait:
            raise asyncio.CancelledError


@pytest.mark.parametrize("headers", [
    {}, {"retry-after": "0"}, {"retry-after": "2"},
    {"retry-after": "3600"}, {"retry-after": "not-a-delay"},
])
def test_rate_limited_navigation_returns_original_response_without_retry(headers):
    limited = Response(429, headers)
    page = Page(limited, Response(200))
    response, attempts = asyncio.run(navigate_public_page(page, URL))
    assert response is limited and attempts == 1
    assert page.calls == [URL] and page.delays == []


@pytest.mark.parametrize("status", [500, 502, 503, 504])
@pytest.mark.parametrize("headers,delay_ms", [
    ({}, 2000), ({"retry-after": "0"}, 1000),
    ({"retry-after": "10"}, 10000), ({"retry-after": " 3\t"}, 3000),
])
def test_short_transient_retry_waits_at_least_the_requested_seconds(status, headers, delay_ms):
    healthy = Response(200)
    page = Page(Response(status, headers), healthy)
    response, attempts = asyncio.run(navigate_public_page(page, URL))
    assert response is healthy and attempts == 2
    assert page.calls == [URL, URL] and page.delays == [delay_ms]


@pytest.mark.parametrize("value", [
    "11", "9999", "9" * 10000, "", "-1", "+1", "1.5", "NaN", "inf",
    "1, 2", "\u0662", "Fri, 01 Jan 2027 18:00:00 GMT", "tomorrow",
])
def test_retry_directive_outside_supported_short_seconds_is_not_shortened(value):
    unavailable = Response(503, {"retry-after": value})
    page = Page(unavailable, Response(200))
    response, attempts = asyncio.run(navigate_public_page(page, URL))
    assert response is unavailable and attempts == 1
    assert page.calls == [URL] and page.delays == []


def test_persistent_transient_failure_still_has_only_two_attempts():
    first, second = Response(503), Response(503, {"retry-after": "4"})
    page = Page(first, second, Response(200))
    response, attempts = asyncio.run(navigate_public_page(page, URL))
    assert response is second and attempts == 2
    assert len(page.calls) == 2 and page.delays == [2000]


def test_transport_failure_keeps_one_bounded_idempotent_retry():
    healthy = Response(200)
    page = Page(TimeoutError(), healthy)
    response, attempts = asyncio.run(navigate_public_page(page, URL))
    assert response is healthy and attempts == 2
    assert page.delays == [1000]


@pytest.mark.parametrize("during_wait", [False, True])
def test_cancellation_never_starts_another_navigation(during_wait):
    page = Page(Response(503) if during_wait else asyncio.CancelledError(),
                Response(200), cancel_during_wait=during_wait)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(navigate_public_page(page, URL))
    assert page.calls == [URL]
