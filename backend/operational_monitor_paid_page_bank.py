"""Optional read-only corroboration of each allocated payout against an imported XLSX.

Called only after the paid-page claim and complete allocation group passed.
A statement proves a row in a saved file, never a live balance or a new posting.
"""
import asyncio
from datetime import date, datetime
from hashlib import sha256
from io import BytesIO
import re
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from openpyxl import load_workbook
from pymongo.errors import PyMongoError

from accounting_daily_movements import MAX_FILE_BYTES
from accounting_financial_identity import find_financial_account
from accounting_module_contract import accounting_owner_id, is_owner, require_accounting_permission
from accounting_receipt_service import digest as receipt_digest
from accounting_settlement_routes import _verified_binding_bank_id
from operational_balance_store import digest
from operational_bank_catalog import bank_identities
from operational_driver_bank_statements import MOVEMENT_PREFIX, parse_original
from operational_driver_bank_store import MOVEMENTS
from operational_driver_review_store import EVENTS
from operational_monitor_paid_page_allocations import bank_reference
from operational_payment_evidence import _amount, _instant

MAX_PAYOUTS = 4
RIYADH = ZoneInfo("Asia/Riyadh")
NATIVE = "mz2_daily_movements"


class _Review(ValueError):
    pass


def _require(condition, code="statement_conflict"):
    if not condition:
        raise _Review(code)


async def _one(collection, query, *, optional=False, projection=None):
    rows = await collection.find(query, projection, max_time_ms=1500).limit(2).to_list(2)
    if not rows and optional:
        return None
    _require(len(rows) == 1, "statement_ambiguous" if rows else "statement_evidence_missing")
    return rows[0]


async def _authorized(db, owner):
    user = await _one(db.users, {"id": owner}, optional=True,
                      projection={"id": 1, "role": 1, "is_active": 1, "accounting_permissions": 1})
    if (not user or user.get("is_active") is not True or not is_owner(user)
            or accounting_owner_id(user) != owner):
        raise PermissionError
    require_accounting_permission(user, "accounting.movements.view")
    require_accounting_permission(user, "accounting.settlements.view")


def _exact_day(value, parsed):
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value.isoformat() == parsed
    day = date.fromisoformat(parsed)
    text = str(value).strip()
    if text in (parsed, day.strftime("%Y/%m/%d")):
        return True
    # A day-first string with two different plausible month numbers does
    # not independently establish the payout day. No date-prefix slicing.
    return ((day.day > 12 or day.day == day.month)
            and text in (day.strftime("%d/%m/%Y"), day.strftime("%d-%m-%Y")))


def _parse(content):
    # Reuse the production archive limits, parser, and currency checks. For
    # independent proof require explicit SAR, one amount layout and an exact
    # reference in the original. The importer also accepts less specific files.
    parsed = parse_original(content)
    mapping = parsed["mapping"]
    _require("reference" in mapping and "provider" in mapping
             and not ("amount" in mapping and ("debit" in mapping or "credit" in mapping)))
    book = load_workbook(BytesIO(content), read_only=True, data_only=False, keep_links=False)
    try:
        sheet = book.active
        rows = sheet.iter_rows(min_row=parsed["header_row"], values_only=True)
        headers = next(rows)
        currencies = [i for i, value in enumerate(headers) if str(value).strip().casefold() in
                      ("currency", "currency code", "العملة", "رمز العملة")]
        _require(len(currencies) == 1)
        facts = {row["row_no"]: row for row in parsed["rows"]}
        refs = set()
        for index, cells in enumerate(rows, start=parsed["header_row"] + 1):
            if index not in facts:
                continue
            ref = facts[index]["reference"]
            if not ref:
                continue
            _require(ref not in refs)
            refs.add(ref)
            _require(str(cells[currencies[0]]).strip().upper() == "SAR")
            _require(not any(str(cells[i]).startswith("=") for i in mapping.values()))
            # Avoid silently turning a decimal comma into a different amount
            # or losing leading zeroes from a numeric reference.
            _require(isinstance(cells[mapping["reference"]], str))
            _require(_exact_day(cells[mapping["date"]], facts[index]["date"]), "statement_date_ambiguous")
            for field in ("amount", "credit", "debit"):
                if field in mapping:
                    value = cells[mapping[field]]
                    if isinstance(value, str) and value.strip():
                        _require(re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]{1,2})?", value.strip()))
        _require(len(refs) == sum(bool(r["reference"]) for r in parsed["rows"]))
        return parsed
    finally:
        book.close()


async def _original(db, owner, bank, row, cache):
    fid = row["file_id"]
    _require(isinstance(fid, str) and fid.strip() and type(row["row_no"]) is int)
    file = await _one(db.mz2_daily_movement_files, {"user_id": owner, "id": fid})
    blob = await _one(db.accounting_source_files, {"user_id": owner, "file_id": fid})
    data = blob["content"]
    _require(isinstance(data, bytes) and 0 < len(data) <= MAX_FILE_BYTES and len(data) == blob["size"])
    hashed = sha256(data).hexdigest()
    _require(blob["_id"] == sha256((owner + ":" + fid).encode()).hexdigest()
             and blob["user_id"] == file["user_id"] == owner and blob["file_id"] == file["id"] == fid
             and hashed == blob["sha256"] == file["file_hash"] == row["file_hash"]
             and file["_id"] == digest([owner, bank, hashed]) and file["bank_account_id"] == bank
             and file["source"] == "mz2_bank_statement" and file["uploaded_at"] == row["created_at"]
             and file["error_count"] == 0 and file["errors"] == [])
    # Cache only the parsed content, per invocation. Re-read bytes on recheck.
    if hashed not in cache:
        _require(len(cache) < MAX_PAYOUTS, "statement_scope_exceeded")
        cache[hashed] = await asyncio.to_thread(_parse, data)
    parsed = cache[hashed]
    _require(file["header_row"] == parsed["header_row"] and file["mapping"] == parsed["mapping"]
             and file["row_count"] == len(parsed["rows"]))
    matches = [r for r in parsed["rows"] if r["reference"] == row["reference"]]
    _require(len(matches) == 1)
    fact = matches[0]
    _require(all(fact[k] == row[k] for k in (
        "row_no", "direction", "amount", "reference", "description", "explicit_provider"))
        and fact["date"] == row["movement_date"]
        and fact["suggested_provider"] in (None, row["explicit_provider"]))
    return digest(file)


async def _receipt(db, owner, row, binding):
    """A linked waiting receipt is the SAME evidence. Reject any other use."""
    bank, ref = row["bank_account_id"], row["reference"]
    identity = receipt_digest([owner, bank, "reference", ref])
    choices = [{"_id": identity}, {"bank_account_id": bank, "bank_reference": ref},
               {"source_daily_movement_id": row["id"]}]
    if row.get("receipt_id"):
        choices.append({"id": row["receipt_id"]})
    receipt = await _one(db.mz2_bank_receipts, {"user_id": owner, "$or": choices}, optional=True)
    if row["status"] == "unclassified":
        _require(not row.get("receipt_id") and not row.get("confirmed_provider") and receipt is None)
        return None
    _require(row["status"] == "provider_receipt_created" and binding and receipt
             and row["confirmed_provider"] == row["explicit_provider"]
             and receipt["_id"] == identity and receipt["id"] == row["receipt_id"] and receipt["id"]
             and receipt["user_id"] == owner and receipt["status"] == "waiting_statement"
             and receipt["source"] == "bank_statement_import" and receipt["source_daily_movement_id"] == row["id"]
             and receipt["source_file_id"] == row["file_id"] and receipt["source_file_hash"] == row["file_hash"]
             and receipt["source_row_no"] == row["row_no"] and receipt["bank_reference"] == ref
             and receipt["currency"] == "SAR" and not receipt["ledger_txn_group_id"] and not receipt["settlement_id"])
    message = (row["description"] or "Bank statement movement") + " | reference: " + ref
    expected = dict(provider=row["explicit_provider"], amount=row["amount"], bank_message=message,
                    received_on=row["movement_date"], bank_account_id=bank)
    _require(receipt["fingerprint"] == receipt_digest(expected)
             and all(receipt[k] == v for k, v in expected.items()))
    return digest(receipt)


async def _exclude_other_uses(db, owner, bank, ref, row, key):
    claim = [owner, "operational-driver-review-claim"]
    ids = [digest(claim + ["reference", [NATIVE, row["id"]]]),
           digest(claim + ["bank_reference", digest([owner, bank, "bank_reference", ref])])]
    for collection, query in (
        (MOVEMENTS, {"$or": [{"_id": MOVEMENT_PREFIX + key}, {"bank_account_id": bank, "reference": ref}]}),
        (EVENTS, {"_id": {"$in": ids}}),
        ("mz2_shipping_native_events_v2", {"destination.source_namespace": NATIVE,
                                          "destination.source_record_id": row["id"]}),
        (NATIVE, {"_id": {"$ne": key}, "$or": [{"id": row["id"]},
                  {"file_id": row["file_id"], "row_no": row["row_no"]}]}),
    ):
        _require(not await db[collection].find_one({"user_id": owner, **query}, {"_id": 1}, max_time_ms=1500),
                 "statement_ambiguous")


async def _verify(db, owner, start, payout, cache):
    bank, ref, party = payout["bank_id"], bank_reference(payout["reference"]), payout["party_id"]
    _require(ref and party in ("salla", "tabby", "tamara", "emkan"))
    at = _instant(payout["occurred_at"]).astimezone(RIYADH).date()
    day = date.fromisoformat(payout["business_date"]) if payout.get("business_date") is not None else at
    _require(start <= day <= at)
    account = await find_financial_account(db, owner, bank, account_types=("bank",), currency="SAR")
    catalog = await bank_identities(db, owner, selected_ids={bank})
    _require(account and account["id"] == bank and account["user_id"] == owner
             and len(catalog) == 1 and catalog[0]["id"] == bank and catalog[0]["currency"] == "SAR")
    binding = await _one(db.accounting_provider_bank_bindings_v2, {"user_id": owner, "provider": party},
                         optional=True)
    if binding:
        _require(binding["bank_account_id"] == bank and await _verified_binding_bank_id(db, owner, party) == bank)
    key = digest([owner, bank, "reference", ref])
    row = await _one(db[NATIVE], {"user_id": owner, "$or": [
        {"_id": key}, {"bank_account_id": bank, "reference": ref}]})
    _require(row["_id"] == key and isinstance(row["id"], str) and row["id"].strip()
             and row["user_id"] == owner and row["bank_account_id"] == bank and row["reference"] == ref
             and row["source"] == "bank_statement_import" and row["direction"] == "in" and row["currency"] == "SAR"
             and row["movement_date"] == day.isoformat() and row["explicit_provider"] == party
             and row.get("suggested_provider") in (None, party)
             and row["amount"] == format(_amount(payout["amount"], "SAR"), ".2f")
             and not any(row.get(k) for k in ("accounting_event_id", "operational_event_id",
                                                "operational_consumed_at", "reversed", "voided")))
    await _exclude_other_uses(db, owner, bank, ref, row, key)
    receipt = await _receipt(db, owner, row, binding)
    file = await _original(db, owner, bank, row, cache)
    return digest([payout["id"], account, binding, row, receipt, file])


def _review(reason, status="needs_review"):
    return {"status": status, "reason_code": reason, "scope": "imported_payout_net", "verified_movements": None}


async def bank_evidence(db, owner, snapshot, oid, cache):
    """Return a public verdict and private recheck tokens only to the probe."""
    try:
        await _authorized(db, owner)
        _require(snapshot["owner_id"] == owner)
        start = _instant(snapshot["started_at"]).astimezone(RIYADH).date()
        rows = [row for row in snapshot["movements"] if any(
            line["obligation_id"] == "provider:" + oid for line in row.get("allocations", []))]
        _require(0 < len(rows) <= MAX_PAYOUTS, "statement_scope_exceeded")
        tokens = [await _verify(db, owner, start, row, cache) for row in rows]
        await _authorized(db, owner)
        return {"status": "matched", "scope": "imported_payout_net", "verified_movements": len(rows)}, tokens
    except _Review as error:
        return _review(str(error)), None
    except (PermissionError, PyMongoError):
        return _review("statement_unavailable", "source_unavailable"), None
    except (HTTPException, KeyError, IndexError, TypeError, AttributeError, ValueError, ArithmeticError, StopIteration):
        return _review("statement_unverified"), None
