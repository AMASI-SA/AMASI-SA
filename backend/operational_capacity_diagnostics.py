"""Closed, bounded byte-only capacity observations; no source or financial data."""

STAGES = frozenset({
    'issues_selection', 'issues_bson', 'issues_head', 'snapshot_selection',
    'snapshot_bson', 'snapshot_head', 'audit_page',
})
COMPONENTS = frozenset({
    'requests_bson_bytes', 'movements_bson_bytes', 'top_audit_bson_bytes',
    'reconciliation_bson_bytes', 'engine_bson_bytes', 'issues_plain_bytes',
    'issues_compressed_bytes', 'snapshot_plain_bytes', 'snapshot_compressed_bytes',
    'unclassified_head_bytes',
})
MAX_BYTES = 2 ** 31 - 1
MAX_FIELDS = 32


def _bytes(value, *, positive=False):
    return type(value) is int and (1 if positive else 0) <= value <= MAX_BYTES


def safe_capacity_diagnostic(payload):
    """Return only the versioned vocabulary and exact nonnegative byte integers.

    Unknown fields are discarded, never formatted. Invalid required values
    discard the observation; invalid optional components cannot hide its stage.
    Plain containers and bounded key counts also exclude custom object hooks.
    """
    if (type(payload) is not dict or len(payload) > MAX_FIELDS
            or any(type(key) is not str for key in payload)):
        return None
    version, stage = payload.get('version'), payload.get('stage')
    measured, limit = payload.get('measured_bytes'), payload.get('limit_bytes')
    if (type(version) is not int or version != 1 or type(stage) is not str or stage not in STAGES
            or not _bytes(measured) or not _bytes(limit, positive=True)):
        return None
    result = {'version': 1, 'stage': stage, 'measured_bytes': measured, 'limit_bytes': limit}
    values = payload.get('components')
    if (type(values) is dict and len(values) <= MAX_FIELDS
            and all(type(key) is str for key in values)):
        components = {key: values[key] for key in sorted(COMPONENTS)
                      if key in values and _bytes(values[key])}
        if components:
            result['components'] = components
    return result
