"""Draft-only recorded-entry scope of the existing Mezan financial snapshot.

This sidecar contains NO source reader, monitoring dependency or new posting
gate. It is NOT yet used by the live report route. Its only input is the
already validated output of operational_balance_service.report(saved_state).
All totals therefore describe *recorded* money; no assertion is made about
all eligible orders, supplier invoices or delivery events outside that ledger.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from decimal import Decimal
import re

MONEY = re.compile(r"-?(?:0|[1-9]\d*)\.\d{2}\Z")
CURRENCY = re.compile(r"[A-Z]{3}\Z")
INTEGRITY_FAILURES = frozenset({
    "operational_audit_archive_invalid",
    "operational_financial_snapshot_invalid",
    "operational_capacity_requires_archive",
    "operational_balance_internal_integrity_invalid",
})
MAX_PARTIES = 5000


def _amount(value):
    if not isinstance(value, str) or not MONEY.fullmatch(value):
        raise ValueError("recorded monetary field is unavailable or invalid")
    return Decimal(value)


def _instant(value):
    if not isinstance(value, str):
        raise ValueError("recorded balance snapshot missing as_of")
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.utcoffset() is None:
            raise ValueError("snapshot time missing timezone")
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("recorded balance snapshot time invalid") from exc
    return value


def _numeric(row, key):
    if key in row:
        return _amount(row[key])
    raise ValueError("recorded monetary field missing")


def _recorded_known(row, key):
    # The report already distinguishes certified recorded amounts from
    # uncertain external-source totals. Never turn a known None into 0.
    known = "known_" + key
    return _numeric(row, known if known in row else key)


def _no_integrity_failure(projection):
    issues = projection.get("issues", [])
    if not isinstance(issues, list) or len(issues) > 20000:
        raise ValueError("recorded balance issue manifest invalid")
    for issue in issues:
        if not isinstance(issue, dict):
            raise ValueError("recorded balance issue entry invalid")
        code = issue.get("code")
        if not isinstance(code, str):
            raise ValueError("recorded balance issue code invalid")
        if code in INTEGRITY_FAILURES or any(key in code for key in (
            "_archive_invalid", "_snapshot_invalid", "_capacity_requires_archive",
            "_ledger_integrity", "_financial_integrity", "_corrupt",
        )):
            raise ValueError("recorded balance snapshot integrity requires review")


def recorded_scope_projection(saved_report):
    """Compute only already-recognized bank, cash, debt, prepaid and custody.

    Do not pass an unvalidated Mongo document. The caller MUST use the
    existing authenticated/snapshot-verified report reader. No writes or
    source-enumeration checks are performed by this function.
    """
    if (not isinstance(saved_report, dict)
            or saved_report.get("status") != "active"
            or not isinstance(saved_report.get("parties"), list)
            or len(saved_report["parties"]) > MAX_PARTIES):
        raise ValueError("recorded scope requires active validated financial report")
    observed = _instant(saved_report.get("as_of"))
    _no_integrity_failure(saved_report)
    accum = defaultdict(lambda: {
        "bank_cash": Decimal("0.00"),
        "recorded_receivable": Decimal("0.00"),
        "recorded_payable": Decimal("0.00"),
        "ad_prepaid": Decimal("0.00"),
        "employee_custody": Decimal("0.00"),
        "parties": 0,
    })
    identities = set()
    for row in saved_report["parties"]:
        if not isinstance(row, dict):
            raise ValueError("recorded balance party invalid")
        kind, identity, currency = (
            row.get("party_type"), row.get("party_id"), row.get("currency"))
        if (not isinstance(kind, str) or not kind
                or not isinstance(identity, str) or not identity
                or not isinstance(currency, str) or not CURRENCY.fullmatch(currency)):
            raise ValueError("recorded balance party identity invalid")
        key = kind, identity, currency
        if key in identities:
            raise ValueError("recorded balance party duplicated")
        identities.add(key)
        bucket = accum[currency]
        bucket["parties"] += 1
        # Examine every stored party's effective numeric fields. No entry,
        # source fee or transaction is inferred from merchant source totals.
        if kind in {"bank", "cash"}:
            bucket["bank_cash"] += _numeric(row, "actual")
        elif kind == "employee_custody":
            bucket["employee_custody"] += _numeric(row, "custody_remaining")
        elif kind == "ad_account":
            # Advertising prepaid balance is an asset shown separately,
            # but the existing financial-position debt rows DO include
            # confirmed payable financing/credit of the ad account.
            bucket["ad_prepaid"] += _numeric(row, "ad_wallet_balance")
            bucket["recorded_payable"] += _recorded_known(row, "outstanding_payable")
        else:
            bucket["recorded_receivable"] += _recorded_known(row, "outstanding_receivable")
            bucket["recorded_payable"] += _recorded_known(row, "outstanding_payable")

    result = {}
    for currency, metrics in sorted(accum.items()):
        cash = metrics["bank_cash"]
        receivable = metrics["recorded_receivable"]
        payable = metrics["recorded_payable"]
        result[currency] = {
            "recorded_cash": f"{cash:.2f}",
            "recorded_receivable": f"{receivable:.2f}",
            "recorded_payable": f"{payable:.2f}",
            "recorded_monetary_position": f"{cash + receivable - payable:.2f}",
            "prepaid_ad_credit": f"{metrics['ad_prepaid']:.2f}",
            "employee_custody": f"{metrics['employee_custody']:.2f}",
            "recorded_party_count": metrics["parties"],
            "recorded_scope_processed_percent": 100,
        }
    return {
        "schema": "operational-recorded-scope-v1",
        "authority": "saved_operational_report_only",
        "as_of": observed,
        "scope": "recorded_entries_received_only",
        "external_source_inventory_checked": False,
        "source_discovery_complete": None,
        "monitoring_reads": 0,
        "financial_posting_performed": False,
        "recorded_scope_complete": True,
        "currencies": result,
    }
