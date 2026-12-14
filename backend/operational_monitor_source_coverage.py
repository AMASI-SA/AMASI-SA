"""Code-only inventory of Mezan monitoring adapters: not a live-source scan.

This guard supports a separate, review-only extension of issue #2407.
A source *adapter declaration* does not imply the worker was run, an original
source was exhaustively read, an accounting effect was matched, or a missing
posting exists. No financial writer, database, scheduler, or HTTP access here.
"""
from __future__ import annotations

from operational_monitor_read_model import CATEGORIES as UI_CATEGORIES
from operational_monitor_saved_worker import CATEGORIES as SAVED_WORKER_CATEGORIES
from operational_monitor_partial_candidate_bridge import ALLOWED_CANDIDATES


def coverage_contract(*, taxonomy=None, saved_adapters=None, allowed=None):
    """Fail closed if monitored taxonomy and saved-source candidate gate drift.

    Return no numeric totals and never call a collector. A future adapter is
    not considered supported until the worker AND the publication candidate
    boundary declare it consistently. Real source completeness is independent.
    """
    taxonomy = UI_CATEGORIES if taxonomy is None else taxonomy
    saved_adapters = SAVED_WORKER_CATEGORIES if saved_adapters is None else saved_adapters
    allowed = ALLOWED_CANDIDATES if allowed is None else allowed
    if (not isinstance(taxonomy, (tuple, list))
            or not isinstance(saved_adapters, (tuple, list))
            or not isinstance(allowed, (tuple, list, frozenset, set))
            or not taxonomy or len(taxonomy) > 50
            or len(taxonomy) != len(set(taxonomy))
            or len(saved_adapters) != len(set(saved_adapters))
            or any(not isinstance(k, str) or not k or len(k) > 64
                   for k in tuple(taxonomy) + tuple(saved_adapters) + tuple(allowed))
            or len(allowed) != len(set(allowed))):
        raise ValueError("monitor_source_taxonomy_invalid")
    universe = frozenset(taxonomy)
    declared = frozenset(saved_adapters)
    verified_gate = frozenset(allowed)
    if not declared.issubset(universe) or declared != verified_gate:
        raise ValueError("monitor_saved_adapter_candidate_gate_mismatch")

    rows = [{
        "category": category,
        "saved_adapter_declared": category in declared,
        "adapter_contract": (
            "declared_partial_saved_source_only" if category in declared
            else "no_saved_source_adapter"
        ),
        "live_source_verified": False,
        "posting_effect_inventory_verified": False,
        "certified_missing_count": None,
        "original_source_complete": False,
        "source_reads_performed": False,
        "financial_posting_performed": False,
    } for category in taxonomy]
    return {
        "schema": "mezan-monitor-source-coverage-contract-v1",
        "scope": "code_declarations_only",
        "categories": rows,
        "category_count": len(taxonomy),
        "saved_adapter_declared_count": len(declared),
        "no_saved_adapter_count": len(taxonomy) - len(declared),
        "certified_missing_count": None,
        "original_source_complete": False,
        "source_reads_performed": False,
        "financial_posting_performed": False,
        "production_activation_authorized": False,
    }
