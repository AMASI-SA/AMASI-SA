"""Private pointers into native provider inputs, scoped to a sealed evidence generation.

An order's obligations, payment facts and fee observations may be on different
pages. Store only owner-scoped aliases and the existing native page cursor.
Other provider inputs such as statement proofs, FX and coverage remain separate.
This index never publishes a balance, stores a provider record or changes a ledger.
"""
import re
import time

import pymongo

from . import finance_read as reads
from .finance_projection import alias
from operational_financial_activity_runtime import preparation_checkpoint

SECTIONS = frozenset({"obligations", "facts", "provider_fee_orders"})
PREFIXES = ("refund:", "capture:", "provider_order_balance:", "provider_split:")
INDEX = "finance_provider_order_page_v1"
SCHEMA = 1
REF = re.compile(r"ref_[a-f0-9]{64}")


def order_refs(owner, section, pairs):
    """Follow the native provider _records order identities in native row order."""
    out = []
    for key, row in pairs:
        preparation_checkpoint()
        oid = None
        if section == "provider_fee_orders":
            oid = key
        elif section == "facts" and isinstance(row, dict) and key.startswith(PREFIXES):
            evidence = row.get("evidence")
            oid = row.get("order_id") or (evidence.get("order_id") if isinstance(evidence, dict) else None)
        elif section == "obligations" and isinstance(row, dict) and row.get("kind") == "provider" and not row.get("derived_credit"):
            claim, provider = row.get("id"), row.get("party_id")
            if isinstance(claim, str) and isinstance(provider, str):
                oid = claim.removeprefix("provider:").removesuffix(":" + provider)
        out.append(alias(owner, oid) if type(oid) in (str, int) and oid != "" else None)
    return out


def check_refs(refs, count):
    from .finance_archive_batches import PAGE_ROWS
    if (not isinstance(refs, list) or not 0 < len(refs) == count <= PAGE_ROWS
            or any(ref is not None and not (type(ref) is str and REF.fullmatch(ref)) for ref in refs)):
        reads.fail("report_order_page_invalid", 503)


async def ensure_index(collection):
    # Existing page cleanup removes these pointers atomically with their page.
    # No index keys for other sections, movement markers or old generations.
    with pymongo.timeout(5):
        await collection.create_index([("owner_id", 1), ("generation", 1), ("section", 1),
            ("report_order_refs", 1), ("offset", 1)], name=INDEX,
            partialFilterExpression={"report_order_refs": {"$exists": True}})


async def for_order(db, principal, revision, order_ref, section, *, after=-1, limit=4, generation=None):
    """Internal reader. Cursor is the last page offset, -1 starts the scan."""
    from . import finance_evidence_model as model
    if (section not in SECTIONS or type(order_ref) is not str or not REF.fullmatch(order_ref)
            or type(revision) is not int or revision < 0 or type(limit) is not int or not 1 <= limit <= 4
            or generation is not None and not (type(generation) is str and model.GEN.fullmatch(generation))
            or after != -1 and generation is None
            or type(after) is not int or (after != -1 and not (0 <= after < reads.MAX_ROWS and after % model.PAGE_SIZE == 0))):
        reads.fail("report_order_cursor_invalid", 422)
    deadline = time.monotonic() + reads.MAX_SECONDS
    owner = await reads.authorize(db, principal, deadline=deadline)
    release = reads.release_identity()
    await model.fence(db, principal, owner, revision, release, deadline)
    manifest_query = {"_id": owner, "owner_id": owner, "ready.revision": revision,
                      "ready.release_id": release["release_id"], "ready.order_page_schema": SCHEMA}
    if generation is not None:
        manifest_query["ready.generation"] = generation
    meta = await reads.bounded_read(db[model.COLLECTION], manifest_query, {"ready": 1}, deadline=deadline)
    if not meta or not model.valid_meta(meta.get("ready"), complete=True):
        reads.fail("evidence_snapshot_not_current")
    ready = meta["ready"]
    generation = ready["generation"]
    count = next(item["records"] for item in ready["sections"] if item["section"] == section)
    fields = {"offset": 1, "report_order_refs": 1, "report_order_cursor": 1, "report_order_digest": 1}
    query = {"owner_id": owner, "generation": generation, "section": section,
             "report_order_refs": order_ref, "offset": {"$gt": after}}
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        reads.fail("read_timeout", 503)
    with pymongo.timeout(remaining):
        cursor = db[model.PAGES].find(query, fields).hint(INDEX).sort("offset", 1).limit(limit+1)
        try:
            pages = await cursor.to_list(length=limit+1)
        finally:
            await cursor.close()
    result = []
    for page in pages[:limit]:
        start, refs = page.get("offset"), page.get("report_order_refs")
        pos = page.get("report_order_cursor")
        if (type(start) is not int or not after < start < count or start % model.PAGE_SIZE != 0
                or pos is not None and (type(pos) is not int or pos < 0)
                or page["_id"] != model.key(owner, generation, section, start // model.PAGE_SIZE)):
            reads.fail("report_order_page_invalid", 503)
        check_refs(refs, min(model.PAGE_SIZE, count-start))
        if model.digest([page["_id"], pos, refs]) != page.get("report_order_digest") or order_ref not in refs:
            reads.fail("report_order_page_invalid", 503)
        result.append({"offset": start, "cursor": pos,
                       "positions": [start+i for i, ref in enumerate(refs) if ref == order_ref]})
        after = start
    await model.fence(db, principal, owner, revision, release, deadline)
    if not await reads.bounded_read(db[model.COLLECTION], {**manifest_query, "ready.generation": generation},
                                    {"_id": 1}, deadline=deadline):
        reads.fail("evidence_snapshot_not_current")
    return {"generation": generation, "pages": result, "next_after": after if len(pages) > limit else None}


async def visit_order(db, principal, revision, order_ref, section, visit, *, after=-1,
                      generation=None):
    """Visit one verified native page of this order in a background report slice.

    The synchronous visitor runs under the worker's cooperative budget. Native
    records have no persistence or MCP return path here. A caller may checkpoint
    its numeric result only after this function completes both source fences.
    """
    from . import finance_evidence_model as model
    from operational_financial_activity_runtime import prepare_in_thread
    pointer = await for_order(db, principal, revision, order_ref, section, after=after, limit=1,
                              generation=generation)
    if not pointer["pages"]:
        return {"generation": pointer["generation"], "next_after": None, "visited": 0}
    where = pointer["pages"][0]
    deadline = time.monotonic()+reads.MAX_SECONDS
    owner = await reads.authorize(db, principal, deadline=deadline)
    release = reads.release_identity()
    ready_query = {"_id": owner, "owner_id": owner, "ready.revision": revision,
                   "ready.release_id": release["release_id"], "ready.generation": pointer["generation"]}
    staging = {"section_index": model.NAMES.index(section), "offset": where["offset"], "cursor": where["cursor"]}
    part, _ = await model.source_batch(db, owner, revision, staging, deadline, native_visit=True)
    native = part.get("_native_pairs")
    refs = part.get("report_order_refs")
    if (not isinstance(native, list) or len(native) > model.PAGE_SIZE
            or refs != order_refs(owner, section, native) or not isinstance(refs, list)
            or [where["offset"]+i for i, value in enumerate(refs) if value == order_ref] != where["positions"]):
        reads.fail("report_order_page_invalid", 503)
    await model.fence(db, principal, owner, revision, release, deadline)
    for ordinal in where["positions"]:
        key, value = native[ordinal-where["offset"]]
        await prepare_in_thread(visit, key, value)
    await model.fence(db, principal, owner, revision, release, deadline)
    if not await reads.bounded_read(db[model.COLLECTION], ready_query, {"_id":1}, deadline=deadline):
        reads.fail("evidence_snapshot_not_current")
    return {"generation": pointer["generation"], "next_after": pointer["next_after"],
            "visited": len(where["positions"])}
