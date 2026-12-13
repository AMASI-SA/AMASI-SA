"""Authenticated one-order original-source producer; no financial operations."""
import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone

from salla_binding_authority import BINDING_FIELDS, select_merchant_binding

from .vendor.order_source_wire import (
    MAX_CLOCK_SKEW_SECONDS, MAX_REQUEST_AGE_SECONDS, PURPOSE, _instant, seal_source_response,
)
from .countdown_reader import FIELD_CODES, CountdownReader as SallaOriginalOrderReader
from .vendor.salla_original_order_reader import SallaReadError


_OBSERVATION_STAGES = {
    "salla_reader_order_changed": "header",
    "salla_reader_items_changed": "items",
    "salla_reader_header_items_conflict": "header_items",
    "salla_reader_deadline_changed": "deadline",
}


class SourceUnavailable(ValueError):
    """Fixed diagnostics only; never retain upstream exceptions or payloads."""

    def __init__(self, reason, *, diagnostic="source_unavailable", stage=None, field=None):
        super().__init__(reason)
        self.stage = stage if diagnostic == "observation_changed" and stage in _OBSERVATION_STAGES.values() else None
        self.field = field if self.stage == "header" and type(field) is str and field in FIELD_CODES else None
        self.diagnostic = diagnostic if diagnostic in _SAFE_DIAGNOSTICS else "source_unavailable"


# This allowlist is a reviewed protocol surface, not provider error text.
_SAFE_DIAGNOSTICS = frozenset({
    "source_unavailable", "source_binding", "provider_auth", "provider_http",
    "provider_transport", "provider_timeout", "items_incomplete",
    "observation_changed", "store_identity", "provider_contract",
})
_READER_CATEGORIES = {
    "salla_reader_access_denied": "provider_auth",
    "salla_reader_http_status_rejected": "provider_http",
    "salla_reader_http_failed": "provider_transport",
    "salla_reader_observation_expired": "provider_timeout",
    "salla_reader_items_truncated": "items_incomplete",
    "salla_reader_native_item_incomplete": "items_incomplete",
    "salla_reader_items_invalid": "items_incomplete",
    "salla_reader_pagination_invalid": "items_incomplete",
    "salla_reader_pagination_changed": "items_incomplete",
    "salla_reader_pagination_missing": "items_incomplete",
    "salla_reader_page_limit_exceeded": "items_incomplete",
    "salla_reader_item_limit_exceeded": "items_incomplete",
    "salla_reader_deadline_changed": "observation_changed",
    "salla_reader_order_changed": "observation_changed",
    "salla_reader_items_changed": "observation_changed",
    "salla_reader_header_items_conflict": "observation_changed",
    "salla_reader_store_scope_mismatch": "store_identity",
    "salla_reader_order_scope_mismatch": "store_identity",
}


def _safe_reader_diagnostic(error):
    # Fixed string from SallaReadError only; never expose arbitrary exception data.
    return _READER_CATEGORIES.get(str(error), "provider_contract")


OWNER_FIELDS = {"_id": 1, "id": 1, "role": 1, "is_owner": 1,
                "disabled": 1, "is_active": 1, "deleted_at": 1}
INTEGRATION_FIELDS = {**BINDING_FIELDS, "token_revision": 1, "access_token_encrypted": 1}


def utc_now():
    return datetime.now(timezone.utc)


def _aware(value):
    if not isinstance(value, datetime):
        raise SourceUnavailable("erp_source_binding_unavailable")
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _decrypt(ciphertext):
    # The server already owns this encryption module. No token, encryption key,
    # OAuth client secret or refresh token leaves Mezan.
    from salla_integration.crypto import decrypt_token
    return decrypt_token(ciphertext)


@dataclass(frozen=True, repr=False)
class Binding:
    owner: dict
    integration: dict
    merchant_rows: list


class OriginalSourceService:
    def __init__(self, db, config, *, decrypt=None, reader_factory=None, clock=None):
        self._db, self.config = db, config
        self._decrypt = _decrypt if decrypt is None else decrypt
        self._reader_factory = SallaOriginalOrderReader if reader_factory is None else reader_factory
        self._clock = utc_now if clock is None else clock

    def now(self):
        value = self._clock()
        if not isinstance(value, datetime) or value.utcoffset() is None:
            raise SourceUnavailable("erp_source_clock_unavailable")
        return value.astimezone(timezone.utc)

    async def _binding(self):
        try:
            users = await self._db.users.find(
                {"id": self.config.owner_id}, OWNER_FIELDS, max_time_ms=1500,
            ).limit(2).to_list(length=2)
            if len(users) != 1:
                raise SourceUnavailable("erp_source_binding_unavailable")
            owner = users[0]
            role = str(owner.get("role") or "").strip().lower()
            if (owner.get("id") != self.config.owner_id
                    or not (role == "owner" or owner.get("is_owner") is True)
                    or role == "meta_reviewer" or owner.get("disabled") is True
                    or owner.get("is_active") is False or owner.get("deleted_at")):
                raise SourceUnavailable("erp_source_binding_unavailable")
            integrations = await self._db.salla_integrations.find(
                {"user_id": self.config.owner_id}, INTEGRATION_FIELDS, max_time_ms=1500,
            ).limit(2).to_list(length=2)
            if len(integrations) != 1:
                raise SourceUnavailable("erp_source_binding_unavailable")
            current = integrations[0]
            if (type(current.get("store_id")) not in (str, int)
                    or str(current["store_id"]) != self.config.store_id
                    or current.get("status") != "connected"
                    or type(current.get("token_revision")) is not str
                    or not 1 <= len(current["token_revision"]) <= 256
                    or _aware(current.get("expires_at")) <= self.now()):
                raise SourceUnavailable("erp_source_binding_unavailable")
            rows = await self._db.salla_integrations.find(
                {"store_id": {"$in": [self.config.store_id, int(self.config.store_id)]}},
                BINDING_FIELDS, max_time_ms=1500,
            ).limit(3).to_list(length=3)
            chosen = await select_merchant_binding(self._db, rows, self.config.owner_id)
            if (type(chosen) is not dict or chosen.get("user_id") != self.config.owner_id
                    or chosen.get("_id") != current.get("_id")):
                raise SourceUnavailable("erp_source_binding_unavailable")
            encrypted = current.get("access_token_encrypted")
            if type(encrypted) is str:
                encrypted = encrypted.encode("ascii")
            if not isinstance(encrypted, bytes) or not 1 <= len(encrypted) <= 16_384:
                raise SourceUnavailable("erp_source_binding_unavailable")
            current["access_token_encrypted"] = bytes(encrypted)
            # Stable ordering makes a harmless Mongo read-order change neutral.
            rows.sort(key=lambda row: (str(row.get("user_id")), str(row.get("_id"))))
            return Binding(owner, current, rows)
        except SourceUnavailable:
            raise
        except Exception:
            raise SourceUnavailable("erp_source_binding_unavailable", diagnostic="source_binding") from None

    async def read(self, request):
        before = await self._binding()
        try:
            token = self._decrypt(before.integration["access_token_encrypted"])
            reader = self._reader_factory(store_id=self.config.store_id, credential=token,
                                          credential_purpose=PURPOSE, clock=self._clock)
            # The accepted reader has a complete 30-second observation budget.
            # Cancellation cannot create a signature: only the awaited result
            # proceeds through fresh binding checks and sealing below.
            observed = await asyncio.wait_for(asyncio.to_thread(reader.read, request["order_id"]), timeout=31)
        except asyncio.CancelledError:
            raise
        except SallaReadError as error:
            raise SourceUnavailable(
                "erp_source_observation_unavailable",
                diagnostic=_safe_reader_diagnostic(error),
                stage=_OBSERVATION_STAGES.get(str(error)),
                field=getattr(error, "field_code", None),
            ) from None
        except TimeoutError:
            raise SourceUnavailable(
                "erp_source_observation_unavailable", diagnostic="provider_timeout",
            ) from None
        except BaseException:
            raise SourceUnavailable("erp_source_observation_unavailable") from None
        finally:
            token = None
        after = await self._binding()
        if after != before:
            raise SourceUnavailable("erp_source_binding_changed", diagnostic="source_binding")
        try:
            metadata = observed.metadata
            exported = self.now()
            if (metadata.get("store_id") != self.config.store_id
                    or metadata.get("order_id") != request["order_id"]
                    or metadata.get("store_identity_verified") is not True
                    or not -MAX_CLOCK_SKEW_SECONDS <= (exported - _instant(request["requested_at"])).total_seconds()
                    <= MAX_REQUEST_AGE_SECONDS):
                raise SourceUnavailable("erp_source_observation_unavailable")
            return seal_source_response(request, observed.original_order,
                source_revision=metadata["source_revision"], observed_at=metadata["observed_at"],
                exported_at=exported.isoformat(timespec="microseconds"),
                key_id=self.config.key_id, secret=self.config.secret)
        except SourceUnavailable:
            raise
        except Exception:
            raise SourceUnavailable("erp_source_observation_unavailable") from None
