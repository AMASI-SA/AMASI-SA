"""Bounded official read-provider contract; no transport is created here."""
from dataclasses import dataclass, field
from typing import Any

ERROR_CODES = frozenset({"credentials_missing", "authorization_expired", "permission_missing", "rate_limited",
                         "provider_unavailable", "contract_unproven", "disabled", "invalid_configuration",
                         "invalid_response", "pagination_unproven", "request_limit"})


class ProviderReadError(RuntimeError):
    def __init__(self, code, *, retryable=False, retry_after=None):
        self.code = code if code in ERROR_CODES else "provider_unavailable"
        self.retryable = bool(retryable)
        self.retry_after = retry_after
        super().__init__(self.code)


@dataclass(frozen=True)
class ReadPage:
    records: list[dict[str, Any]]
    next_cursor: str | None = None
    complete: bool | None = None
    gaps: tuple[str, ...] = field(default_factory=tuple)
    source_version: str = "unproven"
    country_evidence: str = "unproven"
