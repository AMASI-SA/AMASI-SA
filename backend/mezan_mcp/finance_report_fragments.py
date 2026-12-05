"""Private, bounded preparatory fragments for the canonical financial report.

This is NOT a balance or an alternative financial ledger. The native report
needs all allocated amounts and debt reversal identities before evaluating
obligations. Derive that input from the original movement rows at their
verified archive boundary, not from a lossy public export or raw copies of
the archive. Persist only tenant aliases and exact numeric partial totals.
The canonical final report and its coverage remain the authority.
"""
from decimal import Decimal, localcontext, Inexact, Rounded, InvalidOperation
import json
import re

from operational_financial_activity_runtime import preparation_checkpoint
from .finance_projection import alias, numeric

MAX_ALLOCATIONS = 10000
MAX_BYTES = 512 * 1024
REF = re.compile(r"ref_[a-f0-9]{64}")
DEBT_TYPES = frozenset({"employee", "supplier", "external_person"})


class UnsupportedFragment(Exception):
    pass


def require(condition):
    if not condition:
        raise UnsupportedFragment


def identity(owner, value):
    require(isinstance(value, str) and 0 < len(value) <= 512)
    return alias(owner, value)


def exact_amount(value):
    # Both report's Decimal(value) and native engine money(value) must agree.
    # Do not silently round floats or unusual stored representations.
    require(type(value) in {str, int})
    safe = numeric(value)
    require(safe is not None)
    result = Decimal(safe)
    require(result.is_finite() and result >= 0)
    return result


def build(owner, rows, offset):
    from operational_balance_engine import allocation_totals

    try:
        require(type(offset) is int and offset >= 0 and len(rows) <= 25)
        totals, reversed_refs = {}, set()
        allocation_count = 0
        native_rows = []
        # Nonnegative exact arithmetic; grouping is allowed only if neither
        # decimal addition nor subsequent merging requires rounding.
        with localcontext() as context:
            context.traps[Inexact] = True
            context.traps[Rounded] = True
            for index, (ordinal, movement) in enumerate(rows):
                preparation_checkpoint()
                require(ordinal == str(offset + index) and isinstance(movement, dict))
                allocations = movement.get("allocations", [])
                require(isinstance(allocations, list))
                normalized = []
                for allocation in allocations:
                    preparation_checkpoint()
                    allocation_count += 1
                    require(allocation_count <= MAX_ALLOCATIONS and isinstance(allocation, dict))
                    obligation = allocation.get("obligation_id")
                    ref = identity(owner, obligation)
                    amount = exact_amount(allocation.get("amount"))
                    totals[ref] = totals.get(ref, Decimal(0)) + amount
                    normalized.append({"obligation_id": obligation, "amount": str(amount)})
                native_rows.append({"allocations": normalized})
                if movement.get("reverse_of"):
                    require(isinstance(movement.get("party_type"), str))
                    if movement["party_type"] in DEBT_TYPES:
                        reversed_refs.add(identity(owner, movement.get("id")))
                        reversed_refs.add(identity(owner, movement["reverse_of"]))
            native = allocation_totals({"movements": native_rows})
            require(totals == {identity(owner, k): v for k, v in native.items()})
            result = {"version": 1, "supported": True, "offset": offset, "count": len(rows),
                      "allocation_count": allocation_count,
                      "allocations": [{"obligation_ref": ref, "amount": format(amount, "f")}
                                      for ref, amount in sorted(totals.items())],
                      "reversed_debt_refs": sorted(reversed_refs)}
            require(valid(result, offset, len(rows)))
            return result
    except (UnsupportedFragment, InvalidOperation, Inexact, Rounded, ValueError, TypeError, KeyError):
        # Unsupported input cannot invalidate an otherwise legitimate evidence
        # export, but this fragment can never be used to claim a complete report.
        return {"version": 1, "supported": False, "offset": offset, "count": len(rows),
                "reason": "native_allocation_fragment_unsupported"}


def valid(fragment, offset, count):
    if (not isinstance(fragment, dict) or fragment.get("version") != 1
            or type(fragment.get("supported")) is not bool
            or type(fragment.get("offset")) is not int or fragment["offset"] != offset
            or type(fragment.get("count")) is not int or fragment["count"] != count
            or not 0 <= count <= 25):
        return False
    if not fragment["supported"]:
        return (set(fragment) == {"version", "supported", "offset", "count", "reason"}
                and fragment["reason"] == "native_allocation_fragment_unsupported")
    if (set(fragment) != {"version", "supported", "offset", "count", "allocation_count",
                         "allocations", "reversed_debt_refs"}
            or type(fragment["allocation_count"]) is not int
            or not 0 <= fragment["allocation_count"] <= MAX_ALLOCATIONS
            or not isinstance(fragment["allocations"], list)
            or len(fragment["allocations"]) > fragment["allocation_count"]
            or not isinstance(fragment["reversed_debt_refs"], list)
            or len(fragment["reversed_debt_refs"]) > 2 * count):
        return False
    refs = []
    for row in fragment["allocations"]:
        if (not isinstance(row, dict) or set(row) != {"obligation_ref", "amount"}
                or not isinstance(row["obligation_ref"], str) or not REF.fullmatch(row["obligation_ref"])
                or not isinstance(row["amount"], str) or numeric(row["amount"]) is None
                or row["amount"].startswith("-")):
            return False
        refs.append(row["obligation_ref"])
    reverse = fragment["reversed_debt_refs"]
    return (refs == sorted(set(refs))
            and all(isinstance(x, str) and REF.fullmatch(x) for x in reverse)
            and reverse == sorted(set(reverse))
            and len(json.dumps(fragment, ensure_ascii=True, allow_nan=False).encode()) <= MAX_BYTES)


def reduce_slice(fragments, *, offset=0, previous=None, max_keys=10000):
    """Fold a bounded set of consecutive fragments for a future report stage.

    A caller persists the returned exact cursor and aggregate only in its
    derived checkpoint. No revision/source publication capability here.
    This reducer deliberately refuses excess cardinality or precision rather
    than enlarging the aggregate or claiming completeness.
    """
    require(isinstance(fragments, list) and 1 <= len(fragments) <= 4)
    require(type(max_keys) is int and 0 < max_keys <= 10000)
    if previous is None:
        require(offset == 0)
        totals, reversed_refs, next_offset = {}, set(), 0
    else:
        require(isinstance(previous, dict) and set(previous) == {"next_offset", "totals", "reversed_debt_refs"})
        require(previous["next_offset"] == offset and isinstance(previous["totals"], dict)
                and isinstance(previous["reversed_debt_refs"], list)
                and len(previous["totals"]) <= max_keys and len(previous["reversed_debt_refs"]) <= max_keys)
        totals = {}
        for key, value in previous["totals"].items():
            require(isinstance(key, str) and REF.fullmatch(key) and isinstance(value, str))
            totals[key] = exact_amount(value)
        reversed_refs = set(previous["reversed_debt_refs"])
        require(all(isinstance(x, str) and REF.fullmatch(x) for x in reversed_refs))
        next_offset = offset
    with localcontext() as context:
        context.traps[Inexact] = True
        context.traps[Rounded] = True
        for fragment in fragments:
            preparation_checkpoint()
            require(isinstance(fragment, dict) and valid(fragment, next_offset, fragment.get("count"))
                    and fragment["supported"] and fragment["count"] > 0)
            for row in fragment["allocations"]:
                preparation_checkpoint()
                ref = row["obligation_ref"]
                totals[ref] = totals.get(ref, Decimal(0)) + exact_amount(row["amount"])
                require(len(totals) <= max_keys)
            reversed_refs.update(fragment["reversed_debt_refs"])
            require(len(reversed_refs) <= max_keys)
            next_offset += fragment["count"]
    result = {"next_offset": next_offset, "totals": {k: format(v, "f") for k, v in sorted(totals.items())},
              "reversed_debt_refs": sorted(reversed_refs)}
    require(len(json.dumps(result, ensure_ascii=True).encode()) <= MAX_BYTES)
    return result


class AllocationLookup:
    def __init__(self, owner, totals):
        self.owner = owner
        self.totals = totals

    def get(self, key, default):
        if type(key) is not str:
            return default
        return self.totals.get(alias(self.owner, key), default)


class ReversalLookup:
    def __init__(self, owner, refs):
        self.owner = owner
        self.refs = refs

    def __contains__(self, key):
        return type(key) is str and alias(self.owner, key) in self.refs


def report_inputs(owner, checkpoint, count):
    require(isinstance(checkpoint, dict) and set(checkpoint) == {"next_offset", "totals", "reversed_debt_refs"})
    require(type(checkpoint["next_offset"]) is int and checkpoint["next_offset"] == count)
    amounts, refs = checkpoint["totals"], checkpoint["reversed_debt_refs"]
    require(isinstance(amounts, dict) and len(amounts) <= MAX_ALLOCATIONS)
    require(isinstance(refs, list) and len(refs) <= MAX_ALLOCATIONS)
    require(len(json.dumps(checkpoint, ensure_ascii=True).encode()) <= MAX_BYTES)
    require(all(isinstance(ref, str) and REF.fullmatch(ref) for ref in refs))
    require(refs == sorted(set(refs)))
    totals = {}
    for ref, value in amounts.items():
        preparation_checkpoint()
        require(isinstance(ref, str) and REF.fullmatch(ref) and type(value) is str)
        totals[ref] = exact_amount(value)
    return AllocationLookup(owner, totals), ReversalLookup(owner, set(refs))
