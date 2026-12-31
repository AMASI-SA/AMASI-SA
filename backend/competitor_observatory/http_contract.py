"""Versioned, stdlib-only constants for the private observatory transport."""

VERSION = 1
API_PREFIX = "/api/competitor-observatory/worker"
PREVIEW_TIMEOUT_SECONDS = 210
COLLECTION_TIMEOUT_SECONDS = 1200
LEASE_SECONDS = 20
PREVIEW_MAX_BYTES = 2_000_000
COLLECTION_MAX_BYTES = 12_000_000
MAX_PRODUCTS = 10_000
MAX_PAGES = 750
CLAIM_FIELDS = frozenset({"nonce", "attempt", "lease_token", "config_epoch",
                           "configuration_sha256", "definition_key"})
PREVIEW_ERRORS = frozenset({
    "preview_worker_timeout", "preview_worker_unavailable", "preview_worker_invalid_response",
    "preview_worker_response_too_large", "preview_unsupported_source", "preview_configuration_changed",
})
COLLECTION_ERRORS = frozenset({
    "collection_timeout", "collection_failed", "collection_invalid_response",
    "collection_response_too_large", "collection_configuration_changed",
})
