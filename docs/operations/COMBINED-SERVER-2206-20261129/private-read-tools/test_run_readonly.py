"""Synthetic-only boundary tests. Never create a network Mongo client."""
import asyncio
from copy import deepcopy
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest

HERE = Path(__file__).parent
spec = importlib.util.spec_from_file_location("private_readonly_harness", HERE / "run_readonly.py")
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)


class Cursor:
    def __init__(self, rows, calls):
        self.rows, self.calls, self.offset = rows, calls, 0
    def sort(self, *args):
        self.calls.append(("sort", args))
        self.rows = sorted(self.rows, key=lambda row: row["value"], reverse=len(args) > 1 and args[1] == -1)
        return self
    def limit(self, count):
        self.calls.append(("limit", count))
        if count:
            self.rows = self.rows[:count]
        return self
    def skip(self, count):
        self.calls.append(("skip", count))
        self.rows = self.rows[count:]
        return self
    def batch_size(self, count):
        self.calls.append(("batch_size", count))
        return self
    def max_time_ms(self, count):
        self.calls.append(("max_time_ms", count))
        return self
    async def to_list(self, length=None):
        end = len(self.rows) if length is None else self.offset + length
        result, self.offset = deepcopy(self.rows[self.offset:end]), end
        return result
    def __aiter__(self):
        return self
    async def __anext__(self):
        if self.offset >= len(self.rows):
            raise StopAsyncIteration
        result = deepcopy(self.rows[self.offset])
        self.offset += 1
        return result
    async def close(self):
        self.calls.append(("close",))


class Collection:
    def __init__(self, rows):
        self.rows, self.calls = rows, []
    def find(self, *args, **kwargs):
        self.calls.append(("find", deepcopy(args), kwargs))
        return Cursor(deepcopy(self.rows), self.calls)
    async def find_one(self, *args, **kwargs):
        self.calls.append(("find_one", deepcopy(args), kwargs))
        return deepcopy(self.rows[0]) if self.rows else None
    async def count_documents(self, *args, **kwargs):
        self.calls.append(("count_documents", deepcopy(args), kwargs))
        return len(self.rows)
    async def distinct(self, key, *args, **kwargs):
        self.calls.append(("distinct", key, deepcopy(args), kwargs))
        return list({row[key] for row in self.rows})
    def aggregate(self, *args, **kwargs):
        self.calls.append(("aggregate", deepcopy(args), kwargs))
        return Cursor(deepcopy(self.rows), self.calls)


class Database:
    def __init__(self, rows=None):
        self.collection, self.commands = Collection(rows or []), []
    def __getitem__(self, name):
        return self.collection
    async def command(self, command, **kwargs):
        self.commands.append((deepcopy(command), kwargs))
        return {"ok": 1}


class BoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.raw = Database([{"user_id": "owner", "value": 2}, {"user_id": "owner", "value": 1}])
        self.audit = h.Audit()
        self.session = object()
        self.db = h.readonly_database(self.raw, "owner", self.audit, session=self.session)

    async def test_all_mutators_block_before_delegate(self):
        for name in h.MUTATORS:
            with self.subTest(name=name), self.assertRaises(h.ReadOnlyViolation):
                getattr(self.db.unified_orders, name)
        self.assertEqual(self.raw.collection.calls, [])
        self.assertEqual(self.audit.writes_blocked, len(h.MUTATORS))

    async def test_raw_attributes_and_unknown_capabilities_block(self):
        cursor = self.db.unified_orders.find({"user_id": "owner"})
        for obj in (self.db, self.db.unified_orders, cursor):
            for name in ("delegate", "_delegate", "_collection", "_db", "database", "client", "collection", "with_options"):
                with self.subTest(object=type(obj).__name__, name=name), self.assertRaises(h.ReadOnlyViolation):
                    getattr(obj, name)

    async def test_owner_scope_before_all_reads(self):
        for query in ({}, {"user_id": "foreign"}, {"$or": [{"user_id": "owner"}, {}]}, {"user_id": {"$ne": "foreign"}}):
            for method in ("find", "find_one", "count_documents", "distinct"):
                with self.subTest(query=query, method=method), self.assertRaises(h.ScopeViolation):
                    result = (getattr(self.db.unified_orders, method)("value", query) if method == "distinct"
                              else getattr(self.db.unified_orders, method)(query))
                    if method != "find":
                        await result
        self.assertEqual(self.raw.collection.calls, [])

    async def test_state_requires_both_owner_keys(self):
        for query in ({"owner_id": "owner"}, {"_id": "owner"}, {"_id": "foreign", "owner_id": "owner"}):
            with self.assertRaises(h.ScopeViolation):
                await self.db[h.STATE_COLLECTION].find_one(query)
        await self.db[h.STATE_COLLECTION].find_one({"_id": "owner", "owner_id": "owner"})
        self.assertEqual(len(self.raw.collection.calls), 1)

    async def test_safe_reads_cursor_semantics_and_session(self):
        cursor = self.db.other_financial_rows.find({"$and": [{"user_id": "owner"}, {"value": {"$gte": 0}}]}, {"value": 1})
        self.assertIs(cursor.sort("value", 1).skip(0).limit(2).batch_size(10).max_time_ms(1000), cursor)
        self.assertEqual([row["value"] for row in await cursor.to_list(1)], [1])
        self.assertEqual([row["value"] async for row in cursor], [2])
        await cursor.close()
        self.assertEqual((await self.db.other_financial_rows.find_one({"user_id": "owner"}))["value"], 2)
        self.assertEqual(await self.db.other_financial_rows.count_documents({"user_id": "owner"}), 2)
        self.assertEqual(set(await self.db.other_financial_rows.distinct("value", {"user_id": "owner"})), {1, 2})
        for call in self.raw.collection.calls:
            if call[0] in {"find", "find_one", "count_documents", "distinct"}:
                self.assertIs(call[-1]["session"], self.session)
        self.assertFalse(self.audit.blocked_operations)

    async def test_safe_aggregate_and_forbidden_nested_stages(self):
        rows = await self.db.other_financial_rows.aggregate([
            {"$match": {"user_id": "owner"}}, {"$group": {"_id": "$value"}}, {"$sort": {"_id": 1}}
        ], allowDiskUse=False, maxTimeMS=1000).to_list(20)
        self.assertEqual(len(rows), 2)
        delegated = len(self.raw.collection.calls)
        bad = [
            [{"$match": {"user_id": "owner"}}, {operator: "somewhere"}] for operator in h.UNSAFE_OPERATORS
        ] + [
            [{"$match": {"user_id": "owner"}}, {"$facet": {"x": [{"$merge": "somewhere"}]}}],
            [{"$match": {"user_id": "owner", "$where": "anything"}}],
            [{"$match": {"user_id": "owner"}}, {"$project": {"x": {"$function": {"body": "anything"}}}}],
            [{"$group": {"_id": "$value"}}],
        ]
        for pipeline in bad:
            with self.subTest(pipeline=pipeline), self.assertRaises(h.ReadOnlyViolation):
                self.db.other_financial_rows.aggregate(pipeline)
        self.assertEqual(len(self.raw.collection.calls), delegated)
        with self.assertRaises(h.ReadOnlyViolation):
            self.db.other_financial_rows.aggregate([{"$match": {"user_id": "owner"}}], allowDiskUse=True)

    async def test_no_session_override_or_command_escape(self):
        with self.assertRaises(h.ReadOnlyViolation):
            self.db.other_financial_rows.find({"user_id": "owner"}, session=None)
        for command in ({"drop": "anything"}, {"find": "anything"}, {"ping": 1, "$db": "admin"}, "drop"):
            with self.assertRaises(h.ReadOnlyViolation):
                await self.db.command(command)
        self.assertEqual(self.raw.commands, [])
        self.assertEqual(await self.db.command({"ping": 1}), {"ok": 1})

    async def test_capture_before_mutation_and_private_fields_removed(self):
        raw = Database([{"user_id": "owner", "order_number": "synthetic-order", "total_amount": 0,
                         "actual_payment_fee": None, "customer_name": "secret-name", "customer_mobile": "secret-number",
                         "raw_by_source": {"salla_direct": {"payment": {"amount": 0, "access_token": "secret-token"},
                                             "customer": {"name": "secret-name"}}},
                         "api_key": "secret-key"}])
        audit = h.Audit()
        db = h.readonly_database(raw, "owner", audit)
        row = (await db.unified_orders.find({"user_id": "owner"}).to_list(1))[0]
        row["total_amount"] = 999
        saved = audit.reads[0]["rows"][0]
        self.assertEqual(saved["total_amount"], 0)
        self.assertIsNone(saved["actual_payment_fee"])
        self.assertNotIn("secret-", json.dumps(saved))
        self.assertNotIn("owner", json.dumps({k: v for k, v in audit.reads[0].items() if k != "rows"}))

    async def test_snapshot_operations_are_serialized(self):
        class SerialCollection(Collection):
            active, peak = 0, 0
            async def find_one(self, *args, **kwargs):
                self.active += 1
                self.peak = max(self.peak, self.active)
                await asyncio.sleep(0.005)
                self.active -= 1
                return None
        self.raw.collection = SerialCollection([])
        db = h.readonly_database(self.raw, "owner", h.Audit(), session=self.session)
        await asyncio.gather(*(db.other_financial_rows.find_one({"user_id": "owner"}) for _ in range(4)))
        self.assertEqual(self.raw.collection.peak, 1)

    async def test_valid_empty_is_success_but_swallowed_reads_fail_with_type_only(self):
        empty = Database([])
        audit = h.Audit()
        db = h.readonly_database(empty, "owner", audit)
        self.assertIsNone(await db.mz2_provider_fee_policies_v2.find_one({"user_id": "owner"}))
        self.assertEqual(await db.mz2_provider_fee_policies_v2.find({"user_id": "owner"}).to_list(10), [])
        self.assertEqual([row async for row in db.mz2_provider_fee_policies_v2.find({"user_id": "owner"})], [])
        self.assertTrue(all(record["outcome"] == "succeeded" for record in audit.reads))
        self.assertEqual(audit.read_error_types, {})
        db.mz2_provider_fee_policies_v2.find({"user_id": "owner"})
        self.assertEqual(audit.reads[-1]["outcome"], "pending")

        class BrokenCollection(Collection):
            async def find_one(self, *args, **kwargs):
                raise TimeoutError("mongodb://secret:secret@private.invalid")
            async def count_documents(self, *args, **kwargs):
                raise TimeoutError("private source fields")
            async def distinct(self, *args, **kwargs):
                raise TimeoutError("private contact")
        empty.collection = BrokenCollection([])
        for method in ("find_one", "count_documents", "distinct"):
            try:
                result = (getattr(db.mz2_provider_fee_policies_v2, method)("name", {"user_id": "owner"})
                          if method == "distinct" else getattr(db.mz2_provider_fee_policies_v2, method)({"user_id": "owner"}))
                await result
            except TimeoutError:
                pass  # Match canonical availability handlers that recover.
            self.assertEqual(audit.reads[-1]["outcome"], "failed")
            self.assertEqual(audit.reads[-1]["error_type"], "TimeoutError")
            self.assertEqual(audit.reads[-1]["returned_rows"], 0)
        self.assertEqual(audit.read_error_types, {"TimeoutError": 3})
        self.assertNotIn("secret", json.dumps(audit.reads))
        self.assertNotIn("private", json.dumps(audit.reads))

    async def test_cursor_and_constructor_errors_are_sticky_failure(self):
        class FlakyCursor(Cursor):
            attempts = 0
            async def to_list(self, length=None):
                self.attempts += 1
                if self.attempts == 2:
                    raise TimeoutError("private source")
                return await super().to_list(length)
            async def __anext__(self):
                raise TimeoutError("private source")
        class FlakyCollection(Collection):
            def find(self, *args, **kwargs):
                return FlakyCursor([{"user_id": "owner", "total_amount": 10}], self.calls)
            def aggregate(self, *args, **kwargs):
                raise RuntimeError("private source")
        self.raw.collection = FlakyCollection([])
        db = h.readonly_database(self.raw, "owner", self.audit)
        cursor = db.unified_orders.find({"user_id": "owner"})
        await cursor.to_list(1)
        self.assertEqual(self.audit.reads[-1]["outcome"], "succeeded")
        with self.assertRaises(TimeoutError):
            await cursor.to_list(1)
        await cursor.to_list(1)
        self.assertEqual(self.audit.reads[-1]["outcome"], "failed")
        self.assertEqual(self.audit.reads[-1]["returned_rows"], 1)
        with self.assertRaises(TimeoutError):
            await db.unified_orders.find({"user_id": "owner"}).__anext__()
        self.assertEqual(self.audit.reads[-1]["outcome"], "failed")
        with self.assertRaises(RuntimeError):
            db.unified_orders.aggregate([{"$match": {"user_id": "owner"}}])
        self.assertEqual(self.audit.reads[-1]["outcome"], "failed")
        self.assertEqual(self.audit.reads[-1]["error_type"], "RuntimeError")

    async def test_provider_scope_contains_only_unambiguous_approved_literal(self):
        for extra, expected in (
            ({"provider": "google_ads"}, "google_ads"),
            ({"provider_id": "tiktok_ads"}, "tiktok_ads"),
            ({"provider": "meta_ads", "provider_id": "meta_ads"}, "meta_ads"),
            ({"provider": "google_ads", "provider_id": "meta_ads"}, None),
            ({"provider": {"$in": ["google_ads"]}}, None),
            ({"provider": "private-owner-id"}, None),
            ({"$or": [{"provider": "google_ads"}, {"provider": "meta_ads"}]}, None),
        ):
            await self.db.mezan_integration_accounts_v2.find({"user_id": "owner", **extra}).to_list(10)
            self.assertEqual(self.audit.reads[-1]["provider_scope"], expected)
        self.assertNotIn("private-owner-id", json.dumps([{k: v for k, v in row.items() if k != "rows"} for row in self.audit.reads]))


class FileTests(unittest.TestCase):
    def test_existing_eligibility_and_currency_projection_roots_are_preserved(self):
        import sys
        sys.path.insert(0, str(HERE.parent / "mezan-release" / "backend"))
        from awaiting_payment_eligibility import SOURCE_FIELDS, RAW_FIELDS, PROOF_SHAPE_FIELD
        from order_currency import SALLA_RAW_CURRENCY_PROJECTION
        self.assertFalse({field.split(".")[0] for field in SOURCE_FIELDS} - h.ORDER_FIELDS)
        self.assertIn(PROOF_SHAPE_FIELD, h.ORDER_FIELDS)
        self.assertFalse({field.split(".")[0] for field in RAW_FIELDS} - h.NATIVE_FEE_FIELDS)
        native_fx_roots = {field.split(".")[2] for field in SALLA_RAW_CURRENCY_PROJECTION if field.startswith("raw_by_source.salla_direct.")}
        self.assertFalse(native_fx_roots - h.NATIVE_FEE_FIELDS)

    def test_native_fee_fields_survive_while_unexpected_contacts_do_not(self):
        source = {
            "id": "native-order", "reference_id": "merchant-order", "order_number": "order-1",
            "amounts": {"total": {"amount": "120.00", "currency": "SAR"}, "currency": "SAR"},
            "payment": {"method": "mada", "paid_amount": "120.00", "captured_at": "2026-11-24T10:00:00+03:00",
                        "transaction_reference": "capture-1"},
            "payments": [{"amount": "70.00", "transaction_type": "capture", "reference": "capture-1"}],
            "payment_methods": [{"payment_method": "customer_wallet", "amount": "50.00", "currency": "SAR"},
                                {"payment_method": "mada", "amount": "70.00", "currency": "SAR"}],
            "payment_actions": {"refund_action": {"refund_amount": "0", "refunded_transactions": []},
                                "remaining_action": {"remaining_amount": "0"}},
            "created_at": "2026-11-23T10:00:00+03:00", "updated_at": "2026-11-24T10:00:00+03:00",
            "currency": "SAR",
        }
        row = {"user_id": "owner", "order_number": "order-1", "actual_payment_fee": "1.23",
               "actual_payment_vat": "0.18", "actual_refund_amount": 0,
               "raw_by_source": {"salla_direct": {**source, "unexpected": "person@example.invalid", "العميل": "0551234567"}},
               "_dashboard_fee_source": deepcopy(source),
               "products": [{"product_id": "p", "quantity": 1, "name": "Private Product Choice", "customer_name": "Private Person", "options": [
                   {"option_id": "o", "value": "engraved-option", "contact": "0551234567", "unexpected": "person@example.invalid"}]}]}
        output = h.export_row("unified_orders", row)
        self.assertEqual(output["raw_by_source"]["salla_direct"], source)
        self.assertEqual(output["_dashboard_fee_source"], source)
        self.assertEqual(output["actual_payment_vat"], "0.18")
        encoded = json.dumps(output)
        for sensitive in ("0551234567", "person@example.invalid", "Private Person"):
            self.assertNotIn(sensitive, encoded)
        self.assertEqual(output["products"][0]["quantity"], 1)
        self.assertEqual(output["products"][0]["name"], "Private Product Choice")
        self.assertEqual(output["products"][0]["options"][0]["value"], "engraved-option")

    def test_native_account_authority_and_ad_proof_fields_survive(self):
        import sys
        sys.path.insert(0, str(HERE.parent / "mezan-release" / "backend"))
        from integrations_control_center.ad_daily_close_proof import close_proof
        account = {"user_id": "owner", "provider": "tiktok_ads", "mezan_integration_account_id": "i-account",
                   "mezan_selected": True, "connection_status": "connected", "connection_provenance": "native",
                   "ad_account_id": "advertiser", "currency": "USD", "timezone": "America/New_York",
                   "access_token": "private-secret", "name": "Private Name"}
        output = h.export_row("mezan_integration_accounts_v2", account)
        self.assertEqual(output, {key: value for key, value in account.items() if key not in {"access_token", "name"}})
        proof = close_proof(account_id="advertiser", business_date="2026-11-24", spend=0,
            currency="USD", timezone="America/New_York", observed_at="2026-11-24T12:00:00Z",
            provider_row_count=1, complete_response=True, explicit_spend_present=True,
            identity_proven=True, source_mode="tiktok_marketing_reporting_v2")
        fact = {"user_id": "owner", "ad_account_id": "advertiser", "date": "2026-11-24", "spend_native": 0,
                "currency_native": "USD", "timezone": "America/New_York", "observed_at": "2026-11-24T12:00:00Z",
                "source_close_proof": proof}
        self.assertEqual(h.export_row("mezan_tiktok_performance_daily_v2", fact), fact)
        self.assertEqual(json.dumps(h.export_row("mezan_tiktok_performance_daily_v2", fact)["source_close_proof"], sort_keys=True),
                         json.dumps(proof, sort_keys=True))
        evidence, private = h.timezone_evidence([{"collection": "mezan_tiktok_performance_daily_v2", "rows": [fact, fact]}])
        self.assertEqual(evidence["mismatch_rows_by_source"], {"mezan_tiktok_performance_daily_v2": 1})
        self.assertNotIn("advertiser", json.dumps(evidence))
        self.assertFalse(evidence["daily_values_allocated_to_hours"])

    def test_exclusive_mode_0600_private_export(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp)
            os.chmod(output, 0o700)
            path, digest = h.write_private_export(output, {"zero": 0, "unknown": None})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(len(digest), 64)
            self.assertEqual(json.loads(path.read_text()), {"zero": 0, "unknown": None})
            with self.assertRaises(FileExistsError):
                h.write_private_export(output, {})
            os.chmod(output, 0o755)
            with self.assertRaises(h.PrivateExportViolation):
                h.write_private_export(output, {})

    def test_null_and_zero_stay_distinct_in_compact_result(self):
        compact = h.compact_response({"totals": {"total_payment_fees": 0, "net_profit": None},
            "payment_fee_authority": {"known_payment_fees_sar": 0, "complete": True},
            "ads_v2": {"total": None, "providers": {"tiktok": {"spend": None}}}})
        self.assertEqual(compact["totals"]["total_payment_fees"], 0)
        self.assertIsNone(compact["totals"]["net_profit"])
        self.assertIsNone(compact["advertising"]["spend"])


class ActualCalculatorTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_candidate_functions_only_use_allowed_read_capabilities(self):
        import sys
        checkout = HERE.parent / "mezan-release"
        sys.path.insert(0, str(checkout / "backend"))
        from mongomock_motor import AsyncMongoMockClient
        import dashboard_v2_routes as dashboard
        import legacy_dashboard_reader as canonical
        raw = AsyncMongoMockClient()["synthetic_readonly_review"]
        await raw.unified_orders.insert_many([
            {"user_id": owner, "order_number": str(index), "order_date": "2026-11-24",
             "order_status": "completed", "payment_method": "mada", "shipping_company": "test",
             "currency": "SAR", "original_currency": "SAR", "total_amount": amount,
             "total_amount_sar": amount, "total_product_cost": 0, "products": []}
            for index, owner, amount in ((1, "owner", 100), (2, "foreign", 999))])
        before = {name: await raw[name].find({}).to_list(None) for name in await raw.list_collection_names()}
        audit = h.Audit()
        db = h.readonly_database(raw, "owner", audit)
        calls = []
        async def legacy(**kwargs):
            calls.append(deepcopy(kwargs))
            return await canonical.dashboard(database=db, owner_id="owner", **kwargs)
        result = await dashboard._compute_dashboard_v2(db, legacy, user={"id": "owner", "role": "owner"},
            from_date="2026-11-23", to_date="2026-11-29", payment_methods=None, shipping_companies=None,
            include_month_kpis=False, include_product_rows=False, include_account_results=False, persist_settings=False)
        self.assertEqual(result["totals"]["total_orders"], 1)
        self.assertEqual(result["totals"]["total_sales"], 100)
        self.assertFalse(audit.blocked_operations)
        self.assertEqual(audit.writes_blocked, 0)
        self.assertEqual(audit.capture_error_types, {})
        self.assertEqual(calls[0]["persist_settings"], False)
        self.assertEqual(calls[0]["allow_self_heal"], False)
        self.assertEqual(calls[0]["include_legacy_analyses"], False)
        after = {name: await raw[name].find({}).to_list(None) for name in await raw.list_collection_names()}
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
