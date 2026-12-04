"""Reversible, operator-invoked quarantine of one proven dormant Easy Mode binding."""

from datetime import datetime, timezone

from pymongo import ReadPreference
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from salla_binding_authority import BINDING_FIELDS, select_merchant_binding
from .store_scope import normalize_store_id

ARCHIVE_FIELD = "dormant_binding_quarantine"


class BindingQuarantineRefused(RuntimeError):
    pass


async def quarantine_dormant_binding(db, *, merchant, owner, active_id, dormant_id, apply=False):
    """Preview or atomically detach a specific dormant document from its store."""
    merchant = normalize_store_id(merchant)
    if (not merchant or not merchant.isascii() or not merchant.isdecimal()
            or len(merchant) > 18 or str(int(merchant)) != merchant
            or not owner or active_id == dormant_id):
        raise BindingQuarantineRefused("binding_identity_invalid")

    coll = db.salla_integrations
    variants = [merchant, int(merchant)]

    async def check_and_apply(session=None):
        options = {"session": session} if session is not None else {}
        rows = await coll.find(
            {"store_id": {"$in": variants}}, BINDING_FIELDS,
            max_time_ms=1500, **options,
        ).limit(3).to_list(3)
        active = await select_merchant_binding(db, rows, owner, **options)
        if len(rows) != 2 or not active or active.get("_id") != active_id:
            raise BindingQuarantineRefused("configured_active_binding_not_proven")
        dormant = next((row for row in rows if row.get("_id") == dormant_id), None)
        if not dormant or dormant is active:
            raise BindingQuarantineRefused("dormant_binding_not_proven")
        if not apply:
            return {"status": "quarantine_ready", "merchant": merchant}

        # Fence the exact active binding so a concurrent ownership change
        # cannot commit alongside an archived predecessor. Keep its credentials,
        # status and business timestamps untouched.
        active_filter = dict(active)
        active_filter["merchant_binding_key"] = {"$in": [None, merchant]}
        fenced = await coll.update_one(
            active_filter, {"$set": {"merchant_binding_key": merchant},
                            "$inc": {"binding_quarantine_revision": 1}},
            session=session,
        )
        if fenced.matched_count != 1:
            raise BindingQuarantineRefused("active_binding_changed")

        dormant_filter = {**dormant, ARCHIVE_FIELD: {"$exists": False}}
        saved = await coll.update_one(
            dormant_filter,
            {"$set": {ARCHIVE_FIELD: {
                "original_store_id": dormant["store_id"], "merchant": merchant,
                "approved_owner": owner, "active_binding_id": active_id,
                "reason": "expired_easy_mode_predecessor",
                "recorded_at": datetime.now(timezone.utc),
            }}, "$unset": {"store_id": ""}},
            session=session,
        )
        if saved.matched_count != 1:
            raise BindingQuarantineRefused("dormant_binding_changed")
        return {"status": "quarantined", "merchant": merchant}

    if not apply:
        return await check_and_apply()
    index = (await coll.index_information()).get("salla_merchant_binding_key_unique") or {}
    if index.get("unique") is not True or index.get("sparse") is not True or index.get("key") != [
        ("merchant_binding_key", 1),
    ]:
        raise BindingQuarantineRefused("merchant_key_index_unavailable")
    async with await db.client.start_session() as session:
        return await session.with_transaction(
            check_and_apply, read_concern=ReadConcern("snapshot"),
            write_concern=WriteConcern("majority", j=True),
            read_preference=ReadPreference.PRIMARY,
        )
