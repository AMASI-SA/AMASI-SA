"""Pure, account-scoped previews. No network, database or marketplace writes."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
import hashlib
import json
import re
from typing import Iterable


class Provider(str, Enum):
    TRENDYOL = "trendyol"
    NOON = "noon"
    AMAZON = "amazon"


class HandoverMode(str, Enum):
    DROP_OFF = "drop_off"
    PICKUP = "pickup"


def identifier(value: str, field: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip() or len(value) > 256:
        raise ValueError(f"{field}: non-empty, trimmed identifier required")
    return value


def aware(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field}: timezone-aware datetime required")
    return value


def integer(value: int, field: str, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{field}: integer >= {minimum} required")
    return value


def money(value: str | Decimal | None) -> Decimal | None:
    """Preserve decimal source precision; never infer zero or accept binary floats."""
    if value is None or value == "":
        return None
    if not isinstance(value, (str, Decimal)):
        raise ValueError("money: decimal text required")
    text = str(value)
    if not re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]{1,6})?", text):
        raise ValueError("money: finite decimal text with at most 6 decimal places required")
    if sum(char.isdigit() for char in text) > 20:
        raise ValueError("money: amount exceeds supported precision")
    return Decimal(text)


def source_key(*parts: str) -> str:
    encoded = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class AccountScope:
    """Must be derived from authorized server context when a route is added."""
    tenant_id: str
    store_id: str
    provider: Provider
    external_account_id: str
    currency: str = "SAR"

    def __post_init__(self):
        for field in ("tenant_id", "store_id", "external_account_id"):
            identifier(getattr(self, field), field)
        try:
            object.__setattr__(self, "provider", Provider(self.provider))
        except (ValueError, TypeError) as exc:
            raise ValueError("unsupported provider") from exc
        if self.currency != "SAR":
            raise ValueError("initial Saudi slice requires SAR")

    @property
    def key(self) -> str:
        return source_key(self.tenant_id, self.store_id, self.provider.value,
                          self.external_account_id, self.currency)


@dataclass(frozen=True)
class ConnectionReadiness:
    account: AccountScope
    merchant_approved: bool = False
    credentials_configured: bool = False
    read_access_verified: bool = False
    handover_mode: HandoverMode | None = None
    pickup_coverage_confirmed: bool | None = None

    def report(self) -> dict:
        blockers = []
        for name, observed in (
            ("merchant_approval", self.merchant_approved),
            ("credentials", self.credentials_configured),
            ("verified_read_access", self.read_access_verified),
        ):
            if observed is not True:
                blockers.append(name)
        handover = HandoverMode(self.handover_mode) if self.handover_mode is not None else None
        return {
            "provider": self.account.provider.value,
            "local_preview_ready": True,
            "account_prerequisites_met": not blockers,
            "account_blockers": blockers,
            "handover_mode": handover.value if handover else None,
            "pickup_coverage_confirmed": self.pickup_coverage_confirmed,
            "fulfillment_advisory": (
                "pickup_coverage_requires_confirmation"
                if handover == HandoverMode.PICKUP and self.pickup_coverage_confirmed is not True
                else None
            ),
            "live_api_clients_implemented": False,
            "live_writes_implemented": False,
        }


@dataclass(frozen=True)
class SkuBinding:
    account: AccountScope
    external_sku: str
    product_id: str

    def __post_init__(self):
        identifier(self.external_sku, "external_sku")
        identifier(self.product_id, "product_id")


class BindingIndex:
    """Exact SKU matching within one tenant/store/provider/external account."""
    def __init__(self, account: AccountScope, bindings: Iterable[SkuBinding] = ()):
        self.account = account
        self._bindings: dict[str, SkuBinding] = {}
        for binding in bindings:
            self.add(binding)

    def add(self, binding: SkuBinding) -> None:
        if binding.account != self.account:
            raise ValueError("binding belongs to a different account scope")
        existing = self._bindings.get(binding.external_sku)
        if existing is not None and existing.product_id != binding.product_id:
            raise ValueError("conflicting product binding for external SKU")
        self._bindings[binding.external_sku] = binding

    def resolve(self, external_sku: str) -> SkuBinding | None:
        return self._bindings.get(external_sku)


@dataclass(frozen=True)
class InventoryPreview:
    account: AccountScope
    external_sku: str
    product_id: str
    quantity: int
    observed_at: datetime
    executable: bool = field(default=False, init=False)


def preview_inventory(
    account: AccountScope, binding: SkuBinding, *,
    available_to_sell: int, observed_at: datetime, now: datetime,
    verified: bool = False, safety_buffer: int = 0,
) -> InventoryPreview:
    """Use Mezan available-to-sell after reservations; do not subtract them twice."""
    if binding.account != account:
        raise ValueError("binding belongs to a different account scope")
    quantity = integer(available_to_sell, "available_to_sell")
    buffer = integer(safety_buffer, "safety_buffer")
    age = aware(now, "now") - aware(observed_at, "observed_at")
    if verified is not True:
        raise ValueError("inventory source has not been verified")
    if age > timedelta(minutes=5) or age < -timedelta(seconds=30):
        raise ValueError("inventory observation is stale or in the future")
    return InventoryPreview(account, binding.external_sku, binding.product_id,
                            max(0, quantity - buffer), observed_at)


@dataclass(frozen=True)
class OrderLinePreview:
    account: AccountScope
    source_key: str
    external_order_id: str
    external_line_id: str
    external_sku: str
    product_id: str
    quantity: int
    gross_amount: Decimal
    currency: str
    status: str
    occurred_at: datetime
    executable: bool = field(default=False, init=False)


def preview_order_line(
    account: AccountScope, sku_bindings: BindingIndex, *,
    external_order_id: str, external_line_id: str, external_sku: str,
    quantity: int, gross_amount: str | Decimal, currency: str,
    status: str, occurred_at: datetime,
) -> OrderLinePreview:
    """Normalize an already-observed line; source status remains uninterpreted."""
    if sku_bindings.account != account:
        raise ValueError("SKU index belongs to a different account scope")
    for field, value in (("external_order_id", external_order_id),
                         ("external_line_id", external_line_id), ("status", status)):
        identifier(value, field)
    binding = sku_bindings.resolve(external_sku)
    if binding is None:
        raise ValueError("external SKU requires an explicit product binding")
    if currency != account.currency:
        raise ValueError("order currency differs from account currency")
    amount = money(gross_amount)
    if amount is None or amount < 0:
        raise ValueError("gross order amount must be known and nonnegative")
    return OrderLinePreview(
        account, source_key(account.key, "order_line", external_order_id, external_line_id),
        external_order_id, external_line_id, external_sku, binding.product_id,
        integer(quantity, "quantity", 1), amount, currency,
        status, aware(occurred_at, "occurred_at"),
    )
