"""Keep private assisted-request URLs out of HTTPX logs (ADR-001: 11, 14).

HTTPX logs the complete query string at INFO. A shipping quote can contain a
customer's postal code. The context applies only to the protected request's
async execution; concurrent and later ordinary requests retain their logging.
No logger level, global mute, HTTP transport or OAuth behavior is changed.
"""

from contextlib import contextmanager
from contextvars import ContextVar
import logging
from threading import Lock

_PRIVATE_REQUEST = ContextVar("assisted_private_http_request", default=False)
_INSTALL_LOCK = Lock()


class _PrivateRequestFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not _PRIVATE_REQUEST.get()


_FILTER = _PrivateRequestFilter()


@contextmanager
def private_http_request_logs():
    """Suppress HTTPX URL records during one sensitive request, even on error."""
    logger = logging.getLogger("httpx")
    # One persistent filter reads a task-local flag; never remove filters or
    # change shared levels while another worker is emitting ordinary logs.
    with _INSTALL_LOCK:
        logger.addFilter(_FILTER)
    token = _PRIVATE_REQUEST.set(True)
    try:
        yield
    finally:
        _PRIVATE_REQUEST.reset(token)
