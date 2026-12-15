"""Read-only monetary projection of an existing immutable employee approval.

The approval is financial authority in its own right. The local accounting
worker's mutable status, receipt-file availability and bank matching are not
additional approval gates. This initial slice exports bank receipts only; it
does not infer a sale, POS destination, settlement or executed refund.
"""
from datetime import datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import hmac
import json
import re


POLICY = "employee_manual_receipt_approval_v1"
SOURCE_NAMESPACE = "operational_driver_review_events_v1"
POST_EVENT_FIELDS = frozenset({"_id", "seal", "fact", "posting_status", "posting_note",
                               "posting_result", "posted_at"})
HEX64 = re.compile(r"[a-f0-9]{64}\Z")
IDENTITY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}\Z", re.ASCII)


def _digest(value):
    # Byte-identical to operational_balance_store.digest, the original writer's
    # versioned decision seal. Do not import its financial writer dependencies.
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":"), default=str).encode()).hexdigest()


def _identity(value):
    if type(value) is int and value > 0:
        value = str(value)
    return value if type(value) is str and IDENTITY.fullmatch(value) else None


def _stamp(value):
    if type(value) is not str or not 10 < len(value) <= 40 or "T" not in value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return value if parsed.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


def _money(value):
    if type(value) not in (str, int, float, Decimal) or len(str(value)) > 64:
        return None
    try:
        amount = Decimal(str(value))
        if (not amount.is_finite() or not Decimal("0.00") < amount <= Decimal("999999999999999.99")
                or amount != amount.quantize(Decimal("0.01"))):
            return None
        return format(amount, ".2f")
    except (InvalidOperation, ValueError, ArithmeticError):
        return None


def describe_manual_receipt(row, *, owner_id):
    """One original row -> documentary facts or a fixed per-row diagnostic.

    No record is changed, and no fields from the receipt file, customer profile,
    mutable worker result or operational state are consulted. Original receipt
    tokens can be download capabilities and must never cross this boundary.
    """
    source_id = row.get("_id") if type(row) is dict else None
    safe_id = source_id if type(source_id) is str and HEX64.fullmatch(source_id) else None

    def diagnostic(code):
        return {"status": "diagnostic", "source_record_id": safe_id, "code": code}

    if type(row) is not dict or row.get("user_id") != owner_id:
        return diagnostic("scope_invalid")
    snapshot = row.get("review_snapshot")
    if type(snapshot) is not dict or snapshot.get("user_id") != owner_id:
        return diagnostic("scope_invalid")
    supplied = row.get("seal")
    if (row.get("kind") != "decision" or row.get("decision") != "approved"
            or row.get("approval_policy") != POLICY
            or type(supplied) is not str or not HEX64.fullmatch(supplied)):
        return diagnostic("decision_invalid")
    try:
        valid_seal = hmac.compare_digest(supplied, _digest(
            {key: value for key, value in row.items() if key not in POST_EVENT_FIELDS}))
    except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        valid_seal = False
    if not valid_seal:
        return diagnostic("decision_invalid")
    review_id = _identity(snapshot.get("id") or snapshot.get("assignment_id"))
    assignment_id = _identity(snapshot.get("assignment_id"))
    revision = snapshot.get("revision", 1)
    if (not review_id or not assignment_id or type(revision) is not int or revision < 1
            or safe_id != _digest([owner_id, POLICY, review_id, revision])):
        return diagnostic("decision_identity_invalid")
    approved_at = _stamp(row.get("at"))
    approved_by = _identity(row.get("actor_id"))
    if not approved_at or not approved_by:
        return diagnostic("approval_evidence_missing")
    amount = _money(snapshot.get("amount"))
    if amount is None:
        return diagnostic("amount_invalid")
    if snapshot.get("currency", "SAR") != "SAR":
        return diagnostic("currency_unsupported")
    if snapshot.get("payment_method") != "bank_transfer":
        return diagnostic("payment_method_unsupported")
    destination = _identity(snapshot.get("bank_account_id"))
    if not destination:
        return diagnostic("destination_missing")
    party = _identity(snapshot.get("driver_id"))
    if not party:
        return diagnostic("party_missing")
    order_id = _identity(snapshot.get("order_id"))
    if not order_id:
        return diagnostic("order_identity_missing")
    # As in the original manual posting policy, an absent display reference
    # can use the already-proven order ID; it cannot invent a different order.
    order_number = _identity(snapshot.get("order_number")) or order_id
    return {"status": "documentary", "document": {
        "event_id": "mezan:manual-receipt:" + safe_id,
        "kind": "collection", "source_namespace": SOURCE_NAMESPACE,
        "source_record_id": safe_id, "revision": supplied,
        "amount": amount, "currency": "SAR", "accounting_currency": "SAR",
        "exchange_rate_to_sar": "1", "amount_sar": amount,
        "approved_at": approved_at, "executed_at": None, "time_basis": "approval",
        "order": {"id": order_id, "number": order_number},
        "party": {"type": "store_driver", "id": party},
        "destination": {"type": "bank", "id": destination},
        "original_reference": {"namespace": "store_delivery_payment_reviews", "id": review_id,
                               "revision": str(revision), "assignment_id": assignment_id},
        "basis": {"policy": POLICY, "kind": "employee_manual_attestation", "approved_by": approved_by},
        "party_role": "receipt_responsible_driver",
    }}


def project_manual_receipt(row, *, owner_id):
    """The saved decision lacks an independent original transfer identity.

    The original writer credits incoming merchant-bank liquidity and may close
    a noncash receipt-followup responsibility. It does not prove a Customer AR
    or courier-cash credit. The seal does not distinguish a later receipt from
    the same first bank payment already attested by bank-processing approval.
    Never turn that missing monetary identity into another native PE.
    """
    result = describe_manual_receipt(row, owner_id=owner_id)
    if result["status"] == "diagnostic":
        return result
    return {"status": "diagnostic", "source_record_id": result["document"]["source_record_id"],
            "code": "transfer_identity_unproven"}
