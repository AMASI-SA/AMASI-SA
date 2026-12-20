"""Immutable report pages referenced by the canonical owner's CAS aggregate.

Unreferenced staged pages are never visible as closed months. Closing only adds
report references and audit metadata; it never creates a money movement.
"""
from copy import deepcopy
from pymongo.errors import DuplicateKeyError

from operational_balance_store import digest, fail

ARCHIVES = "operational_driver_monthly_archives_v1"
PAGES = "operational_driver_monthly_archive_pages_v1"
ROOT = "driver_monthly_archives"
SCHEMA = "operational_driver_monthly_archive_v1"
PAGE_SIZE = 100
MAX_ROWS = 100000


def references(state, driver):
    root = state.get(ROOT, {})
    if not isinstance(root, dict) or not isinstance(root.get(driver, {}), dict):
        fail("operational_driver_month_archive_invalid", "فهرس الأشهر المقفلة غير مطابق", 503)
    return deepcopy(root.get(driver, {}))


async def _immutable_insert(collection, document):
    try:
        await collection.insert_one(deepcopy(document))
    except DuplicateKeyError:
        if await collection.find_one({"_id": document["_id"]}) != document:
            fail("operational_driver_month_archive_invalid", "تعارض في نسخة الشهر المقفل", 503)


async def stage_archive(db, owner, driver, model, actor, closed_at):
    frozen = deepcopy(model)
    frozen.update(status="closed", can_close=False, closed_at=closed_at,
                  closed_by={"id": actor["id"], "name": actor.get("name") or ""})
    frozen.pop("archive", None)
    frozen.pop("session_scope", None)
    root = {"schema": SCHEMA, "owner_id": owner, "driver_id": driver,
            "month": model["month"], "snapshot_id": model["snapshot_id"]}
    page_refs = {}
    for key in ("items", "source_rows"):
        rows = frozen.pop(key)
        if not isinstance(rows, list) or len(rows) > MAX_ROWS:
            fail("operational_driver_month_archive_capacity", "حجم الشهر يتطلب أرشفة موسّعة دون حذف الحركات", 409)
        refs = []
        for index in range(0, len(rows), PAGE_SIZE):
            body = {**root, "field": key, "index": index // PAGE_SIZE, "rows": rows[index:index + PAGE_SIZE]}
            page_id = digest(body)
            await _immutable_insert(db[PAGES], {"_id": page_id, **body})
            refs.append({"id": page_id, "count": len(body["rows"])})
        page_refs[key] = refs
    document = {**root, "model": frozen, "pages": page_refs}
    content_hash = digest(document)
    document["_id"] = content_hash
    await _immutable_insert(db[ARCHIVES], document)
    return {"id": content_hash, "snapshot_id": model["snapshot_id"], "schema": SCHEMA,
            "revision": model["revision"], "as_of": model["as_of"], "closed_at": closed_at}


async def load_archive(db, owner, driver, month, reference, *, include_rows=True):
    if not isinstance(reference, dict) or reference.get("schema") != SCHEMA:
        fail("operational_driver_month_archive_invalid", "ربط الشهر المقفل غير مطابق", 503)
    document = await db[ARCHIVES].find_one({"_id": reference.get("id"), "owner_id": owner,
        "driver_id": driver, "month": month})
    if (not document or document.get("schema") != SCHEMA
            or document.get("snapshot_id") != reference.get("snapshot_id")
            or document.get("_id") != digest({k: v for k, v in document.items() if k != "_id"})):
        fail("operational_driver_month_archive_invalid", "تعذر التحقق من نسخة الشهر المقفل", 503)
    model = deepcopy(document.get("model"))
    if not isinstance(model, dict) or model.get("status") != "closed" or model.get("month") != month:
        fail("operational_driver_month_archive_invalid", "محتوى الشهر المقفل غير مطابق", 503)
    if not include_rows:
        return model
    for key in ("items", "source_rows"):
        refs = document.get("pages", {}).get(key)
        if (not isinstance(refs, list) or len(refs) > MAX_ROWS // PAGE_SIZE
                or any(not isinstance(r, dict) or set(r) != {"id", "count"} or type(r["count"]) is not int
                       or not 0 < r["count"] <= PAGE_SIZE for r in refs)):
            fail("operational_driver_month_archive_invalid", "صفحات الشهر المقفل غير مكتملة", 503)
        result, seen = [], set()
        for index, ref in enumerate(refs):
            page = await db[PAGES].find_one({"_id": ref["id"], "owner_id": owner, "driver_id": driver,
                "month": month, "field": key, "index": index})
            if (ref["id"] in seen or not page or page.get("_id") != digest({k: v for k, v in page.items() if k != "_id"})
                    or page.get("snapshot_id") != reference["snapshot_id"] or not isinstance(page.get("rows"), list)
                    or len(page["rows"]) != ref["count"]):
                fail("operational_driver_month_archive_invalid", "تعذر التحقق من صفحات الشهر المقفل", 503)
            seen.add(ref["id"])
            result.extend(page["rows"])
        model[key] = result
    if model.get("snapshot_id") != reference["snapshot_id"]:
        fail("operational_driver_month_archive_invalid", "هوية الشهر المقفل غير مطابقة", 503)
    return model


def month_sequence(start_month, end_month):
    year, month = (int(value) for value in start_month.split("-"))
    end_year, end = (int(value) for value in end_month.split("-"))
    if end_year * 12 + end - year * 12 - month > 1200:
        fail("operational_driver_month_archive_capacity", "الفترة تتجاوز سعة الأرشفة الشهرية", 409)
    while (year, month) <= (end_year, end):
        yield f"{year:04d}-{month:02d}"
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
