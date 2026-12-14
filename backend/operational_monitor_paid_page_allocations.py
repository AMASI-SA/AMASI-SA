"""Read-only provider payout reconciliation. Never apportion a pooled fee."""
from collections import Counter, defaultdict, deque
from decimal import Decimal

from operational_balance_engine import allocation_totals
from operational_balance_store import digest
from operational_monitor_native_salla_gaps import _id
from operational_monitor_paid_effect_overlaps import MAX_SAVED_ROWS, MAX_NESTED_ROWS, paid_page_overlap
from operational_monitor_paid_page_receipts import saved_receipt_keys
from operational_order_payment_events import REGISTRY
from operational_payment_evidence import _amount, _instant

# Cap both the number of related claims and the repeated per-order saved
# overlap scans. Oversized groups go to review, never to prefix matching.
MAX_CLAIMS = 256
MAX_INSPECTIONS = 4_000_000


def bank_reference(value):
    """Match the original bank parser's whitespace/case normalization."""
    if not isinstance(value, str) or len(value) > 256:
        raise ValueError("unverified bank reference")
    return " ".join(value.split()).upper()


def _linked(rows, parent):
    """Collect every payout touching an order in the same allocation group."""
    if not isinstance(rows, list) or len(rows) > MAX_SAVED_ROWS:
        raise ValueError("unbounded payout inventory")
    ids, refs, reversals = Counter(), Counter(), set()
    by_claim = defaultdict(list)
    budget = MAX_NESTED_ROWS
    for index, row in enumerate(rows):
        lines = row.get("allocations", [])
        if not isinstance(lines, list) or len(lines) > budget:
            raise ValueError("unbounded allocation lines")
        budget -= len(lines)
        ids[row.get("id")] += 1
        if row.get("reverse_of"):
            reversals.add(row["reverse_of"])
        if row.get("bank_id") and row.get("reference"):
            refs[row["bank_id"], bank_reference(row["reference"])] += 1
        for line in lines:
            by_claim[line["obligation_id"]].append(index)

    queue = deque([parent])
    reached, indexes = {parent}, set()
    while queue:
        for index in by_claim.get(queue.popleft(), ()):
            if index in indexes:
                continue
            row = rows[index]
            ident = row["id"]
            if (ids[ident] != 1 or ident in reversals or row.get("reverse_of")
                    or refs[row["bank_id"], bank_reference(row["reference"])] != 1):
                raise ValueError("duplicated or reversed provider movement")
            indexes.add(index)
            for line in row["allocations"]:
                key = line["obligation_id"]
                if key not in reached:
                    reached.add(key)
                    if len(reached) > MAX_CLAIMS:
                        raise ValueError("allocation group needs a separate review")
                    queue.append(key)
    return reached, indexes, MAX_NESTED_ROWS - budget


def _claims(view, parent, party, sealed, related, lines):
    engine = view["engine"]
    checks = lines + sum(len(engine[k]) for k in ("facts", "obligations", "provider_reports"))
    checks += sum(len(view[k]) for k in (
        "movements", "customer_returns", "customer_exchanges", "customer_collections"))
    if len(related) > 1 and checks * len(related) > MAX_INSPECTIONS:
        raise ValueError("allocation overlap scope exceeded")
    orders, numbers = {}, set()
    for key in related:
        oid = key.removeprefix("provider:")
        claim = engine["obligations"][key]
        number = claim["order_number"]
        if (key != "provider:" + oid or not oid or _id(oid) != oid or not number
                or _id(number) != number or number in numbers):
            raise ValueError("ambiguous pooled claim")
        numbers.add(number)
        orders[key] = (oid, number)
        if key == parent:
            continue  # The caller verified this page against the original Salla detail.
        checked = saved_receipt_keys(view, oid, number, party, sealed)
        reference = engine["facts"]["provider_order_balance:" + oid].get("transaction_reference")
        if (any(k == key or k.startswith(key + ":") for k in engine["provider_reports"])
                or paid_page_overlap(view, oid, number, reference, checked)[0]):
            raise ValueError("competing evidence for a pooled order")
    return orders


def _terms(row, owner, party, orders, sealed):
    lines = row["allocations"]
    at = _instant(row["occurred_at"])
    if (row["party_type"] != "provider" or row["party_id"] != party
            or row["currency"] != "SAR" or row["direction"] != "incoming" or at > sealed
            or row["kind"] not in ("settlement", "collection") or row.get("settlement_scope") == "account"
            or row["bank_kind"] != "bank" or row.get("owner_id", owner) != owner
            or row.get("bank_currency") not in (None, "SAR")
            or (row.get("bank_arrival_confirmed") is not None and row["bank_arrival_confirmed"] is not True)
            or row.get("status") not in (None, "confirmed", "posted", "completed")
            or any(row.get(k) for k in ("cancelled", "cancelled_at", "reversed", "reversed_at", "voided"))
            or any(not isinstance(row[k], str) or not row[k].strip()
                   for k in ("actor_id", "request_id", "bank_id", "reference"))
            or row["request_id"].startswith("order-bank:")
            or row["id"] != digest(["movement", row["actor_id"], row["request_id"]])):
        raise ValueError("ambiguous settlement identity")
    shares = {line["obligation_id"]: _amount(line["amount"], "SAR") for line in lines}
    if len(shares) != len(lines) or any(value <= 0 for value in shares.values()):
        raise ValueError("allocation must identify distinct positive shares")
    oid, number = orders[lines[0]["obligation_id"]]
    for field, expected in (("order_id", oid), ("order_number", number), ("original_order_number", number)):
        if row.get(field) is not None and (len(shares) != 1 or str(row[field]) != expected):
            raise ValueError("movement order metadata conflicts with allocation")
    net, fee = _amount(row["amount"], "SAR"), _amount(row["actual_fee_amount"], "SAR")
    if net <= 0 or net + fee != sum(shares.values()) or (fee and row["kind"] != "settlement"):
        raise ValueError("settlement net plus actual fee must cover the entire allocation")
    return at, shares, net, fee


def checked_allocations(view, oid, number, party, sealed):
    """Return a target-only amount after all linked receipts and movements agree."""
    parent = "provider:" + oid
    rows, engine = view["movements"], view["engine"]
    related, indexes, lines = _linked(rows, parent)
    if not indexes:
        return view, None
    remaining = {**view, "movements": [row for i, row in enumerate(rows) if i not in indexes]}
    orders = _claims(remaining, parent, party, sealed, related, lines)
    if orders[parent] != (oid, number):
        raise ValueError("settlement target changed")
    facts = engine["facts"]
    receipts = {key: deque(facts[event] for event in facts[REGISTRY + identity]["entries"])
                for key, (identity, _) in orders.items()}
    available = defaultdict(Decimal)
    checked = sorted((rows[i] for i in indexes), key=lambda row: _instant(row["occurred_at"]))
    pooled = 0
    net = fees = Decimal(0)
    for row in checked:
        at, shares, amount, fee = _terms(row, view["owner_id"], party, orders, sealed)
        for key, value in shares.items():
            history = receipts[key]
            while history and _instant(history[0]["recorded_at"]) <= at:
                available[key] += _amount(history.popleft()["amount"], "SAR")
            if value > available[key]:
                raise ValueError("settlement exceeds the receipts available at posting")
            available[key] -= value
        if parent in shares:
            if len(shares) > 1:
                pooled += 1
            else:
                net += amount
                fees += fee
    totals = allocation_totals({"movements": checked})
    if any(totals[key] > _amount(engine["obligations"][key]["confirmed"], "SAR") for key in related):
        raise ValueError("unverified allocation totals")
    allocated = totals[parent]
    confirmed = _amount(engine["obligations"][parent]["confirmed"], "SAR")
    # A whole bank payout/fee cannot be repeated on every order. Even a
    # mixture of pooled and direct legs has no exact per-order net total.
    return remaining, {
        "currency": "SAR", "allocated": format(allocated, ".2f"),
        "bank_net": None if pooled else format(net, ".2f"),
        "actual_fee": None if pooled else format(fees, ".2f"),
        **({"pooled_movements": pooled} if pooled else {}),
        "allocation_scope": "full" if allocated == confirmed else "partial",
        "bank_statement_verified": False,
    }
