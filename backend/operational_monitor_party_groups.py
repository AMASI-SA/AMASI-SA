"""Read grouped review notes from a complete, sealed saved generation only.

No financial/source collections, refresh, posting or repair calls. Counts are
distinct documents per party under the collector's existing verification.
Legacy/unattributed source cases are explicitly separate from those counts.
"""
from copy import deepcopy
from asyncio import to_thread
import re

from operational_monitor_party_identity import PARTY_KINDS, DOCUMENT_KINDS, text
from operational_monitor_projection_integrity import (
    FIELDS, MAX_SNAPSHOT_ROWS, SEGMENT_INTEGRITY_SCHEMA, fingerprint, row_digest,
)
from operational_monitor_read_model import (
    CATEGORIES, HEADERS, ITEMS, SCHEMA, MAX_OFFSET, public_header, public_item, unknown,
)

HEX = re.compile(r"[a-f0-9]{64}\Z")
MAX_PARTIES = 2000
PAGE_SIZE = 25
MAX_NOTES_PER_DOCUMENT = 20
HEADER_FIELDS = {key: 1 for key in (
    "category", "schema", "generation", "coverage", "count", "scanned_at", "message",
    "row_integrity_schema", "items_digest", "row_digests", "segment_size", "segment_digests",
)} | {"_id": 0}


def unavailable(category, reason):
    return {**unknown(category, reason), "parties": [], "documents": [], "selected_party": None,
            "document_count": None, "note_count": None, "unattributed_note_count": None,
            "next_offset": None, "source_reads_performed": False, "financial_posting_performed": False}


def attribution(row):
    kind, key = row.get("monitor_document_kind"), row.get("monitor_document_key")
    if kind is not None or key is not None:
        if kind not in DOCUMENT_KINDS or type(key) is not str or not HEX.fullmatch(key):
            raise ValueError("invalid saved document attribution")
    else:
        kind, key = "source_case", row["_id"]
    party_kind, party_key, name = (row.get(k) for k in (
        "monitor_party_kind", "monitor_party_key", "monitor_party_name"))
    if any(v is not None for v in (party_kind, party_key, name)):
        if (party_kind not in PARTY_KINDS or type(party_key) is not str or not HEX.fullmatch(party_key)
                or name is not None and not text(name)):
            raise ValueError("invalid saved party attribution")
    if name and kind != "source_case":
        return party_key, party_kind, name, kind, key
    return "unattributed", None, None, kind, key


def merge_rows(rows, owner, category, raw, offset, digests, grouped, documents, totals, selected):
    for index, row in enumerate(rows):
        position = raw["count"] - offset - index - 1
        if (row.get("owner_id") != owner or row.get("schema") != SCHEMA or row.get("category") != category
                or row.get("generation") != raw["generation"] or type(row.get("sort_key")) is not int
                or row["sort_key"] != position
                or row.get("_id") != fingerprint(["monitor-row", raw["generation"], position])
                or row_digest(owner, category, raw["generation"], position, row) != digests[position]):
            raise ValueError("saved party inventory seal invalid")
        item = public_item(row)
        if item is None:
            raise ValueError("saved party row invalid")
        party, party_kind, name, kind, key = attribution(row)
        document = (kind, key)
        if kind != "source_case":
            totals["documents"].add(document)
        if party == "unattributed":
            totals["unattributed"] += 1
        else:
            group = grouped.setdefault(party, {"key": party, "kind": party_kind, "name": name,
                                               "keys": set(), "note_count": 0})
            if group["kind"] != party_kind or group["name"] != name or len(grouped) > MAX_PARTIES:
                raise ValueError("saved party labels ambiguous or unbounded")
            group["keys"].add(document)
            group["note_count"] += 1
        if selected == party:
            entry = documents.setdefault(document, {"key": key, "kind": kind,
                "reference": item["reference"], "notes": [], "note_count": 0})
            entry["note_count"] += 1
            if len(entry["notes"]) < MAX_NOTES_PER_DOCUMENT:
                entry["notes"].append(item)


async def saved_party_groups(db, owner, category, *, party_key=None, offset=0, expected_generation=None):
    if category not in CATEGORIES or type(offset) is not int or not 0 <= offset <= MAX_OFFSET:
        raise ValueError("invalid grouped monitoring request")
    if party_key is not None and party_key != "unattributed" and (
            type(party_key) is not str or not HEX.fullmatch(party_key)):
        raise ValueError("invalid monitoring party")
    if expected_generation is not None and (
            type(expected_generation) is not str or not HEX.fullmatch(expected_generation)):
        raise ValueError("invalid monitoring generation")
    if offset and not expected_generation:
        return unavailable(category, "generation_required")
    query = {"owner_id": owner, "schema": SCHEMA, "category": category}
    raw = deepcopy(await db[HEADERS].find_one(query, HEADER_FIELDS))
    header = public_header(raw, category)
    if header["coverage"] not in {"complete", "partial"}:
        return unavailable(category, header["coverage"])
    if expected_generation and expected_generation != header["generation"]:
        return unavailable(category, "generation_changed")
    total = raw["count"]
    segmented = raw["row_integrity_schema"] == SEGMENT_INTEGRITY_SCHEMA
    digests = raw.get("row_digests")
    if not segmented and (type(digests) is not list or len(digests) != total
                         or any(type(d) is not str or not HEX.fullmatch(d) for d in digests)):
        return unavailable(category, "invalid_projection")
    grouped, documents, totals = {}, {}, {"documents": set(), "unattributed": 0}
    fields = {key: 1 for key in (*FIELDS, "_id", "owner_id", "schema", "category", "generation", "sort_key")}
    for start in range(0, max(1, total), MAX_SNAPSHOT_ROWS):
        expected = min(MAX_SNAPSHOT_ROWS, total - start)
        last = start + expected == total
        rows = await db[ITEMS].find({**query, "generation": raw["generation"]}, fields
            ).sort([("sort_key", -1), ("source_id", 1)]).skip(start).limit(expected + int(last)).to_list(expected + int(last))
        if len(rows) != expected:
            return unavailable(category, "invalid_projection")
        if segmented:
            from operational_monitor_segmented_projection import read_segment_digests
            digests = await read_segment_digests(db, owner, category, raw, range(total - start - expected, total - start))
            if digests is None:
                return unavailable(category, "invalid_projection")
        try:
            await to_thread(merge_rows, rows, owner, category, raw, start, digests,
                            grouped, documents, totals, party_key)
        except (ValueError, TypeError, KeyError, IndexError):
            return unavailable(category, "invalid_projection")
    current = await db[HEADERS].find_one(query, HEADER_FIELDS)
    if current != raw:
        return unavailable(category, "generation_changed")
    parties = [{**{k: group[k] for k in ("key", "kind", "name", "note_count")},
                "document_count": len(group["keys"])} for group in grouped.values()]
    parties.sort(key=lambda p: (-p["document_count"], p["name"], p["key"]))
    selection = next((p for p in parties if p["key"] == party_key), None)
    if party_key == "unattributed":
        selection = {"key": "unattributed", "name": "ملاحظات لم تُربط بجهة", "kind": None,
                     "document_count": None, "note_count": totals["unattributed"]}
    ordered = sorted(documents.values(), key=lambda d: (d["reference"], d["kind"], d["key"]), reverse=True)
    visible = [{**d, "more_notes": d["note_count"] > len(d["notes"])} for d in ordered[offset:offset + PAGE_SIZE]]
    return {**header, "parties": parties, "documents": visible, "selected_party": selection,
            "document_count": len(totals["documents"]), "note_count": total,
            "unattributed_note_count": totals["unattributed"],
            "next_offset": offset + PAGE_SIZE if offset + PAGE_SIZE < len(ordered) else None,
            "source_reads_performed": False, "financial_posting_performed": False}
