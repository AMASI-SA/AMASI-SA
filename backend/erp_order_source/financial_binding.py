"""Local financial-source authority, independent of provider token lifetime.

The original Salla reader's credential/expiry guard is untouched. Local saved
decisions still require the same unique active owner, connected configured
store, selected merchant binding and unchanged authority before/after reading.
No provider credential is selected, decrypted, refreshed or returned here.
"""
from datetime import datetime, timezone

from salla_binding_authority import BINDING_FIELDS, select_merchant_binding

from .service import OWNER_FIELDS, SourceUnavailable


IDENTITY_FIELDS = frozenset({"_id", "user_id", "store_id", "status", "install_mode",
                             "merchant_binding_key", "created_at"})


class FinancialBindingService:
    def __init__(self, db, config, *, clock=None):
        self._db, self.config = db, config
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def now(self):
        value = self._clock()
        if not isinstance(value, datetime) or value.utcoffset() is None:
            raise SourceUnavailable("erp_financial_clock_unavailable")
        return value.astimezone(timezone.utc)

    async def read(self):
        try:
            users = await self._db.users.find({"id": self.config.owner_id}, OWNER_FIELDS,
                                              max_time_ms=1500).limit(2).to_list(length=2)
            if len(users) != 1:
                raise ValueError
            owner = users[0]
            role = str(owner.get("role") or "").strip().lower()
            if (owner.get("id") != self.config.owner_id or not (role == "owner" or owner.get("is_owner") is True)
                    or role == "meta_reviewer" or owner.get("disabled") is True
                    or owner.get("is_active") is False or owner.get("deleted_at")):
                raise ValueError
            integrations = await self._db.salla_integrations.find({"user_id": self.config.owner_id}, BINDING_FIELDS,
                                                                 max_time_ms=1500).limit(2).to_list(length=2)
            if len(integrations) != 1:
                raise ValueError
            current = integrations[0]
            if (type(current.get("store_id")) not in (str, int) or str(current["store_id"]) != self.config.store_id
                    or current.get("status") != "connected"):
                raise ValueError
            rows = await self._db.salla_integrations.find(
                {"store_id": {"$in": [self.config.store_id, int(self.config.store_id)]}}, BINDING_FIELDS,
                max_time_ms=1500).limit(3).to_list(length=3)
            chosen = await select_merchant_binding(self._db, rows, self.config.owner_id)
            if (type(chosen) is not dict or chosen.get("user_id") != self.config.owner_id
                    or chosen.get("_id") != current.get("_id")):
                raise ValueError
            # Credential refresh is not a change in financial-source authority.
            # Re-selecting the merchant after reading still catches any revoked,
            # ambiguous or newly invalid predecessor binding.
            identities = [{key: row[key] for key in IDENTITY_FIELDS if key in row} for row in rows]
            identities.sort(key=lambda row: (str(row.get("user_id")), str(row.get("_id"))))
            return {"owner": owner, "selected_id": current.get("_id"), "bindings": identities}
        except SourceUnavailable:
            raise
        except Exception:
            raise SourceUnavailable("erp_financial_binding_unavailable", diagnostic="source_binding") from None
