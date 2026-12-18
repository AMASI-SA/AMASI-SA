"""Explicit worker-only runner for saved monitoring observations.

NOT attached to FastAPI, payment, Salla sync, finance reads, boot, or a timer.
Enabled only by a dedicated owner-bound worker's exact environment switch.
This does not activate the production worker by itself.

Only the monitor snapshot publisher can write, solely to monitor collections.
Source scanners return partial saved evidence, NEVER certified missing totals.
"""
from __future__ import annotations

from datetime import datetime, timezone
import os

from operational_monitor_snapshot_publisher import HEADERS, SCHEMA, fingerprint
from operational_monitor_saved_source_issues import collect_saved_source_issues
from operational_monitor_failure_diagnostics import failure_diagnostic

ENABLED = "MEZAN_MONITOR_SAVED_SCAN_ENABLED"
CATEGORIES = ("refund_sources", "driver_receipts", "pos_receipts", "inventory", "suppliers", "supplier_payments", "advertising", "gateway_fees", "expenses", "payroll", "commissions", "custody", "taxes", "fx", "providers", "other", "shipping", "order_payments", "orders", "cash_receipts", "drivers", "settlements", "returns", "return_shipping", "bank_transfers")


def enabled():
    return os.environ.get(ENABLED, "").strip().lower() == "true"


async def _read_category(db, owner_id, category):
    if category == "refund_sources":
        from operational_monitor_saved_refund_candidates import collect_saved_refund_candidates
        return await collect_saved_refund_candidates(db, owner_id)
    if category == "driver_receipts":
        from operational_monitor_saved_driver_receipts import collect_saved_driver_receipt_candidates
        return await collect_saved_driver_receipt_candidates(db, owner_id)
    if category == "pos_receipts":
        from operational_monitor_saved_pos_receipts import collect_saved_pos_receipt_candidates
        return await collect_saved_pos_receipt_candidates(db, owner_id)
    if category == "inventory":
        from operational_monitor_saved_inventory import collect_saved_inventory_receiving_candidates
        return await collect_saved_inventory_receiving_candidates(db, owner_id)
    if category == "suppliers":
        from operational_monitor_saved_supplier_receiving import collect_saved_receiving_candidates
        return await collect_saved_receiving_candidates(db, owner_id)
    if category == "supplier_payments":
        from operational_monitor_saved_supplier_payments import collect_saved_supplier_payment_cases
        return await collect_saved_supplier_payment_cases(db, owner_id)
    if category == "advertising":
        from operational_monitor_saved_advertising import collect_saved_advertising_gap_cases
        return await collect_saved_advertising_gap_cases(db, owner_id)
    if category == "gateway_fees":
        from operational_monitor_saved_gateway_fees import collect_saved_gateway_fee_reviews
        return await collect_saved_gateway_fee_reviews(db, owner_id)
    if category == "expenses":
        from operational_monitor_saved_general_expenses import collect_saved_general_expense_candidates
        return await collect_saved_general_expense_candidates(db, owner_id)
    if category == "payroll":
        from operational_monitor_saved_payroll import collect_saved_payroll_review
        return await collect_saved_payroll_review(db, owner_id)
    if category == "commissions":
        from operational_monitor_saved_commissions import collect_saved_commission_review
        return await collect_saved_commission_review(db, owner_id)
    if category == "custody":
        from operational_monitor_saved_employee_advances import collect_saved_employee_advance_review
        return await collect_saved_employee_advance_review(db, owner_id)
    if category == "taxes":
        from operational_monitor_saved_input_vat import collect_saved_purchase_input_vat_review
        return await collect_saved_purchase_input_vat_review(db, owner_id)
    if category == "fx":
        from operational_monitor_saved_advertising_fx import collect_saved_advertising_fx_reviews
        return await collect_saved_advertising_fx_reviews(db, owner_id)
    if category == "providers":
        from operational_monitor_saved_bnpl_providers import collect_saved_bnpl_provider_reviews
        return await collect_saved_bnpl_provider_reviews(db, owner_id)
    if category == "other":
        from operational_monitor_saved_fixed_assets import collect_saved_fixed_asset_review
        return await collect_saved_fixed_asset_review(db, owner_id)
    if category == "shipping":
        from operational_monitor_saved_shipping_issues import collect_saved_shipping_issue_candidates
        return await collect_saved_shipping_issue_candidates(db, owner_id)
    if category == "order_payments":
        from operational_monitor_saved_payment_reviews import collect_saved_payment_evidence_reviews
        return await collect_saved_payment_evidence_reviews(db, owner_id)
    if category == "orders":
        from operational_monitor_saved_order_inbox import collect_saved_order_inbox_candidates
        return await collect_saved_order_inbox_candidates(db, owner_id)
    if category in {"cash_receipts", "drivers"}:
        from operational_monitor_saved_delivery_jobs import collect_saved_delivery_job_cases
        return await collect_saved_delivery_job_cases(db, owner_id, category=category)
    if category == "settlements":
        from operational_monitor_saved_statements import collect_saved_statement_review_candidates
        return await collect_saved_statement_review_candidates(db, owner_id)
    if category in {"returns", "return_shipping"}:
        from operational_monitor_saved_item_returns import collect_saved_item_return_cases
        return await collect_saved_item_return_cases(db, owner_id, category=category)
    if category == "bank_transfers":
        from operational_monitor_saved_bank_receipts import collect_saved_bank_receipt_reviews
        return await collect_saved_bank_receipt_reviews(db, owner_id)
    raise ValueError("unknown monitor preview category")


def _stamp(value):
    if value is None:
        return datetime.now(timezone.utc).isoformat()
    if not isinstance(value, str):
        raise ValueError("monitor observation time invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("monitor observation time invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("monitor observation time must have timezone")
    return parsed.astimezone(timezone.utc).isoformat()


async def run_saved_monitor_cycle(db, *, owner_id, bound_owner_id,
                                  categories=CATEGORIES, observed_at=None):
    """May run ONLY from a separately authenticated owner-bound worker.

    The explicit bound_owner_id is its server-side identity, not caller input
    from a request. This function intentionally has no API route or scheduler.
    """
    if (not isinstance(owner_id, str) or not owner_id.strip()
            or owner_id != bound_owner_id):
        raise ValueError("monitor worker owner binding invalid")
    if not isinstance(categories, (tuple, list)) or len(categories) > len(CATEGORIES):
        raise ValueError("monitor category scope invalid")
    if len(categories) != len(set(categories)) or not set(categories).issubset(CATEGORIES):
        raise ValueError("monitor category scope invalid")
    if not enabled():
        return {"enabled": False, "source_reads_performed": False,
                "financial_posting_performed": False, "categories": []}
    stamp = _stamp(observed_at)
    from operational_monitor_partial_candidate_bridge import publish_partial_candidates
    from operational_monitor_source_batches import combine_candidates
    from operational_monitor_party_identity import label_parties
    try:
        saved_issues = await collect_saved_source_issues(db, owner_id)
    except Exception as error:
        # Never erase prior incident cases by publishing a weaker source
        # subset when the saved incident inventory cannot be verified.
        saved_issues = None
        inventory_failure = failure_diagnostic(error, "saved_incidents")
    results = []
    # Deliberately one category at a time to bound connection pressure on the
    # existing financial owner state. This is outside all web request paths.
    for category in categories:
        if saved_issues is None:
            results.append({"category": category, "status": "source_unavailable",
                            "certified_count": None, "diagnostic": inventory_failure})
            continue
        stage = "read_source"
        try:
            candidate = await _read_category(db, owner_id, category)
            if not isinstance(candidate, dict) or candidate.get("category") != category:
                raise ValueError("monitor candidate category invalid")
            stage = "combine_sources"
            candidate = combine_candidates(category, [candidate, saved_issues[category]],
                "saved_source_adapters_plus_existing_operational_incidents")
            stage = "label_parties"
            candidate = await label_parties(db, owner_id, candidate)
            identity = fingerprint(["monitor-header", owner_id, category])
            stage = "read_previous"
            previous = await db[HEADERS].find_one(
                {"_id": identity, "owner_id": owner_id,
                 "schema": SCHEMA, "category": category},
                {"_id": 0, "generation": 1, "coverage": 1, "scanned_at": 1},
            )
            # A weaker saved-source scan must never replace a fully verified
            # original-source/effect comparison already committed.
            if previous is not None and previous.get("coverage") == "complete":
                results.append({"category": category, "status": "verified_generation_preserved"})
                continue
            if previous is not None and previous.get("scanned_at"):
                try:
                    last = _stamp(previous["scanned_at"])
                except ValueError as exc:
                    raise ValueError("monitor saved header time invalid") from exc
                if last > stamp:
                    results.append({"category": category, "status": "newer_generation_preserved"})
                    continue
            stage = "publish_partial"
            outcome = await publish_partial_candidates(
                db, owner_id, candidate, observed_at=stamp,
                expected_generation=previous.get("generation") if previous else None,
            )
            results.append({
                "category": category,
                "status": "published_partial" if outcome.get("published") else
                          "unchanged_partial",
                "coverage": "partial",
                "certified_count": None,
            })
        except Exception as error:
            # A failure cannot erase an earlier header or invent a zero count.
            # Do not leak customer/receipt/DB exceptions in these worker results.
            results.append({"category": category, "status": "source_unavailable",
                            "certified_count": None,
                            "diagnostic": failure_diagnostic(error, stage)})
    return {"enabled": True, "source_reads_performed": True,
            "financial_posting_performed": False, "categories": results,
            "observed_at": stamp}
