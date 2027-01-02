"""Evidence-scoped readiness. Saved references are never read authorization."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone

from .contract import ContractError, timestamp
from .providers.amazon import SOURCE_VERSION as AMAZON_ORDER_VERSION
from .reads.noon import SOURCE_VERSION as NOON_ORDER_VERSION
from .reads.trendyol import SOURCE_VERSION as TRENDYOL_ORDER_VERSION

ORDER_VERSIONS = {"amazon_sa": AMAZON_ORDER_VERSION, "noon_ksa": NOON_ORDER_VERSION,
                  "trendyol_ksa": TRENDYOL_ORDER_VERSION}


def _observed(value, now):
    try:
        canonical = timestamp(value)
        return canonical if datetime.fromisoformat(canonical) <= now + timedelta(minutes=5) else None
    except (ContractError, TypeError, ValueError, OverflowError):
        return None


def project_readiness(row, channel, *, credentials_available, status, eligible, now=None):
    now = now or datetime.now(timezone.utc)
    row = row if isinstance(row, dict) else {}
    config = row.get("config") if isinstance(row.get("config"), dict) else {}
    setup = row.get("store_setup_evidence")
    setup_state, setup_at = "unverified", None
    if (isinstance(setup, dict) and setup.get("seller_id") == config.get("seller_id")
            and setup.get("country") == "SA" and isinstance(setup.get("state"), str)
            and setup["state"] in {"verified", "incomplete"}):
        setup_at = _observed(setup.get("observed_at"), now)
        if setup_at:
            setup_state = setup["state"]
    history = row.get("last_successful_read")
    last = None
    if isinstance(history, dict):
        scope = history.get("scope")
        at = _observed(history.get("observed_at"), now)
        if (isinstance(scope, dict) and at and scope.get("resource") == "orders"
                and scope.get("country") == "SA" and scope.get("channel") == channel
                and scope.get("seller_id") == config.get("seller_id")
                and isinstance(scope.get("source_version"), str) and bool(scope["source_version"].strip())
                and len(scope["source_version"]) <= 120
                and type(scope.get("record_count")) is int and 0 <= scope["record_count"] <= 50
                and (scope.get("complete") is None or type(scope.get("complete")) is bool)):
            safe_scope = {key: deepcopy(scope.get(key)) for key in (
                "resource", "country", "channel", "seller_id", "last_updated_after", "last_updated_before",
                "source_version", "record_count", "complete")}
            last = {"observed_at": at, "scope": safe_scope, "current": False}
    proved = bool(last and eligible and status == "ready" and row.get("generation")
                  and row.get("last_read_generation") == row["generation"]
                  and last["scope"]["source_version"] == ORDER_VERSIONS.get(channel)
                  and last["scope"]["last_updated_after"] == config.get("last_updated_after")
                  and last["scope"]["last_updated_before"] == config.get("last_updated_before"))
    if last:
        last["current"] = proved
    state = "proven" if proved else {"authorization_expired": "authorization_expired",
        "permission_missing": "permission_missing", "provider_unavailable": "unreachable"}.get(status, "unproven")
    return {"store_setup": {"state": setup_state, "observed_at": setup_at},
            "secret_reference": {"state": "saved" if config.get("secret_ref") else "missing",
                                 "credentials_available": credentials_available is True},
            "orders_read_permission": {"state": state, "proved_at": last["observed_at"] if proved else None},
            "last_successful_read": last,
            "other_capabilities": {"inventory": "unproven", "shipping": "unproven", "settlement": "unproven"}}
