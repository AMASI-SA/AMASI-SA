"""Verify the single-platform immutable receipts written by Mezan's page reducer."""
from decimal import Decimal
from zoneinfo import ZoneInfo

from operational_balance_store import digest
from operational_order_payment_events import BASIS, EVENT, REGISTRY, registry
from operational_payment_evidence import _amount, _instant
from operational_provider_dates import verified_original_obligation


def verified_page_keys(state, oid, number, payment, created, sealed, reference):
    """Return the exact checked fact keys to exclude from the remaining overlap scan.

    Use the canonical verifier first, then check event amounts against the
    original cumulative identities. An equal total does not prove the same
    individual payments. A legacy carry-forward or a mixed platform needs
    separate matching and never qualifies here.
    """
    owner = state["owner_id"]
    engine = state["engine"]
    page = payment["order_page_balance"]
    party = payment["provider"]
    parent, summary_key = "provider:" + oid, "provider_order_balance:" + oid
    facts, claim = engine["facts"], engine["obligations"][parent]
    order = {"id": oid, "order_number": number, "created_at": created.isoformat(),
             "currency": "SAR", "payment": payment}
    saved = registry(state, oid)
    if (not saved or saved["obligation_ids"] != {party: parent}
            or claim.get("recognition_basis") != BASIS or claim.get("incomplete")
            or claim["party_id"] != party or claim["order_id"] != oid
            or _instant(claim["order_created_at"]) != created
            or _instant(engine["order_versions"][oid]) != _instant(page["source_updated_at"])
            or _amount(claim["confirmed"], "SAR") != _amount(page["paid"], "SAR")
            or not verified_original_obligation(state, order, parent, claim, sealed)):
        raise ValueError("paid page claim unverified")

    total = Decimal(0)
    last = created
    dated_receipts = set()
    for key in saved["entries"]:
        item = facts[key]
        value = _amount(item["amount"], "SAR")
        recorded = _instant(item["recorded_at"])
        effective = _instant(item["payment_at"]) if "payment_at" in item else created
        basis = "native_payment_date" if "payment_at" in item else "order_creation_date"
        before_after = [format(total, ".2f"), format(total + value, ".2f")]
        if (item["provider"] != party or item["ledger_id"] != key or "legacy_obligation_id" in item
                or key != EVENT + digest([owner, oid, "SAR", party, before_after])
                or not last <= recorded <= sealed or not created <= effective <= recorded
                or item["business_date_basis"] != basis
                or item["business_date"] != effective.astimezone(ZoneInfo("Asia/Riyadh")).date().isoformat()):
            raise ValueError("paid page receipt identity or date conflict")
        if "payment_at" in item:
            dated_receipts.add(effective)
        total += value
        last = recorded
    if total != _amount(page["paid"], "SAR"):
        raise ValueError("paid page receipts do not cover the principal")

    # The order-page snapshot is deliberately the FIRST observation. Later
    # confirmed deltas are stored individually and do not rewrite that page.
    if page.get("payment_at") and dated_receipts and _instant(page["payment_at"]) not in dated_receipts:
        raise ValueError("recorded payment dates conflict with customer payment")
    first = facts[saved["entries"][0]]
    summary = facts[summary_key]
    if (any(summary[k] != page[k] for k in ("source", "recognition_basis", "owner_id",
            "order_id", "order_number", "provider", "currency", "order_created_at"))
            or summary["paid"] != first["amount"] or summary["gross"] != first["amount"]
            or summary["remaining"] != "0.00"
            or _instant(summary["observed_at"]) != _instant(first["recorded_at"])
            or not created <= _instant(summary["source_updated_at"]) <= _instant(summary["observed_at"])
            or any(summary.get(k) != first.get(k) or claim.get(k) != first.get(k)
                   for k in ("business_date_basis", "payment_at"))
            or summary.get("transaction_reference") not in (None, reference)):
        raise ValueError("first paid page does not corroborate receipts")
    return {REGISTRY + oid, summary_key, *saved["entries"]}


def checked_allocations(view, oid, number, party, sealed):
    """Explain only saved single-order bank allocations after principal matches.

    The actual fee belongs to a settlement. A pooled fee may not be split
    across orders by inference. All unchecked movements remain visible to
    the normal alternative-effect scan. This never confirms bank clearance.
    """
    from operational_balance_engine import allocation_totals
    from operational_monitor_paid_effect_overlaps import MAX_SAVED_ROWS, MAX_NESTED_ROWS

    parent = "provider:" + oid
    rows = view["movements"]
    if not isinstance(rows, list) or len(rows) > MAX_SAVED_ROWS:
        raise ValueError("unbounded allocation inventory")
    pending, checked = [], []
    budget = MAX_NESTED_ROWS
    seen_ids, seen_refs, duplicates = set(), set(), set()
    for row in rows:
        lines = row.get("allocations", [])
        if not isinstance(lines, list) or len(lines) > budget:
            raise ValueError("unbounded allocation lines")
        budget -= len(lines)
        identifier = row.get("id")
        bank_ref = (row.get("bank_id"), (row.get("reference") or "").strip())
        if identifier in seen_ids:
            duplicates.add(identifier)
        if bank_ref in seen_refs:
            duplicates.add(bank_ref)
        seen_ids.add(identifier)
        seen_refs.add(bank_ref)
        if not any(line["obligation_id"] == parent for line in lines):
            pending.append(row)
            continue
        if (len(lines) != 1 or row["party_type"] != "provider" or row["party_id"] != party
                or row["currency"] != "SAR" or row["direction"] != "incoming"
                or row["kind"] not in ("settlement", "collection") or row.get("settlement_scope") == "account"
                or row["bank_kind"] != "bank" or row.get("owner_id", view["owner_id"]) != view["owner_id"]
                or row.get("bank_currency") not in (None, "SAR")
                or (row.get("bank_arrival_confirmed") is not None and row["bank_arrival_confirmed"] is not True)
                or row.get("status") not in (None, "confirmed", "posted", "completed")
                or any(row.get(k) for k in ("cancelled", "cancelled_at", "reversed", "reversed_at", "voided"))
                or any(row.get(k) is not None and str(row[k]) != wanted
                       for k, wanted in (("order_id", oid), ("order_number", number),
                                         ("original_order_number", number)))
                or any(not isinstance(row[k], str) or not row[k].strip()
                       for k in ("actor_id", "request_id", "bank_id", "reference"))
                or row["request_id"].startswith("order-bank:")
                or identifier != digest(["movement", row["actor_id"], row["request_id"]])):
            raise ValueError("ambiguous allocation identity")
        checked.append(row)
    if not checked:
        return view, None

    engine = view["engine"]
    entries = iter(engine["facts"][key] for key in engine["facts"][REGISTRY + oid]["entries"])
    receipt = next(entries, None)
    available = net = fees = Decimal(0)
    for row in sorted(checked, key=lambda m: _instant(m["occurred_at"])):
        at = _instant(row["occurred_at"])
        while receipt and _instant(receipt["recorded_at"]) <= at:
            available += _amount(receipt["amount"], "SAR")
            receipt = next(entries, None)
        amount = _amount(row["amount"], "SAR")
        fee = _amount(row["actual_fee_amount"], "SAR")
        applied = _amount(row["allocations"][0]["amount"], "SAR")
        if (row["id"] in duplicates or (row["bank_id"], row["reference"].strip()) in duplicates
                or at > sealed or amount <= 0 or amount + fee != applied
                or applied > available or (fee and row["kind"] != "settlement")):
            raise ValueError("duplicate, stale or excessive settlement")
        available -= applied
        net += amount
        fees += fee
    allocated = allocation_totals({"movements": checked})[parent]
    confirmed = _amount(engine["obligations"][parent]["confirmed"], "SAR")
    if net + fees != allocated or allocated > confirmed:
        raise ValueError("unverified settlement totals")
    summary = {"currency": "SAR", "allocated": format(allocated, ".2f"),
               "bank_net": format(net, ".2f"), "actual_fee": format(fees, ".2f"),
               "allocation_scope": "full" if allocated == confirmed else "partial",
               "bank_statement_verified": False}
    return {**view, "movements": pending}, summary
