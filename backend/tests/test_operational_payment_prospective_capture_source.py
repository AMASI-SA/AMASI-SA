"""Exercise the real native proof and planner through one claimed event.

Only DB reads and authenticated transport are substituted; no Salla service
or real money is called by this suite. Existing canonical reducer is real.
"""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta
from hashlib import sha256
import json
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch

from operational_payment_direct_provider import InitialCaptureHold
from operational_payment_prospective_capture_source import (
    INBOX, acquire_claimed_capture, preview_acquired_capture,
)
from test_operational_payment_prospective_capture_plan import fixture


class Cursor:
    def __init__(self, rows):
        self.rows = rows
    def limit(self, n):
        self.rows = self.rows[:n]
        return self
    async def to_list(self, n):
        return deepcopy(self.rows[:n])


def get_value(row, path):
    for key in path.split("."):
        row = row.get(key) if isinstance(row, dict) else None
    return row


def matches(row, query):
    for key, expected in query.items():
        actual = get_value(row, key)
        if isinstance(expected, dict) and "$in" in expected:
            if actual not in expected["$in"]:
                return False
        elif actual != expected:
            return False
    return True


class Collection:
    def __init__(self, rows):
        self.rows = rows
    def find(self, query, projection=None, **kwargs):
        return Cursor([r for r in self.rows if matches(r, query)])
    async def find_one(self, query, projection=None, **kwargs):
        found = await self.find(query, projection, **kwargs).to_list(1)
        return found[0] if found else None


def sources():
    s, args = fixture()
    canonical = args["source"]
    canonical["_id"] = "canonical"
    now = datetime.fromisoformat(args["as_of"])
    event = {"event": "order.created", "merchant": "100",
             "data": deepcopy(canonical["raw_by_source"]["salla_direct"])}
    item = {"_id": sha256(json.dumps(event, sort_keys=True, default=str).encode()).hexdigest(),
            "user_id": "merchant1", "merchant_id": "100", "order_number": "301556476",
            "state": "pending", "claim": "claim1", "created_at": now - timedelta(minutes=9),
            "lease_until": now + timedelta(seconds=30), "event": event}
    db = {
        INBOX: Collection([deepcopy(item)]),
        "salla_integrations": Collection([{"_id": "binding", "user_id": "merchant1", "store_id": 100, "status": "connected"}]),
        "unified_orders": Collection([canonical]),
        "mz2_provider_fee_policies_v2": Collection(args["fee_documents"]),
    }
    row = {"id":"salla-txn-1", "references":{"order_id":580626783, "transaction":"t-transaction-01"},
           "payment_method":{"slug":"tamara_installment"}, "status":{"slug":"paid"},
           "total":{"amount":"173.99","currency":"SAR"},
           "paid_at":"2026-11-24T02:51:00+03:00"}
    return s, args, db, item, row, now


class ClaimedCaptureTests(unittest.TestCase):
    def setUp(self):
        checkpoint = types.ModuleType("operational_demand_refresh")
        checkpoint.calculation_checkpoint = lambda: None
        package = types.ModuleType("salla_integration")
        package.__path__ = []
        transport = types.ModuleType("salla_integration.courier_delivery_sync")
        self.pages = AsyncMock()
        transport._complete_pages = self.pages
        self.modules = patch.dict(sys.modules, {
            "operational_demand_refresh":checkpoint, "salla_integration":package,
            "salla_integration.courier_delivery_sync":transport})
        self.modules.start()
        self.addCleanup(self.modules.stop)

    def test_new_paid_order_recovers_original_date_from_one_native_read_and_plans_once(self):
        s, args, db, item, row, now = sources()
        before = deepcopy(s)
        self.pages.return_value = [row]
        proof = asyncio.run(acquire_claimed_capture(db, item, cutoff=args["cutoff"], clock=lambda:now))
        self.pages.assert_awaited_once_with(db, "merchant1", "/transactions",
                                            {"order_id":"580626783"}, max_pages=3)
        candidate, result = asyncio.run(preview_acquired_capture(db, item, proof, s, clock=lambda:now))
        self.assertFalse(result["posting_permitted"])
        self.assertEqual(result["effect"]["status"], "posted")
        self.assertEqual(candidate["engine"]["obligations"]["provider:580626783"]["confirmed"], "173.99")
        self.assertEqual(candidate["engine"]["as_of"], s["engine"]["as_of"])
        self.assertEqual(s, before)
        self.assertEqual(db[INBOX].rows[0], item)

    def test_bad_claim_or_source_never_requests_native_payment(self):
        for case in ("lease_expired", "old_event", "digest_changed", "owner_duplicate",
                     "order_duplicate", "not_paid", "cancelled", "stale_version", "native_pending"):
            with self.subTest(case=case):
                self.pages.reset_mock()
                s, args, db, item, row, now = sources()
                if case == "lease_expired":
                    item["lease_until"] = now
                elif case == "old_event":
                    args["cutoff"] = "2026-11-24T02:52:00+03:00"
                elif case == "digest_changed":
                    item["event"]["data"]["reference_id"] = "other"
                elif case == "owner_duplicate":
                    db["salla_integrations"].rows.append({"_id":"other","user_id":"merchant1","store_id":101})
                elif case == "order_duplicate":
                    duplicate = deepcopy(db["unified_orders"].rows[0])
                    duplicate["_id"] = "duplicate"
                    duplicate["order_number"] = "999"
                    db["unified_orders"].rows.append(duplicate)
                elif case == "not_paid":
                    raw = db["unified_orders"].rows[0]["raw_by_source"]["salla_direct"]
                    raw["payment_actions"]["remaining_action"]["paid_amount"]["amount"] = 0
                elif case == "cancelled":
                    db["unified_orders"].rows[0]["g47_salla_snapshot"]["cancelled"] = True
                elif case == "stale_version":
                    db["unified_orders"].rows[0]["last_salla_direct_status_source_updated_at"] = "2026-11-24T02:58:00+03:00"
                elif case == "native_pending":
                    db["unified_orders"].rows[0]["salla_provider_capture_pending"] = "acquiring"
                with self.assertRaises(InitialCaptureHold):
                    asyncio.run(acquire_claimed_capture(db, item, cutoff=args["cutoff"], clock=lambda:now))
                self.pages.assert_not_awaited()

    def test_unbound_or_undated_provider_proof_never_plans(self):
        for case in ("unbound", "wrong_order", "no_paid_at", "wrong_amount", "wrong_currency",
                     "refund", "multiple"):
            with self.subTest(case=case):
                s, args, db, item, row, now = sources()
                if case == "unbound":
                    row["references"].pop("order_id")
                elif case == "wrong_order":
                    row["references"]["order_id"] = 17
                elif case == "no_paid_at":
                    row.pop("paid_at")
                    row["created_at"] = "2026-11-24T02:51:00+03:00"
                elif case == "wrong_amount":
                    row["total"]["amount"] = "100.00"
                elif case == "wrong_currency":
                    row["total"]["currency"] = "USD"
                elif case == "refund":
                    row["operation"] = "refund"
                self.pages.return_value = [row, deepcopy(row)] if case == "multiple" else [row]
                with self.assertRaises(InitialCaptureHold):
                    asyncio.run(acquire_claimed_capture(db, item, cutoff=args["cutoff"], clock=lambda:now))

    def test_claim_or_source_change_during_io_fails_closed(self):
        for case in ("claim", "source", "binding"):
            with self.subTest(case=case):
                s, args, db, item, row, now = sources()
                async def changed(*a, **kw):
                    if case == "claim":
                        db[INBOX].rows[0]["claim"] = "new_claim"
                    elif case == "source":
                        db["unified_orders"].rows[0]["g47_salla_snapshot"]["revision"] += 1
                    else:
                        db["salla_integrations"].rows[0]["store_id"] = 101
                    return [row]
                self.pages.side_effect = changed
                with self.assertRaises(InitialCaptureHold):
                    asyncio.run(acquire_claimed_capture(db, item, cutoff=args["cutoff"], clock=lambda:now))
                self.pages.side_effect = None

    def test_fee_authority_change_defers_fee_forecast_without_blocking_principal(self):
        s, args, db, item, row, now = sources()
        self.pages.return_value = [row]
        proof = asyncio.run(acquire_claimed_capture(db, item, cutoff=args["cutoff"], clock=lambda:now))
        db["mz2_provider_fee_policies_v2"].rows[0]["policies"][0]["percentage"] = "20"
        before = deepcopy(s)
        candidate, outcome = asyncio.run(preview_acquired_capture(db, item, proof, s, clock=lambda:now))
        self.assertEqual(outcome["effect"]["status"], "posted")
        key = "provider:580626783"
        self.assertEqual(candidate["engine"]["obligations"][key]["confirmed"], "173.99")
        self.assertFalse(candidate["engine"]["obligations"][key]["fee_estimate_complete"])
        self.assertNotIn(key, candidate["engine"]["provider_reports"])
        self.assertEqual(s,before)


if __name__ == "__main__":
    unittest.main()
