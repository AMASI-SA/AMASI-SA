"""Pure content bindings for bounded, saved-only monitoring pages."""
from hashlib import sha256
import json

ROW_INTEGRITY_SCHEMA = "operational-monitor-row-content-v2"
MAX_SNAPSHOT_ROWS = 2000
FIELDS = (
    "reference", "source_type", "source_id", "reason_code", "reason_label",
    "status", "expected_effect", "recorded_effect_id", "business_date",
    "amount", "currency", "case_id", "refund_reference", "refund_scope",
    "refund_source_type", "refund_source_id", "refund_source_label",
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
