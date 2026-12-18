"""Pure content bindings for bounded, saved-only monitoring pages."""
from hashlib import sha256
import json

ROW_INTEGRITY_SCHEMA = "operational-monitor-row-content-v2"
MAX_SNAPSHOT_ROWS = 2000
SEGMENT_INTEGRITY_SCHEMA = "operational-monitor-segmented-content-v1"
MAX_SNAPSHOT_SEGMENTS = 256
MAX_PROJECTION_ROWS = MAX_SNAPSHOT_ROWS * MAX_SNAPSHOT_SEGMENTS
FIELDS = (
    "reference", "source_type", "source_id", "reason_code", "reason_label",
    "status", "expected_effect", "recorded_effect_id", "business_date",
    "amount", "currency", "case_id", "refund_reference", "refund_scope",
    "refund_source_type", "refund_source_id", "refund_source_label",
    "monitor_party_kind", "monitor_party_key", "monitor_party_name",
    "monitor_document_kind", "monitor_document_key",
)


def fingerprint(value):
    return sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")).hexdigest()


def row_digest(owner, category, generation, position, row):
    content = {key: row[key] for key in FIELDS if key in row}
    return fingerprint([
        ROW_INTEGRITY_SCHEMA, owner, category, generation, position, content,
    ])


EMPTY_ITEMS_DIGEST = fingerprint(["monitor-items-v1", []])


def segment_identity(owner, category, generation, ordinal):
    return fingerprint([SEGMENT_INTEGRITY_SCHEMA, owner, category, generation, ordinal])


def segment_digest(owner, category, generation, ordinal, digests):
    return fingerprint([SEGMENT_INTEGRITY_SCHEMA, owner, category, generation, ordinal, digests])


def valid_segments(header):
    """Bound the root manifest independently of the number of saved cases."""
    import re
    count = header.get("count")
    hashes = header.get("segment_digests")
    return (
        header.get("row_integrity_schema") == SEGMENT_INTEGRITY_SCHEMA
        and header.get("coverage") == "partial"
        and type(count) is int and MAX_SNAPSHOT_ROWS < count <= MAX_PROJECTION_ROWS
        and header.get("segment_size") == MAX_SNAPSHOT_ROWS
        and type(hashes) is list
        and len(hashes) == (count + MAX_SNAPSHOT_ROWS - 1) // MAX_SNAPSHOT_ROWS
        and len(hashes) <= MAX_SNAPSHOT_SEGMENTS
        and all(type(v) is str and re.fullmatch(r"[a-f0-9]{64}", v) for v in hashes)
    )
