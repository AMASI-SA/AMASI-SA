"""Owner-approved, idempotent handoff → quote → native-order attribution.

No order creation, checkout generation, payment mutation or fuzzy customer join
is reachable from this module. Every link is an immutable explicit selection.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from .manual_handoff_contract import (HandoffDenied, HEX, INTENT, digest, parse_handoff,
                                      quote_cart, handoff_cart_matches, native_order_matches,
                                      approved_cart_snapshot, private_cart_commitment)
from .manual_confirmation import MANUAL_CHANNEL, MANUAL_INBOX, _proof_key, manual_context_matches
from .quote_cipher import decrypt_order_payload
from .service import _utc, intent_storage_id, order_digest

HANDOFFS = "wa_acknowledged_sales_handoffs_v2"
SELECTIONS = "wa_manual_handoff_selections_v2"
LINKS = "wa_manual_handoff_order_links_v2"
INDEXES = {
    HANDOFFS: [("wa_handoff_ref_v2", [("owner_id", 1), ("handoff_ref", 1)], {"unique": True})],
    SELECTIONS: [("wa_handoff_selection_ref_v2", [("owner_id", 1), ("handoff_ref", 1)], {"unique": True})],
    LINKS: [("wa_handoff_link_ref_v2", [("owner_id", 1), ("handoff_ref", 1)], {"unique": True}),
            ("wa_handoff_link_intent_v2", [("owner_id", 1), ("intent_id", 1)], {"unique": True})],
}
for _collection, _specs in INDEXES.items():
    _specs.append((_collection + "_ttl", [("expires_at", 1)], {"expireAfterSeconds": 0}))


def storage_id(owner, purpose, value):
    return digest(["amasi_sales_handoff_v2", owner, purpose, str(value)])


def moment(now=None):
    value = now or datetime.now(timezone.utc)
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise HandoffDenied()
    return value.astimezone(timezone.utc)


def validate_ref(value):
    if type(value) is not str or HEX.fullmatch(value) is None:
        raise HandoffDenied("invalid_sales_handoff_reference", 400)
    return value


def validate_intent(value):
    if type(value) is not str or INTENT.fullmatch(value) is None:
        raise HandoffDenied("invalid_sales_handoff_intent", 400)
    return value


async def install_indexes(db):
    """Opt-in bootstrap/migration only; never called from a request handler."""
    for name, specs in INDEXES.items():
        for index_name, keys, options in specs:
            await db[name].create_index(keys, name=index_name, **options)
    await require_indexes(db)


async def require_indexes(db):
    for name, specs in INDEXES.items():
        actual = await db[name].index_information()
        for index_name, keys, options in specs:
            found = actual.get(index_name, {})
            if (found.get("key") != keys or any(found.get(k) != v for k, v in options.items())
                    or found.get("sparse") or "partialFilterExpression" in found):
                raise HandoffDenied("sales_handoff_indexes_unavailable", 503)


async def _authorized(authorize):
    if not callable(authorize) or await asyncio.wait_for(authorize(), timeout=2) is not True:
        raise HandoffDenied("sales_handoff_owner_required", 403)


async def record_handoff(db, *, owner, body, now=None):
    current = moment(now)
    payload = parse_handoff(body, now=int(current.timestamp()))
    await require_indexes(db)
    ref = payload["handoff_ref"]
    document = {"_id": storage_id(owner, "handoff", ref), "owner_id": owner, "handoff_ref": ref,
                "body_digest": digest(payload), "payload": payload, "recorded_at": current,
                "expires_at": datetime.fromtimestamp(payload["retention_until"], timezone.utc)}
    try:
        await db[HANDOFFS].insert_one(document)
        status = "accepted"
    except Exception:
        previous = await db[HANDOFFS].find_one({"_id": document["_id"], "owner_id": owner})
        if previous is None:
            raise HandoffDenied("sales_handoff_storage_unavailable", 503) from None
        if previous.get("body_digest") != document["body_digest"]:
            raise HandoffDenied("sales_handoff_reference_conflict") from None
        status = "already_recorded"
    return {"ok": True, "status": status, "handoff_ref": ref}


async def _handoff(db, owner, ref, now):
    validate_ref(ref)
    row = await db[HANDOFFS].find_one({"_id": storage_id(owner, "handoff", ref), "owner_id": owner})
    expiry = _utc((row or {}).get("expires_at"))
    if not row or expiry is None or expiry <= now:
        raise HandoffDenied("sales_handoff_not_available", 404)
    return row


async def list_handoffs(db, *, owner, authorize, prefix="", now=None):
    current = moment(now)
    await _authorized(authorize)
    query = {"owner_id": owner, "expires_at": {"$gt": current}}
    if prefix:
        import re
        if type(prefix) is not str or re.fullmatch(r"[a-f0-9]{12,64}", prefix) is None:
            raise HandoffDenied("invalid_sales_handoff_reference", 400)
        query["handoff_ref"] = {"$regex": "^" + prefix}
    records = await db[HANDOFFS].find(query).sort("recorded_at", -1).limit(50).to_list(length=50)
    refs = [r["handoff_ref"] for r in records]
    links = await db[LINKS].find({"owner_id": owner, "handoff_ref": {"$in": refs}}).limit(50).to_list(length=50)
    selections = await db[SELECTIONS].find({"owner_id": owner, "handoff_ref": {"$in": refs}}).limit(50).to_list(length=50)
    linked, selected = {r["handoff_ref"]: r for r in links}, {r["handoff_ref"]: r for r in selections}
    result = []
    for row in records:
        ref, payload = row["handoff_ref"], row["payload"]
        state = "linked" if ref in linked else "selected" if ref in selected else "pending"
        result.append({"handoff_ref": ref, "display_ref": ref[:12], "status": state,
                       "observed_at": payload["observed_at"], "strategy": payload["strategy"],
                       "lines": payload["lines"], "private_options_required": any(x["private_option_ids"] for x in payload["lines"]),
                       **({"intent_id": selected[ref]["intent_id"]} if ref in selected else {}),
                       **({"order_number": linked[ref]["order_number"]} if ref in linked else {})})
    await _authorized(authorize)
    return {"enabled": True, "handoffs": result, "limit": 50}


async def _approved_quote(db, *, owner, intent_id, quote_ref, quote_digest, quote_version):
    validate_intent(intent_id)
    quote = await db.salla_ai_order_quotes.find_one({"user_id": owner, "intent_id": intent_id,
        "inbox_id": MANUAL_INBOX, "conversation_id": intent_id, "quote_ref": quote_ref})
    if (not manual_context_matches(quote, owner_id=owner, intent_id=intent_id)
            or quote.get("payload_digest") != quote_digest or quote.get("version") != quote_version
            or quote.get("products_verified") is not True):
        raise HandoffDenied("sales_handoff_quote_unverified")
    order = decrypt_order_payload(quote.get("encrypted_order_payload"), owner_id=owner, intent_id=intent_id)
    if order_digest(order) != quote_digest:
        raise HandoffDenied("sales_handoff_quote_unverified")
    return quote, order


async def select_handoff(db, *, owner, handoff_ref, intent_id, quote_ref, quote_digest, quote_version,
                         source_summary_reviewed, private_options_reviewed, authorize, product_reader=None, now=None):
    current = moment(now)
    await _authorized(authorize)
    if (source_summary_reviewed is not True or type(private_options_reviewed) is not bool
            or type(quote_version) is not int or quote_version < 1):
        raise HandoffDenied("sales_handoff_review_required", 400)
    source = await _handoff(db, owner, handoff_ref, current)
    # The native private note displays twelve characters. A prefix collision
    # cannot be disambiguated by guessing which customer's identical cart fits.
    if await db[HANDOFFS].count_documents({"owner_id": owner, "expires_at": {"$gt": current},
                                         "handoff_ref": {"$regex": "^" + handoff_ref[:12]}}, limit=2) != 1:
        raise HandoffDenied("sales_handoff_display_reference_ambiguous")
    quote, order = await _approved_quote(db, owner=owner, intent_id=intent_id, quote_ref=quote_ref,
                                       quote_digest=quote_digest, quote_version=quote_version)
    prior = await db[SELECTIONS].find_one({"_id": storage_id(owner, "selection", intent_id), "owner_id": owner})
    identity = {"owner_id": owner, "handoff_ref": handoff_ref, "intent_id": intent_id,
                "quote_ref": quote_ref, "quote_digest": quote_digest, "quote_version": quote_version,
                "source_summary_reviewed": True, "private_options_reviewed": private_options_reviewed}
    if prior is not None:
        if any(prior.get(k) != v for k, v in identity.items()):
            raise HandoffDenied("sales_handoff_selection_conflict")
        await _authorized(authorize)
        return selection_public(prior)
    if (_utc(quote.get("expires_at")) is None or _utc(quote["expires_at"]) <= current
            or _utc(quote.get("verified_at")) is None
            or not source["payload"]["observed_at"] <= _utc(quote["verified_at"]).timestamp() <= current.timestamp()):
        raise HandoffDenied("sales_handoff_quote_expired_or_preexisting")
    if await db.salla_ai_order_intents.find_one({"_id": intent_storage_id(owner, intent_id)}) is not None:
        raise HandoffDenied("sales_handoff_select_before_dispatch")
    from .readers import read_exact_product
    from .catalog_validation import CartUnverified, validate_selected_cart
    reader = product_reader or read_exact_product
    products = {}
    checked = moment(now)
    for product_id in dict.fromkeys(p.identifier for p in order.products):
        products[product_id] = await asyncio.wait_for(reader(db, owner, product_id), timeout=5)
    try:
        evidence = validate_selected_cart(order, catalog_by_product_id=products, checked_at=checked, now=moment(now))
    except CartUnverified:
        raise HandoffDenied("sales_handoff_cart_unverified") from None
    lines = quote_cart(order, evidence)
    if not handoff_cart_matches(source["payload"]["lines"], lines):
        raise HandoffDenied("sales_handoff_cart_mismatch")
    # Both sides classify the full private option graph from their trusted
    # catalog source. Hidden/optional private values may be omitted only after
    # owner review; undeclared or retyped private IDs are not silently accepted.
    for line in source["payload"]["lines"]:
        provider = products.get(int(line["product_id"]), {})
        declared = sorted(str(option["option_id"]) for option in provider.get("options", [])
                          if option.get("type") in ("text", "textarea"))
        if declared != line["private_option_ids"]:
            raise HandoffDenied("sales_handoff_cart_mismatch")
    private = any(line["private_option_ids"] for line in source["payload"]["lines"])
    if private and private_options_reviewed is not True:
        raise HandoffDenied("sales_handoff_private_review_required", 400)
    current = moment(now)
    if _utc(quote["expires_at"]) <= current:
        raise HandoffDenied("sales_handoff_quote_expired_or_preexisting")
    record = {"_id": storage_id(owner, "selection", intent_id), **identity, "selected_at": current,
              "source_cart_digest": digest(source["payload"]["lines"]), "selected_cart_digest": digest(lines), "lines": lines,
              "basis": "owner_attested_private_options" if private else "exact_catalog_choices",
              "catalog_choices_verified": True, "handoff_private_text_machine_verified": False,
              "expires_at": source["expires_at"]}
    await require_indexes(db)
    await _authorized(authorize)
    try:
        await db[SELECTIONS].insert_one(record)
    except Exception:
        prior = await db[SELECTIONS].find_one({"_id": record["_id"], "owner_id": owner})
        if prior is None or any(prior.get(k) != v for k, v in identity.items()):
            raise HandoffDenied("sales_handoff_already_selected") from None
        record = prior
    return selection_public(record)


def selection_public(row):
    return {"status": "selected", "handoff_ref": row["handoff_ref"], "display_ref": row["handoff_ref"][:12],
            "intent_id": row["intent_id"], "basis": row["basis"], "catalog_choices_verified": True,
            "private_options_reviewed": row["private_options_reviewed"],
            "handoff_private_text_machine_verified": False}


def link_public(row):
    return {"status": "linked", "handoff_ref": row["handoff_ref"], "display_ref": row["handoff_ref"][:12],
            "intent_id": row["intent_id"], "order_id": row["order_id"], "order_number": row["order_number"],
            "basis": row["basis"], "catalog_choices_verified": True, "approved_private_text_order_verified": True,
            "handoff_private_text_machine_verified": False, "retained_outcome_verified": False}


async def selection_status(db, *, owner, intent_id, authorize, now=None):
    current = moment(now)
    validate_intent(intent_id)
    await _authorized(authorize)
    linked = await db[LINKS].find_one({"owner_id": owner, "intent_id": intent_id, "expires_at": {"$gt": current}})
    selected = await db[SELECTIONS].find_one({"_id": storage_id(owner, "selection", intent_id), "owner_id": owner,
                                            "expires_at": {"$gt": current}})
    aborted = await db.salla_ai_order_intents.find_one({"_id": intent_storage_id(owner, intent_id),
        "user_id": owner, "actor_id": owner, "intent_id": intent_id, "confirmation_channel": MANUAL_CHANNEL,
        "inbox_id": MANUAL_INBOX, "conversation_id": intent_id, "state": "aborted_before_dispatch"})
    await _authorized(authorize)
    if aborted is not None and linked is None:
        return _aborted_public(aborted, released=selected is None)
    return link_public(linked) if linked else selection_public(selected) if selected else {"status": "not_selected"}


def _aborted_public(row, *, released):
    return {"status": "aborted_before_dispatch", "intent_id": row["intent_id"],
            "handoff_ref": row["sales_handoff_ref"], "display_ref": row["sales_handoff_ref"][:12],
            "selection_released": released, "order_created": False}


async def release_unsubmitted_selection(db, *, owner, intent_id, authorize, now=None):
    """Fence a never-dispatched attempt before releasing its handoff selection.

The existing dispatch writer reserves the same Mongo unique _id before POST.
Exactly one of abort/dispatch can win. We never delete an intent, provider
order, confirmation or accounting record. A durable abort also blocks a delayed
confirm request after the quote and handoff retention windows have elapsed.
"""
    current = moment(now)
    validate_intent(intent_id)
    await _authorized(authorize)
    await require_indexes(db)
    identity = {"_id": intent_storage_id(owner, intent_id), "user_id": owner, "actor_id": owner,
                "intent_id": intent_id, "confirmation_channel": MANUAL_CHANNEL,
                "inbox_id": MANUAL_INBOX, "conversation_id": intent_id}
    selected = await db[SELECTIONS].find_one({"_id": storage_id(owner, "selection", intent_id), "owner_id": owner})
    if selected is None:
        prior = await db.salla_ai_order_intents.find_one({**identity, "state": "aborted_before_dispatch"})
        if prior is None:
            raise HandoffDenied("sales_handoff_selection_required")
        await _authorized(authorize)
        return _aborted_public(prior, released=True)
    record = {**identity, "state": "aborted_before_dispatch", "payload_digest": selected["quote_digest"],
              "quote_version": selected["quote_version"], "sales_handoff_ref": selected["handoff_ref"],
              "source_selection_ref": selected["_id"], "salla_order_id": None, "reference_id": None,
              "created_at": current, "updated_at": current, "expires_at": selected["expires_at"],
              "dispatch_prohibited": True, "source": "owner_aborted_unsubmitted_handoff_v2"}
    await _authorized(authorize)
    try:
        await db.salla_ai_order_intents.insert_one(record)
    except Exception:
        prior = await db.salla_ai_order_intents.find_one(identity)
        if (prior is None or prior.get("state") != "aborted_before_dispatch"
                or any(prior.get(key) != record[key] for key in
                       ("sales_handoff_ref", "source_selection_ref", "payload_digest", "quote_version", "dispatch_prohibited"))
                or prior.get("salla_order_id") is not None or prior.get("reference_id") is not None):
            raise HandoffDenied("sales_handoff_dispatch_already_reserved") from None
        record = prior
    await _authorized(authorize)
    await db[SELECTIONS].delete_one({"_id": selected["_id"], "owner_id": owner,
                                   "handoff_ref": selected["handoff_ref"], "quote_digest": selected["quote_digest"]})
    return _aborted_public(record, released=True)


async def load_canonical_order(db, owner, number):
    from order_engine.repository import MongoOrderRepository
    from order_engine.service import get_order
    return await get_order(MongoOrderRepository(db), user_id=owner, order_number=str(number))


async def link_selected_order(db, *, owner, intent_id, secret, authorize, load_order=None, now=None):
    current = moment(now)
    validate_intent(intent_id)
    await _authorized(authorize)
    await require_indexes(db)
    selected = await db[SELECTIONS].find_one({"_id": storage_id(owner, "selection", intent_id), "owner_id": owner,
                                            "expires_at": {"$gt": current}})
    if selected is None:
        raise HandoffDenied("sales_handoff_selection_required")
    prior = await db[LINKS].find_one({"owner_id": owner, "intent_id": intent_id})
    if prior is not None:
        if (prior.get("handoff_ref") != selected["handoff_ref"] or _utc(prior.get("expires_at")) is None
                or _utc(prior["expires_at"]) <= current):
            raise HandoffDenied("sales_handoff_link_conflict")
        await _authorized(authorize)
        return {**link_public(prior), "replayed": True}
    source = await _handoff(db, owner, selected["handoff_ref"], current)
    quote, approved = await _approved_quote(db, owner=owner, intent_id=intent_id, quote_ref=selected["quote_ref"],
                                           quote_digest=selected["quote_digest"], quote_version=selected["quote_version"])
    if (digest(source["payload"]["lines"]) != selected["source_cart_digest"]
            or digest(selected["lines"]) != selected["selected_cart_digest"]):
        raise HandoffDenied("sales_handoff_cart_unverified")
    scope = {"_id": intent_storage_id(owner, intent_id), "user_id": owner, "actor_id": owner,
             "intent_id": intent_id, "inbox_id": MANUAL_INBOX, "conversation_id": intent_id,
             "confirmation_channel": MANUAL_CHANNEL}
    dispatch = await db.salla_ai_order_intents.find_one(scope)
    if not dispatch or dispatch.get("state") not in {"created", "created_amount_unverified", "created_bank_review_pending",
                                                    "created_bank_review_unqueued", "created_bank_review_status_unverified"}:
        return {**selection_public(selected), "status": "waiting_for_created_order"}
    if (dispatch.get("payload_digest") != selected["quote_digest"] or dispatch.get("quote_version") != selected["quote_version"]
            or dispatch.get("manual_approval_ref") != "manual." + _proof_key(owner, intent_id)):
        raise HandoffDenied("sales_handoff_dispatch_unverified")
    created = _utc(dispatch.get("created_at"))
    if created is None or _utc(selected.get("selected_at")) is None or not _utc(selected["selected_at"]) <= created <= current:
        raise HandoffDenied("sales_handoff_dispatch_unverified")
    oid, number = dispatch.get("salla_order_id"), dispatch.get("reference_id")
    if type(oid) is not int or oid <= 0 or type(number) is not int or number <= 0:
        return {**selection_public(selected), "status": "waiting_for_order_sync"}
    reader = load_order or (lambda merchant, ref: load_canonical_order(db, merchant, ref))
    try:
        native = await asyncio.wait_for(reader(owner, str(number)), timeout=5)
    except Exception:
        return {**selection_public(selected), "status": "waiting_for_order_sync"}
    fetched = _utc(getattr(getattr(native, "source", None), "fetched_at", None))
    native_created = _utc(getattr(native, "created_at", None))
    if (str(getattr(native, "order_id", "")) != str(oid) or str(getattr(native, "order_number", "")) != str(number)
            or fetched is None or not created <= fetched <= current
            or (current - fetched).total_seconds() > 86400 or native_created is None
            or not source["payload"]["observed_at"] <= native_created.timestamp() <= current.timestamp()
            or not native_order_matches(native, approved, selected["lines"])):
        raise HandoffDenied("sales_handoff_native_order_mismatch")
    await _authorized(authorize)
    record = {"_id": storage_id(owner, "order", oid), "schema": "wa_manual_handoff_order_link_v2",
              "owner_id": owner, "handoff_ref": selected["handoff_ref"], "intent_id": intent_id,
              "order_id": oid, "order_number": str(number), "quote_digest": selected["quote_digest"],
              "source_cart_digest": selected["source_cart_digest"], "selected_cart_digest": selected["selected_cart_digest"],
              "basis": selected["basis"],
              "lines": selected["lines"], "strategy": source["payload"]["strategy"],
              "native_cart_commitment": private_cart_commitment(secret, owner, approved_cart_snapshot(approved, selected["lines"])),
              "catalog_choices_verified": True, "private_options_reviewed": selected["private_options_reviewed"],
              "approved_private_text_order_verified": True, "handoff_private_text_machine_verified": False,
              "linked_at": current, "expires_at": source["expires_at"]}
    try:
        await db[LINKS].insert_one(record)
    except Exception:
        prior = await db[LINKS].find_one({"_id": record["_id"], "owner_id": owner})
        if (prior is None or any(prior.get(k) != record[k] for k in ("handoff_ref", "intent_id", "quote_digest", "source_cart_digest", "selected_cart_digest"))):
            raise HandoffDenied("sales_handoff_link_conflict") from None
        record = prior
    return link_public(record)


async def verified_link(db, *, owner, handoff_ref, authorize, now=None):
    await _authorized(authorize)
    validate_ref(handoff_ref)
    row = await db[LINKS].find_one({"owner_id": owner, "handoff_ref": handoff_ref,
                                  "schema": "wa_manual_handoff_order_link_v2", "expires_at": {"$gt": moment(now)}})
    if not row or row.get("catalog_choices_verified") is not True or row.get("approved_private_text_order_verified") is not True:
        raise HandoffDenied("sales_handoff_verified_link_required", 404)
    await _authorized(authorize)
    return row
