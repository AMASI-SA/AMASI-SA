#!/usr/bin/env python3
"""Validate PRIVATE UI page evidence and create a strict replay bundle.

No Mongo connection, candidate imports, or inferred snapshot. Raw clipboard
strings are parsed directly in Python. Type notes are explicit, reviewed input
attestations; missing notes never mean that BSON types have been proved.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from copy import deepcopy
from datetime import date, datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import stat

from bson import ObjectId, json_util
from bson.json_util import CANONICAL_JSON_OPTIONS


class CaptureGap(ValueError):
    pass


def reject(code):
    raise CaptureGap(code)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def aware(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError()
        return parsed
    except (AttributeError, TypeError, ValueError):
        reject("capture_timestamp_unproved")


def business_day(value):
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError()
        return parsed
    except (TypeError, ValueError):
        reject("capture_business_day_unproved")


def raw_document(text):
    if not isinstance(text, str):
        reject("clipboard_text_missing")
    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                reject("clipboard_duplicate_json_key")
            value[key] = item
        return value
    try:
        value = json.loads(text, object_pairs_hook=pairs,
                           parse_constant=lambda _: reject("clipboard_nonfinite_number"))
    except CaptureGap:
        raise
    except (TypeError, ValueError):
        reject("clipboard_json_invalid")
    if not isinstance(value, dict):
        reject("clipboard_document_invalid")
    def finite(item):
        if isinstance(item, float) and not math.isfinite(item):
            reject("clipboard_nonfinite_number")
        if isinstance(item, dict):
            for child in item.values():
                finite(child)
        elif isinstance(item, list):
            for child in item:
                finite(child)
    finite(value)
    return value


def footer_counts(text):
    if not isinstance(text, str):
        reject("pagination_footer_missing")
    ranges = re.findall(r"(?<!\d)(\d+)\s*[-–]\s*(\d+)\s+of\s+(\d+)(?!\d)", text, re.I)
    pages = re.findall(r"\bPage\s*(\d+)\s*of\s*(\d+)\b", text, re.I)
    if len(ranges) != 1 or len(pages) != 1:
        reject("pagination_footer_unrecognized")
    first, last, total = map(int, ranges[0])
    page, page_count = map(int, pages[0])
    if page < 1 or page_count < page or total < 0:
        reject("pagination_footer_invalid")
    if total == 0:
        if (first, last, page, page_count) != (0, 0, 1, 1):
            reject("pagination_footer_invalid")
    elif not 1 <= first <= last <= total:
        reject("pagination_footer_invalid")
    return first, last, total, page, page_count


def owner_fields(collection):
    if collection == "operational_balance_states_v1":
        return ("_id", "owner_id")
    if collection == "operational_provider_statements_v1":
        return ("owner_id",)
    return ("user_id",)


def policy_identity(owner, value, header):
    if value.get("user_id") != owner:
        reject("policy_owner_mismatch")
    if "fee_source_mode" in value:
        if value.get("provider") is not None or value.get("currency") is not None:
            reject("policy_bucket_identity_ambiguous")
        parts = (owner, "fee_source_mode")
    else:
        provider, currency = value.get("provider"), value.get("currency")
        if not isinstance(provider, str) or not provider or not isinstance(currency, str) or not currency:
            reject("policy_bucket_identity_unproved")
        parts = (owner, provider, currency)
    # Exact accounting_onboarding_ssot._key contract, including JSON spacing
    # and ensure_ascii default. The observed header must match before restore.
    expected = hashlib.sha256(json.dumps(parts).encode()).hexdigest()
    if header != expected or value.get("_id", expected) != expected:
        reject("policy_bucket_identity_mismatch")
    return expected


def get_path(value, path):
    cursor = value
    for key in path.split("."):
        if not isinstance(cursor, dict) or key not in cursor:
            reject("type_proof_field_missing")
        cursor = cursor[key]
    return cursor


def set_path(value, path, replacement):
    keys = path.split(".")
    cursor = value
    for key in keys[:-1]:
        if not isinstance(cursor, dict) or not isinstance(cursor.get(key), dict):
            reject("type_proof_field_path_unsupported")
        cursor = cursor[key]
    cursor[keys[-1]] = replacement


def decode_type(value, kind):
    if kind == "string":
        if not isinstance(value, str):
            reject("proved_string_representation_invalid")
        return value
    if kind == "objectId":
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{24}", value):
            reject("proved_objectid_representation_invalid")
        return ObjectId(value)
    if kind == "date":
        return aware(value).astimezone(timezone.utc).replace(tzinfo=None)
    reject("bson_type_restoration_unsupported")


def convert_capture(capture, expected_source):
    if not isinstance(capture, dict) or not re.fullmatch(r"[0-9a-f]{40}", expected_source):
        reject("capture_input_invalid")
    metadata = deepcopy(capture.get("metadata") or {})
    owner = metadata.get("owner_id")
    if not isinstance(owner, str) or not owner or owner != owner.strip():
        reject("capture_owner_invalid")
    if metadata.get("source_sha") != expected_source or metadata.get("timezone") != "Asia/Riyadh":
        reject("capture_source_or_timezone_mismatch")
    start, end = business_day(metadata.get("from_date")), business_day(metadata.get("to_date"))
    if end < start:
        reject("capture_period_invalid")
    pages = list(capture.get("pages") or [])
    single_captures = capture.get("captures") or []
    if not isinstance(capture.get("pages", []), list) or not isinstance(single_captures, list):
        reject("capture_pages_missing")
    single_ids = set()
    for item in single_captures:
        if (not isinstance(item, dict) or item.get("capture_kind") != "manual_ui"
                or item.get("ui_page_complete") is not True
                or type(item.get("expected_count")) is not int or not 0 <= item["expected_count"] <= 50
                or not isinstance(item.get("documents"), list)
                or len(item["documents"]) != item["expected_count"]):
            reject("single_page_capture_completion_unproved")
        # Counts are supplied by the observed UI page/count contract. No
        # footer text is invented for this distinct capture format.
        page = {"collection": item.get("collection"), "page": 1,
                "captured_at": item.get("captured_at"), "server_query": item.get("scope"),
                "page_rows": [{"ui_doc_id": doc.get("ui_doc_id")} for doc in item["documents"]],
                "documents": item["documents"], "observed_single_count": item["expected_count"]}
        pages.append(page)
        single_ids.add(id(page))
    if not pages:
        reject("capture_pages_missing")
    by_collection, times = defaultdict(list), []
    for page in pages:
        if not isinstance(page, dict) or not isinstance(page.get("collection"), str):
            reject("capture_page_invalid")
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", page["collection"]):
            reject("capture_collection_invalid")
        times.append(aware(page.get("captured_at")))
        by_collection[page["collection"]].append(page)
    notes = capture.get("type_provenance") or {}
    proofs = capture.get("type_proofs") or []
    if not isinstance(notes, dict) or not isinstance(proofs, list):
        reject("capture_type_evidence_invalid")
    collections, summary = {}, {}
    for name, group in by_collection.items():
        single = any(id(page) in single_ids for page in group)
        if single and len(group) != 1:
            reject("multiple_capture_scopes_require_separate_review")
        note = notes.get(name)
        if (not isinstance(note, dict) or note.get("source_sha") != expected_source
                or note.get("json_native_except_unknown") is not True
                or not isinstance(note.get("source_contract"), str) or not note["source_contract"].strip()
                or not isinstance(note.get("unknown_types"), list)
                or any(not isinstance(p, str) or not p or p.startswith("$") for p in note["unknown_types"])):
            reject("capture_type_provenance_missing")
        ordered = sorted(group, key=lambda p: p.get("page", -1))
        all_ids, retained, omitted, next_first = set(), [], 0, 1
        base_query = None
        footer_total = page_total = None
        for index, page in enumerate(ordered, 1):
            if id(page) in single_ids:
                total = page["observed_single_count"]
                first, last, actual_page, actual_pages = int(total > 0), total, 1, 1
            else:
                first, last, total, actual_page, actual_pages = footer_counts(page.get("footer"))
            if type(page.get("page")) is not int or page["page"] != index or actual_page != index:
                reject("capture_page_sequence_incomplete")
            if footer_total is None:
                footer_total, page_total = total, actual_pages
            elif (total, actual_pages) != (footer_total, page_total):
                reject("capture_pagination_changed")
            if first != (next_first if total else 0):
                reject("capture_row_ranges_incomplete")
            query = page.get("server_query")
            if not isinstance(query, dict) or any(query.get(field) != owner for field in owner_fields(name)):
                reject("capture_query_owner_unproved")
            if base_query is None:
                base_query = deepcopy(query)
            elif canonical(query) != canonical(base_query):
                reject("capture_query_changed_between_pages")
            rows, documents = page.get("page_rows"), page.get("documents")
            if not isinstance(rows, list) or not isinstance(documents, list):
                reject("capture_page_rows_missing")
            if len(rows) != (last - first + 1 if total else 0):
                reject("capture_page_row_count_mismatch")
            copied = {}
            for document in documents:
                if not isinstance(document, dict) or not isinstance(document.get("ui_doc_id"), str):
                    reject("capture_document_identity_missing")
                key = document["ui_doc_id"]
                if key in copied:
                    reject("capture_duplicate_document_copy")
                copied[key] = document
            for row in rows:
                key = row.get("ui_doc_id") if isinstance(row, dict) else None
                if not isinstance(key, str) or not key or key in all_ids:
                    reject("capture_page_identity_duplicate_or_missing")
                all_ids.add(key)
                keep = True
                if name == "unified_orders" and not single:
                    if (query != {"user_id": owner, "order_date": {"$gte": start.isoformat()}}
                            or page.get("client_week_end") != end.isoformat()):
                        reject("capture_order_query_contract_unsupported")
                    observed_day = business_day(row.get("order_date"))
                    if observed_day < start:
                        reject("capture_order_outside_server_query")
                    keep = observed_day <= end
                if not keep:
                    if key in copied:
                        reject("capture_excluded_order_was_copied")
                    omitted += 1
                    continue
                document = copied.pop(key, None)
                if document is None:
                    reject("capture_retained_document_missing")
                raw = document.get("raw_json")
                value = raw_document(raw)
                existing_id = value.get("_id")
                represented_id = existing_id if isinstance(existing_id, str) else (
                    existing_id.get("$oid") if isinstance(existing_id, dict) and set(existing_id) == {"$oid"} else None)
                if represented_id is not None and represented_id != key:
                    reject("capture_physical_identity_disagrees_with_header")
                for field in owner_fields(name):
                    if field != "_id" and value.get(field) != owner:
                        reject("capture_document_owner_mismatch")
                if name == "unified_orders" and not single and value.get("order_date") != row.get("order_date"):
                    reject("capture_order_date_disagrees_with_table")
                if "order_number" in row and value.get("order_number") != row["order_number"]:
                    reject("capture_order_number_disagrees_with_table")
                unknown = set(note["unknown_types"])
                omitted_paths = document.get("omitted_secret_paths") or []
                if not isinstance(omitted_paths, list) or any(not isinstance(p, str) or not p for p in omitted_paths):
                    reject("capture_omitted_paths_invalid")
                unknown.update(omitted_paths)
                if "_id" not in value:
                    unknown.add("_id")
                restorations = []
                if name == "mz2_provider_fee_policies_v2" and note.get("restore_policy_id") is True:
                    value["_id"] = policy_identity(owner, value, key)
                    unknown.discard("_id")
                    restorations.append({"path": "_id", "basis": "source_policy_bucket_hash"})
                retained.append({"source_record_key": key, "value": value, "unknown": unknown,
                                 "restorations": restorations, "capture_page": index,
                                 "clipboard_sha256": hashlib.sha256(raw.encode()).hexdigest()})
            if copied:
                reject("capture_document_not_in_page_registry")
            next_first = last + 1
        if len(group) != page_total or len(all_ids) != footer_total or next_first != footer_total + 1:
            reject("capture_page_or_total_incomplete")
        by_id = {r["source_record_key"]: r for r in retained}
        applied = set()
        for proof in proofs:
            if not isinstance(proof, dict) or proof.get("collection") != name:
                continue
            field, kind = proof.get("field"), proof.get("bson_type")
            if not isinstance(field, str) or not field or kind not in {"string", "objectId", "date"}:
                reject("type_proof_contract_invalid")
            expected_query = deepcopy(base_query)
            if field in expected_query:
                reject("type_proof_filter_collision_unsupported")
            expected_query[field] = {"$type": kind}
            if proof.get("query") != expected_query:
                reject("type_proof_query_mismatch")
            keys = proof.get("ui_doc_ids")
            if (not isinstance(keys, list) or any(not isinstance(k, str) for k in keys)
                    or len(set(keys)) != len(keys) or type(proof.get("observed_count")) is not int
                    or proof["observed_count"] != len(keys) or proof.get("exhausted") is not True
                    or not set(keys) <= all_ids):
                reject("type_proof_scope_incomplete")
            times.append(aware(proof.get("captured_at")))
            for key in keys:
                if key not in by_id:
                    continue  # An independently dated out-of-week row.
                pair = (key, field)
                if pair in applied:
                    reject("type_proof_conflict")
                applied.add(pair)
                record = by_id[key]
                original = key if field == "_id" and "_id" not in record["value"] else get_path(record["value"], field)
                set_path(record["value"], field, decode_type(original, kind))
                record["unknown"].discard(field)
                record["restorations"].append({"path": field, "basis": "observed_bson_type_query", "bson_type": kind})
        documents = []
        for record in retained:
            value = json.loads(json_util.dumps(record.pop("value"), json_options=CANONICAL_JSON_OPTIONS))
            documents.append({**record, "encoding": "canonical_extended_json",
                              "unknown_types": sorted(record.pop("unknown")), "value": value})
            documents[-1].pop("unknown", None)
        scope = deepcopy(base_query)
        if name == "unified_orders" and not single:
            scope["order_date"]["$lte"] = end.isoformat()
        collections[name] = [{"scope": scope, "complete": True, "exhausted": True,
                              "expected_count": len(documents), "ordering": "captured", "documents": documents}]
        summary[name] = {"observed_pages": page_total, "observed_server_rows": footer_total,
                         "retained_rows": len(documents), "proved_after_week_rows": omitted,
                         "pagination_evidence": "observed_single_page_count" if single else "literal_page_footers",
                         "server_query": base_query, "retained_scope": scope}
    metadata.update({"capture_kind": "manual_ui_documents", "atomic_snapshot": False,
                     "started_at": min(times).isoformat(), "completed_at": max(times).isoformat(),
                     "capture_summary": summary, "type_provenance": deepcopy(notes),
                     "source_versions": deepcopy(capture.get("source_versions") or {})})
    return {"schema_version": 1, "metadata": metadata, "collections": collections}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("--expected-source", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        if args.capture.is_symlink() or stat.S_IMODE(args.capture.stat().st_mode) != 0o600:
            reject("capture_file_not_private")
        if not args.output.parent.is_dir() or stat.S_IMODE(args.output.parent.stat().st_mode) != 0o700:
            reject("output_directory_not_private")
        value = convert_capture(json.loads(args.capture.read_text()), args.expected_source)
        payload = canonical(value).encode()
        import os
        descriptor = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
        print(json.dumps({"conversion_complete": True, "atomic_snapshot": False,
                          "independent_acceptance": False, "collections": len(value["collections"]),
                          "private_bundle_sha256": hashlib.sha256(payload).hexdigest()}))
        return 0
    except Exception as error:
        print(json.dumps({"conversion_complete": False, "independent_acceptance": False,
                          "reason": str(error) if isinstance(error, CaptureGap) else "capture_conversion_failed"}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
