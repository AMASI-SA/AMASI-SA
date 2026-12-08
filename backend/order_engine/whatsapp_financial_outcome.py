"""Owner-reviewed, evidence-derived outcomes for an already linked order.

This is an analytics review, not an accounting posting. A review attests that
returns, stock recovery and direct cost coverage are final for the shown
evidence. It accepts no financial amount. Every read reconstructs the native
evidence and invalidates a changed/reversed review instead of serving stale
realized profit. The route must first resolve an immutable, owner-scoped link.
"""
import asyncio
from datetime import datetime, timedelta, timezone
import re

from .whatsapp_financial_outcome_sources import (
    EvidenceUnavailable, collect_financial_evidence, digest, money, source_indexes,
)
from .whatsapp_sales_outcome_evidence import _ref, build_outcome_record
from .whatsapp_sales_outcomes import STRATEGIES

COLLECTION = "wa_sales_outcome_reviews_v1"
SCHEMA = "wa_sales_outcome_review_v1"
TTL_INDEX = "wa_sales_outcome_review_ttl_v1"
ORDER_INDEX = "wa_sales_outcome_review_order_v1"
TOKEN = re.compile(r"^[a-f0-9]{64}$")
IDENTITY = re.compile(r"^[1-9][0-9]{0,17}$")
READ_TIMEOUT_SECONDS = 8
FINAL_SALE_STATUSES = {"completed", "delivered", "تم التنفيذ", "تم التوصيل"}
REFUND_STATUSES = {"refunded", "cancelled", "canceled", "مسترجع", "مسترجعة", "ملغي", "ملغية"}


def _clock(now):
    value = now or datetime.now(timezone.utc)
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise EvidenceUnavailable("outcome_clock_invalid")
    return value.astimezone(timezone.utc)


def _scope(owner, order_id, order_number, binding_ref, secret, now, retention_until):
    if (type(owner) is not str or not 1 <= len(owner) <= 200
            or type(secret) is not bytes or len(secret) < 32
            or type(binding_ref) is not str or not TOKEN.fullmatch(binding_ref)
            or isinstance(order_id, bool) or not IDENTITY.fullmatch(str(order_id))
            or isinstance(order_number, bool) or not IDENTITY.fullmatch(str(order_number))):
        raise EvidenceUnavailable("outcome_binding_invalid")
    when, expiry = _clock(now), _clock(retention_until)
    if retention_until is None or expiry <= when:
        raise EvidenceUnavailable("outcome_binding_expired")
    return str(order_id), str(order_number), when, min(expiry, when + timedelta(days=90))


async def _review_indexes(db, *, install=False):
    from .whatsapp_financial_outcome_sources import _index_name
    info = await db[COLLECTION].index_information()
    keys = [("owner_ref", 1), ("binding_ref", 1), ("order_ref", 1)]
    order_index = _index_name(info, keys)
    ttl = next((name for name, spec in info.items()
        if list(spec.get("key", [])) == [("expires_at", 1)] and spec.get("expireAfterSeconds") == 0), None)
    if install:
        if not order_index:
            order_index = await db[COLLECTION].create_index(keys, name=ORDER_INDEX)
        if not ttl:
            ttl = await db[COLLECTION].create_index([("expires_at", 1)], expireAfterSeconds=0, name=TTL_INDEX)
    if not ttl or not order_index:
        raise EvidenceUnavailable("outcome_review_indexes_missing")
    return order_index


async def install_financial_outcome_indexes(db):
    """Explicit readiness operation; never called by a read or application start."""
    sources = await source_indexes(db, install=True)
    from order_cost_bounded_reads import bounded_indexes
    costs_and_journals = await bounded_indexes(db, install=True)
    review = await _review_indexes(db, install=True)
    return {"status": "ready", "sources": sources, "costs_and_journals": costs_and_journals, "review": review}


async def verify_financial_outcome_indexes(db):
    from order_cost_bounded_reads import bounded_indexes
    return {"status": "ready", "sources": await source_indexes(db),
        "costs_and_journals": await bounded_indexes(db), "review": await _review_indexes(db)}


def _unavailable(reason):
    return {"status": "unavailable", "review_status": "unavailable", "can_certify": False,
        "payment_observation": "unknown", "financial_state": "unknown",
        "retained_sale_verified": False, "realized_contribution_sar": None,
        "candidate_contribution_sar": None, "evidence_digest": None, "components": {},
        "reasons": [reason], "basis": "posted_native_evidence_and_actual_direct_costs",
        "scope": "order_contribution_before_advertising_and_shared_operating_expenses"}


async def _read(db, *, owner, order_id, order_number, binding_ref, secret,
                now=None, retention_until=None, load_order=None, strategy="unknown", validate_order=None):
    oid, number, when, expiry = _scope(owner, order_id, order_number, binding_ref, secret, now, retention_until)
    review_index = await _review_indexes(db)
    if strategy not in STRATEGIES:
        raise EvidenceUnavailable("outcome_strategy_invalid")
    if load_order is None:
        from .repository import MongoOrderRepository
        from .service import get_order
        async def load_order(scope, reference):
            return await get_order(MongoOrderRepository(db), user_id=scope, order_number=reference)
    order = await load_order(owner, number)
    if str(order.order_id) != oid or str(order.order_number) != number:
        raise EvidenceUnavailable("outcome_order_identity_conflict")
    if validate_order is not None and validate_order(order) is not True:
        raise EvidenceUnavailable("outcome_linked_cart_changed")
    evidence = await collect_financial_evidence(db, owner=owner, number=number, order=order, now=when)
    status = str(order.status or "").strip().lower()
    reasons = evidence["reasons"][:]
    state = evidence["financial_state"]
    if (state == "paid_retained" and status not in FINAL_SALE_STATUSES
            or state == "fully_refunded" and status not in FINAL_SALE_STATUSES | REFUND_STATUSES):
        reasons.append("order_final_status_unverified")
    totals = order.totals
    if str(totals.currency or "").upper() != "SAR":
        reasons.append("outcome_currency_unverified")
    elif evidence["gross_sales_sar"] is not None:
        principal = money(evidence["gross_sales_sar"])
        refunded = money(evidence["refunded_gross_sar"]) if evidence["refunded_gross_sar"] is not None else None
        allowed = {principal} | ({principal - refunded} if refunded is not None else set())
        if money(totals.total) not in allowed:
            reasons.append("outcome_order_amount_conflict")
    from salla_order_creation.checkout_readback import _online_payment_evidence
    observed = _online_payment_evidence(order)
    payment = observed.get("payment_state", "unknown") if observed.get("payment_state_verified") else "unknown"
    if evidence["gross_sales_sar"] is not None:
        if payment in {"pending", "partial"} and state != "fully_refunded":
            reasons.append("outcome_payment_source_conflict")
        elif payment == "unknown" and evidence["proof"].get("fees"):
            # Revenue recognition can establish a receivable without cash.
            # Only the reconciled, original-file-backed posted settlement may
            # supply payment evidence missing from canonical online readback.
            payment = "paid"
    candidate = evidence["candidate_contribution_sar"] if not reasons else None
    components = {field: evidence[field] for field in ("gross_sales_sar", "refunded_gross_sar",
        "net_revenue_sar", "product_cost_sar", "shipping_cost_sar", "payment_fees_sar")}
    # Names, contacts, notes, source documents and internal journal identities
    # are not included in the public response or review audit.
    identity = {"order_id": oid, "order_number": number, "status": status,
        "currency": totals.currency, "total": str(totals.total), "payment": payment}
    fingerprint = digest({"schema": SCHEMA, "binding_ref": binding_ref, "order": identity, "strategy": strategy,
        "evidence": evidence["proof"], "components": components, "reasons": sorted(set(reasons))})
    owner_ref = _ref(secret, owner, "financial_owner", owner)
    order_ref = _ref(secret, owner, "financial_order", oid)
    review_id = _ref(secret, owner, "financial_review", binding_ref + ":" + fingerprint)
    cursor = db[COLLECTION].find({"_id": review_id, "owner_ref": owner_ref,
        "binding_ref": binding_ref, "order_ref": order_ref, "expires_at": {"$gt": when}},
        {"_id": 0, "schema": 1, "evidence_digest": 1, "reviewed_at": 1,
         "finality_confirmed": 1, "costs_complete_confirmed": 1}).hint("_id_").max_time_ms(1000).limit(1)
    try:
        reviews = await cursor.to_list(length=1)
    finally:
        await cursor.close()
    review = reviews[0] if reviews else None
    current = (not reasons and candidate is not None and review is not None
        and review.get("schema") == SCHEMA and review.get("evidence_digest") == fingerprint
        and review.get("finality_confirmed") is True and review.get("costs_complete_confirmed") is True)
    review_status = "verified" if current else "awaiting_review"
    if not current:
        cursor = db[COLLECTION].find({"owner_ref": owner_ref,
            "binding_ref": binding_ref, "order_ref": order_ref, "expires_at": {"$gt": when}},
            {"_id": 1}).hint(review_index).max_time_ms(1000).limit(1)
        try:
            previous = await cursor.to_list(length=1)
        finally:
            await cursor.close()
        review_status = "invalidated" if previous else "incomplete_evidence" if reasons else "awaiting_review"
    record = None
    if current:
        record = build_outcome_record(secret=secret, owner=owner, opportunity_id=binding_ref,
            strategy=strategy, match_verified=True, settlement={
                "state": state, "order_id": oid, "state_verified": True,
                "net_revenue_sar": components["net_revenue_sar"] if state == "paid_retained" else None,
                "revenue_verified": state == "paid_retained",
                "actual_contribution_sar": candidate, "actual_costs_verified": True,
                "add_on_verified": None, "concession_applied_verified": None})
    return {"status": "available", "review_status": review_status,
        "can_certify": candidate is not None and not current, "payment_observation": payment,
        "financial_state": state if current else "pending", "retained_sale_verified": current and state == "paid_retained",
        "realized_contribution_sar": candidate if current else None, "candidate_contribution_sar": candidate,
        "evidence_digest": fingerprint, "components": components, "reasons": sorted(set(reasons)),
        "reviewed_at": str(review.get("reviewed_at")) if current else None,
        "basis": "posted_native_evidence_and_actual_direct_costs",
        "scope": "order_contribution_before_advertising_and_shared_operating_expenses",
        "outcome_record": record, "_review": {"id": review_id, "owner_ref": owner_ref,
            "order_ref": order_ref, "expires_at": expiry, "when": when}}


async def read_financial_outcome(db, **scope):
    try:
        result = await asyncio.wait_for(_read(db, **scope), READ_TIMEOUT_SECONDS)
        result.pop("_review", None)
        return result
    except EvidenceUnavailable as exc:
        return _unavailable(str(exc))
    except Exception:
        return _unavailable("financial_evidence_temporarily_unavailable")


async def certify_financial_outcome(db, *, actor_id, evidence_digest, finality_confirmed,
                                   costs_complete_confirmed, authorize, **scope):
    """Rebuild exactly the shown evidence before an immutable analytics review."""
    if (type(actor_id) is not str or not 1 <= len(actor_id) <= 200
            or type(evidence_digest) is not str or not TOKEN.fullmatch(evidence_digest)
            or finality_confirmed is not True or costs_complete_confirmed is not True
            or await authorize() is not True):
        raise EvidenceUnavailable("outcome_review_not_authorized")
    result = await asyncio.wait_for(_read(db, **scope), READ_TIMEOUT_SECONDS)
    if result["evidence_digest"] != evidence_digest:
        raise EvidenceUnavailable("outcome_evidence_changed_review_again")
    if result["reasons"] or result["candidate_contribution_sar"] is None:
        raise EvidenceUnavailable("outcome_evidence_incomplete")
    if await authorize() is not True:
        raise EvidenceUnavailable("outcome_review_not_authorized")
    info = result.pop("_review")
    record = {"_id": info["id"], "schema": SCHEMA, "owner_ref": info["owner_ref"],
        "order_ref": info["order_ref"], "binding_ref": scope["binding_ref"],
        "evidence_digest": evidence_digest, "actor_ref": _ref(scope["secret"], scope["owner"], "financial_actor", actor_id),
        "reviewed_at": info["when"], "expires_at": info["expires_at"],
        "finality_confirmed": True, "costs_complete_confirmed": True,
        "components": result["components"], "contribution_sar": result["candidate_contribution_sar"],
        "snapshot_only": True, "financial_write": False}
    from pymongo.errors import DuplicateKeyError
    try:
        await asyncio.wait_for(db[COLLECTION].insert_one(record), 2)
    except DuplicateKeyError:
        pass  # Immutable same-evidence review: retries never overwrite its actor.
    # A late refund, source change or reversal cannot be returned as reviewed.
    return await read_financial_outcome(db, **scope)
