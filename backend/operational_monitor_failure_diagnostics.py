"""Bounded monitor-control failure evidence, never exception messages or data."""
from __future__ import annotations

DIAGNOSTIC_SCHEMA = "saved-monitor-failure-v1"
STAGES = frozenset({"saved_incidents", "read_source", "combine_sources",
                    "label_parties", "read_previous", "publish_partial"})
KINDS = frozenset({"source_contract_rejected", "reader_interface_mismatch",
                   "access_rejected", "read_timeout", "source_type_invalid",
                   "source_field_unavailable", "source_exception"})
# Only repository-owned locations useful for the saved-source collaboration.
# Do not retain host paths, arbitrary filenames, function names or error text.
SOURCES = frozenset({
    "operational_monitor_saved_worker.py", "operational_monitor_worker_service.py",
    "operational_monitor_saved_advertising.py", "ads_manager/service.py",
    "ad_spend_reporting.py", "integrations_control_center/service.py",
    "integrations_control_center/legacy_readers.py",
    "operational_monitor_partial_candidate_bridge.py",
    "operational_monitor_snapshot_publisher.py",
    "operational_monitor_segmented_projection.py",
    "operational_monitor_projection_integrity.py", "operational_state_pages.py",
    "operational_monitor_party_identity.py",
})
MAX_LOCATIONS = 6


def failure_diagnostic(error, stage):
    kind = {
        ValueError: "source_contract_rejected",
        AttributeError: "reader_interface_mismatch",
        PermissionError: "access_rejected", TimeoutError: "read_timeout",
        TypeError: "source_type_invalid", KeyError: "source_field_unavailable",
    }.get(type(error), "source_exception")
    locations = []
    trace = error.__traceback__
    while trace is not None:
        filename = trace.tb_frame.f_code.co_filename.replace("\\", "/")
        source = next((name for name in SOURCES
                       if filename == name or filename.endswith("/" + name)), None)
        if source and 0 < trace.tb_lineno <= 100000:
            locations.append({"source": source, "line": trace.tb_lineno})
        trace = trace.tb_next
    result = {"schema": DIAGNOSTIC_SCHEMA, "stage": stage, "kind": kind,
              "locations": locations[-MAX_LOCATIONS:]}
    return sanitized_diagnostic(result)


def sanitized_diagnostic(value):
    """Revalidate the fixed vocabulary at the coordinator persistence boundary."""
    if (not isinstance(value, dict)
            or set(value) != {"schema", "stage", "kind", "locations"}
            or value.get("schema") != DIAGNOSTIC_SCHEMA
            or not isinstance(value.get("stage"), str) or value["stage"] not in STAGES
            or not isinstance(value.get("kind"), str) or value["kind"] not in KINDS
            or not isinstance(value.get("locations"), list)
            or len(value["locations"]) > MAX_LOCATIONS):
        return None
    locations = []
    for row in value["locations"]:
        if (not isinstance(row, dict) or set(row) != {"source", "line"}
                or not isinstance(row.get("source"), str) or row["source"] not in SOURCES
                or type(row.get("line")) is not int or not 0 < row["line"] <= 100000):
            return None
        locations.append({"source": row["source"], "line": row["line"]})
    return {"schema": DIAGNOSTIC_SCHEMA, "stage": value["stage"],
            "kind": value["kind"], "locations": locations}
