"""Offline commercial estimate acceptance; synthetic amounts only.

No MongoDB instance, provider credential, order creation or actual sales.
The async test substitutes the existing native cost reader at its boundary;
it does not certify the live database or native engine itself.
"""
from copy import deepcopy
from types import ModuleType, SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock, patch
import json
import sys
import hashlib
import hmac
from datetime import datetime, timezone

from whatsapp_offer_economics import (
    OfferUnavailable, cost_item, dialogue_projection, estimate_offers,
    project_native_cost, read_selected_cart_costs,
)


def evidence(*rows):
    return {"source": "mezan_current_catalog_cost", "revision": 7,
            "internal_only": True, "currency": "SAR", "lines": list(rows)}


def estimate(**overrides):
    args = dict(merchandise_gross_sar="460.00",
                cost_evidence=evidence({"status": "complete", "cost_sar": "250.00"}),
                carrier_expense_sar="26.00", payment_percent_all_in="2",
                payment_fixed_all_in_sar="1.00", vat_percent="15",
                extra_direct_cost_sar="5.00")
    args.update(overrides)
    return estimate_offers(**args)


def scenario(plan, rate, free=False):
    return next(row for row in plan["scenarios"]
                if row["discount_percent"] == rate and row["free_shipping"] is free)


class OfferArithmeticTests(TestCase):
    def test_all_six_scenarios_and_tax_inclusive_contribution(self):
        result = estimate()
        self.assertEqual(len(result["scenarios"]), 6)
        row = scenario(result, 10, True)
        self.assertEqual(row["discount_sar"], "46.00")
        self.assertEqual(row["customer_total_estimate_sar"], "414.00")
        self.assertEqual(row["net_revenue_sar"], "360.00")
        self.assertEqual(row["payment_fee_estimate_sar"], "9.28")
        self.assertEqual(row["contribution_estimate_sar"], "69.72")
        self.assertTrue(row["profitable_estimate"])
        self.assertFalse(row["can_commit_offer"])
        self.assertFalse(result["can_create_order"])

    def test_free_shipping_removes_customer_charge_not_carrier_expense(self):
        result = estimate(payment_percent_all_in="0", payment_fixed_all_in_sar="0")
        charged, free = scenario(result, 0), scenario(result, 0, True)
        self.assertEqual(charged["customer_total_estimate_sar"], "486.00")
        self.assertEqual(free["customer_total_estimate_sar"], "460.00")
        self.assertEqual(free["contribution_estimate_sar"], "119.00")
        self.assertEqual(result["carrier_expense_sar"], "26.00")

    def test_default_threshold_is_before_discount_and_not_a_shipping_quote(self):
        result = estimate(merchandise_gross_sar="400")
        self.assertEqual(scenario(result, 10, True)["customer_total_estimate_sar"], "360.00")
        below = estimate(merchandise_gross_sar="399.99")
        self.assertEqual(len(below["scenarios"]), 3)
        self.assertTrue(all(not row["free_shipping"] for row in below["scenarios"]))
        self.assertTrue(below["provider_quote_required"])

    def test_multiple_quantity_extended_costs_are_not_multiplied_again(self):
        result = estimate(cost_evidence=evidence(
            {"status": "complete", "cost_sar": "200", "quantity": 5},
            {"status": "complete", "cost_sar": "50", "quantity": 2}))
        self.assertEqual(result["product_cost_sar"], "250.00")
        self.assertEqual(scenario(result, 10, True)["contribution_estimate_sar"], "69.72")

    def test_missing_selected_cost_does_not_disappear_or_stop_price_estimates(self):
        result = estimate(cost_evidence=evidence(
            {"status": "complete", "cost_sar": "200"},
            {"status": "unavailable", "cost_sar": None}))
        self.assertIsNone(result["product_cost_sar"])
        row = scenario(result, 10, True)
        self.assertEqual(row["customer_total_estimate_sar"], "414.00")
        self.assertIsNone(row["contribution_estimate_sar"])
        self.assertIsNone(row["profitable_estimate"])
        self.assertEqual(row["profit_quality"], "unknown")

    def test_partial_margin_never_claims_unknown_expense_as_zero(self):
        row = scenario(estimate(payment_percent_all_in=None,
                                payment_fixed_all_in_sar=None), 10, True)
        self.assertIsNone(row["contribution_estimate_sar"])
        self.assertIsNone(row["profitable_estimate"])
        self.assertEqual(row["recorded_component_margin_sar"], "79.00")
        self.assertEqual(row["unverified_cost_components"], ["payment_fee"])

    def test_provisional_salla_fallback_keeps_estimate_quality(self):
        result = estimate(cost_evidence=evidence(
            {"status": "provisional", "cost_sar": "250"}))
        self.assertEqual(scenario(result, 10, True)["profit_quality"], "provisional")
        self.assertEqual(scenario(result, 10, True)["contribution_estimate_sar"], "69.72")

    def test_unknown_shipping_payment_or_tax_is_not_zero(self):
        for key in ("carrier_expense_sar", "payment_percent_all_in",
                    "payment_fixed_all_in_sar", "vat_percent", "extra_direct_cost_sar"):
            with self.subTest(key=key):
                row = scenario(estimate(**{key: None}), 10, True)
                self.assertEqual(row["customer_total_estimate_sar"], "414.00")
                self.assertIsNone(row["contribution_estimate_sar"])

    def test_unprofitable_scenario_is_reported_not_hidden(self):
        row = scenario(estimate(cost_evidence=evidence(
            {"status": "complete", "cost_sar": "400"})), 10, True)
        self.assertEqual(row["contribution_estimate_sar"], "-80.28")
        self.assertFalse(row["profitable_estimate"])

    def test_approved_rates_only(self):
        self.assertEqual(len(estimate(authorized_rates=(0, 5))["scenarios"]), 4)
        for rates in ((0, 15), (5, 10), (0, True), (0, 5, 5), [0, 5]):
            with self.subTest(rates=rates), self.assertRaises(OfferUnavailable):
                estimate(authorized_rates=rates)

    def test_invalid_merchandise_numbers_rejected(self):
        for value in (None, True, "NaN", "-1", "Infinity", 0):
            with self.subTest(value=value), self.assertRaises(OfferUnavailable):
                estimate(merchandise_gross_sar=value)

    def test_customer_projection_excludes_private_costs_and_profit_amounts(self):
        result = dialogue_projection(estimate())
        serialized = json.dumps(result)
        for key in ("product_cost_sar", "carrier_expense_sar", "extra_direct_cost_sar",
                    "net_revenue_sar", "payment_fee_estimate_sar", "contribution_estimate_sar"):
            self.assertNotIn(key, serialized)
        self.assertFalse(result["can_create_order"])
        self.assertEqual(next(x for x in result["offers"] if x["free_shipping"]
                              and x["discount_percent"] == 10)["customer_total_estimate_sar"], "414.00")


def native_result(amount=90, quantity=3, **overrides):
    return {"currency": "SAR", "quantity": quantity, "line_total": amount,
            "calculation_cost_available": True, "mezan_cost_complete": True,
            "uses_salla_fallback": False, "missing_cost_reasons": [], **overrides}


def product(pid=8, quantity=3):
    return SimpleNamespace(identifier=pid, quantity=quantity, options=[
        SimpleNamespace(id=10, value=["12"]),
        SimpleNamespace(id=20, value=["synthetic-private-marker"]),
    ])


def fact(pid=8, quantity=3):
    return {"product_id": pid, "quantity": quantity, "variant_id": 42,
            "selected_text_option_ids": [20], "option_value_ids": [12]}


class NativeCostProjectionTests(TestCase):
    def test_personalization_is_presence_only(self):
        line = cost_item(product(), fact())
        self.assertEqual(line["quantity"], 3)
        self.assertEqual(line["variant_id"], "42")
        self.assertEqual(line["options_raw"][0]["values"], [{"value_id": "12"}])
        self.assertEqual(line["options_raw"][1]["value"], "provided")
        self.assertNotIn("synthetic-private-marker", json.dumps(line))

    def test_identity_quantity_and_choice_mismatch_rejected(self):
        for change in ({"product_id": 9}, {"quantity": 4}, {"option_value_ids": [13]}):
            with self.subTest(change=change), self.assertRaises(OfferUnavailable):
                cost_item(product(), {**fact(), **change})

    def test_native_line_total_used_once_and_partial_cost_not_zero(self):
        self.assertEqual(project_native_cost(native_result(), quantity=3),
                         {"status": "complete", "cost_sar": "90.00"})
        self.assertEqual(project_native_cost(native_result(mezan_cost_complete=False,
                         uses_salla_fallback=True), quantity=3)["status"], "provisional")
        for row in (native_result(calculation_cost_available=False),
                    native_result(missing_cost_reasons=["option_missing"]),
                    native_result(currency="KWD"), native_result(quantity=4),
                    native_result(amount=float("nan"))):
            self.assertEqual(project_native_cost(row, quantity=3),
                             {"status": "unavailable", "cost_sar": None})


class CostBoundaryTests(IsolatedAsyncioTestCase):
    async def run_reader(self, *, composite=False, revision_after=7):
        rows = {
            "mezan_products_v2": [{"user_id": "fixture-owner", "salla_product_id": "8"}],
            "mezan_product_cost_profiles_v2": [{"user_id": "fixture-owner", "salla_product_id": "8"}],
            "mezan_product_option_cost_bindings_v2": [{"salla_product_id": "8", "resource_id": "r1"}],
            "mezan_product_resource_bindings_v2": [],
            "mezan_bundle_definitions_v2": [{"product_id": "8"}] if composite else [],
            "mezan_cost_resources_v2": [{"id": "r1"}],
        }
        collections = {}
        for name, values in rows.items():
            collection = Mock()
            collection.find.return_value.to_list = AsyncMock(return_value=deepcopy(values))
            collections[name] = collection
        # A tiny explicit database object makes the read-only boundary exact.
        class DB:
            def __getitem__(self, key):
                return collections[key]
        native = Mock(return_value=native_result())
        revision = AsyncMock(side_effect=[7, revision_after])
        modules = {}
        for name, attr, value in (
            ("salla_order_creation.catalog_validation", "validate_catalog_products", Mock(return_value=[fact()])),
            ("order_cost_authority", "calculate_catalog_line_cost", native),
            ("product_catalog_cost_resolution", "enrich_current_salla_cost", lambda x: x),
            ("product_cost_revision", "get_product_cost_revision", revision),
        ):
            module = ModuleType(name)
            setattr(module, attr, value)
            modules[name] = module
        with patch.dict(sys.modules, modules):
            result = await read_selected_cart_costs(DB(), "fixture-owner", [product()],
                catalog_by_product_id={}, checked_at=None, now=None)
        return result, collections, native, revision

    async def test_only_selected_tenant_products_and_bounded_reads(self):
        result, collections, native, revision = await self.run_reader()
        self.assertEqual(result["lines"][0]["cost_sar"], "90.00")
        self.assertEqual(result["revision"], 7)
        self.assertEqual(revision.await_count, 2)
        native.assert_called_once()
        self.assertEqual(native.call_args.args[0]["quantity"], 3)
        self.assertNotIn("synthetic-private-marker", json.dumps(native.call_args.args[0]))
        for name, collection in collections.items():
            collection.find.assert_called_once()
            self.assertEqual(collection.find.call_args.args[0]["user_id"], "fixture-owner")
            self.assertEqual([call[0] for call in collection.mock_calls],
                             ["find", "find().to_list"])
        self.assertEqual(collections["mezan_products_v2"].find.call_args.args[0]["salla_product_id"], {"$in": ["8"]})

    async def test_composite_product_is_not_costed_as_ordinary_product(self):
        result, _, native, _ = await self.run_reader(composite=True)
        native.assert_not_called()
        self.assertEqual(result["lines"][0]["reason"], "composite_cost_required")
        self.assertIsNone(result["lines"][0]["cost_sar"])

    async def test_selected_nested_bundle_reuses_native_estimator(self):
        # Only the selected root and child are read. No all-store recipes,
        # historical orders or writes are accessible in this fixture.
        fixture = {
            "mezan_products_v2": [
                {"salla_product_id": "8", "id": "root", "name": "root"},
                {"salla_product_id": "9", "id": "child", "name": "child"},
                {"salla_product_id": "77", "id": "unrelated", "name": "unrelated"},
            ],
            "mezan_product_cost_profiles_v2": [
                {"salla_product_id": "8"}, {"salla_product_id": "9"}],
            "mezan_product_option_cost_bindings_v2": [
                {"salla_product_id": "8", "resource_id": "r1"}],
            "mezan_product_resource_bindings_v2": [
                {"salla_product_id": "9", "resource_id": "r2"}],
            "mezan_bundle_definitions_v2": [
                {"product_id": "8", "items": [{"kind": "product", "product_id": "9"},
                    {"kind": "resource", "resource_id": "r3"}]},
                {"product_id": "77", "items": [{"kind": "resource", "resource_id": "r4"}]},
            ],
            "mezan_cost_resources_v2": [{"id": f"r{i}"} for i in range(1, 5)],
        }
        queries = []
        class Collection:
            def __init__(self, name):
                self.name = name
            def find(self, query, projection):
                self_outer.assertEqual(query["user_id"], "fixture-owner")
                key = next(k for k, v in query.items() if type(v) is dict and "$in" in v)
                ids = query[key]["$in"]
                self_outer.assertNotIn("77", ids)
                self_outer.assertNotIn("r4", ids)
                queries.append((self.name, key, ids))
                return SimpleNamespace(to_list=AsyncMock(return_value=[
                    deepcopy(row) for row in fixture[self.name] if row.get(key) in ids
                ]))
        self_outer = self
        class DB:
            def __getitem__(self, key):
                return Collection(key)
        native = Mock(side_effect=AssertionError("ordinary engine must not price a bundle"))
        bundle = Mock(return_value=native_result(amount=180))
        revision = AsyncMock(side_effect=[7, 7])
        modules = {}
        for name, attr, value in (
            ("salla_order_creation.catalog_validation", "validate_catalog_products", Mock(return_value=[fact()])),
            ("order_cost_authority", "calculate_catalog_line_cost", native),
            ("current_bundle_reporting_estimate", "_build_line_cost", bundle),
            ("product_catalog_cost_resolution", "enrich_current_salla_cost", lambda x: x),
            ("product_cost_revision", "get_product_cost_revision", revision),
        ):
            module = ModuleType(name)
            setattr(module, attr, value)
            modules[name] = module
        with patch.dict(sys.modules, modules):
            result = await read_selected_cart_costs(DB(), "fixture-owner", [product()],
                catalog_by_product_id={}, checked_at=None, now=None)
        native.assert_not_called()
        bundle.assert_called_once()
        item, root, definitions, products, profiles, options, bindings, resources = bundle.call_args.args
        self.assertEqual(root, "8")
        self.assertEqual(item["quantity"], 3)
        self.assertEqual(set(products), {"8", "9"})
        self.assertEqual(set(definitions), {"8"})
        self.assertEqual(set(resources), {"r1", "r2", "r3"})
        self.assertNotIn("synthetic-private-marker", json.dumps(item))
        self.assertEqual(result["lines"][0]["cost_sar"], "180.00")
        self.assertEqual(result["lines"][0]["status"], "complete")
        self.assertEqual(revision.await_count, 2)
        self.assertLessEqual(len(queries), 12)

    async def test_revision_change_prevents_mixing_cost_versions(self):
        with self.assertRaisesRegex(OfferUnavailable, "cost_revision_changed"):
            await self.run_reader(revision_after=8)


class SignedEconomicsServiceTests(IsolatedAsyncioTestCase):
    def request_data(self):
        return {"action": "estimate", "destination": "SA", "carrier": "SMSA",
                "payment_preference": "bank_transfer",
                "merchandise_gross_estimate_sar": "460.00",
                "lines": [{"product_id": "8", "quantity": 3, "choice_ids": ["12"],
                           "filled_option_ids": ["20"]}]}

    def service(self):
        from whatsapp_offer_economics_service import OfferEconomicsService
        stamp = datetime(2026, 12, 5, 12, tzinfo=timezone.utc)
        nonce = Mock(return_value=True)
        rate = Mock(return_value=True)
        service = OfferEconomicsService(object(), fixed_owner_id="fixture-owner",
            active_keys={"offer-fixture": b"synthetic-offer-economics-key-32!"},
            claim_nonce=nonce, rate_limit=rate, clock=lambda: stamp,
            vat_percent="15", extra_direct_cost_sar="5",
            approved_fee_terms={"bank_transfer": ("2", "1")})
        return service, nonce, rate, stamp

    def signed(self, data, stamp, *, key=b"synthetic-offer-economics-key-32!"):
        from whatsapp_offer_economics_service import OFFER_ECONOMICS_PATH
        body = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
        timestamp = str(int(stamp.timestamp()))
        nonce = "a"*32
        kid = "offer-fixture"
        message = "\n".join(("POST", OFFER_ECONOMICS_PATH, timestamp, nonce,
                             kid, hashlib.sha256(body).hexdigest())).encode("ascii")
        return dict(method="POST", path=OFFER_ECONOMICS_PATH, body=body,
                    timestamp=timestamp, nonce=nonce, key_id=kid,
                    signature=hmac.new(key, message, hashlib.sha256).hexdigest())

    async def test_signed_read_only_current_cart_uses_native_source_and_approved_terms(self):
        from whatsapp_offer_economics_service import parse_request
        service, nonce, rate, stamp = self.service()
        read_product = AsyncMock(return_value={"product_id": 8, "options": [
            {"option_id": 10, "type": "select", "values": [{"value_id": 12}]},
            {"option_id": 20, "type": "text", "values": []}]})
        readers = ModuleType("salla_order_creation.readers")
        readers.read_exact_product = read_product
        payload = ModuleType("salla_order_creation.payload")
        payload.Product = lambda **kwargs: SimpleNamespace(**kwargs)
        request = self.signed(self.request_data(), stamp)
        costs = AsyncMock(return_value=evidence({"status": "complete", "cost_sar": "250",
                            "product_id": "8", "variant_id": None, "quantity": 3}))
        with patch.dict(sys.modules, {"salla_order_creation.readers": readers,
                                      "salla_order_creation.payload": payload}), \
             patch("whatsapp_offer_economics_service.read_selected_cart_costs", costs), \
             patch("whatsapp_offer_economics_service.configured_carrier_expense",
                   AsyncMock(return_value=26)):
            result = await service.read(**request)
        self.assertEqual(result["schema"], "whatsapp_offer_economics_v1")
        self.assertEqual(result["request_digest"], hashlib.sha256(request["body"]).hexdigest())
        self.assertEqual(scenario(result, 10, True)["contribution_estimate_sar"], "69.72")
        self.assertEqual(result["payment_fee_basis"], "reviewed_estimate")
        self.assertFalse(result["can_create_order"])
        read_product.assert_awaited_once_with(service.db, "fixture-owner", 8)
        products = costs.await_args.args[2]
        self.assertEqual(products[0].quantity, 3)
        self.assertEqual(products[0].options, [{"id": 10, "value": ["12"]},
                                                {"id": 20, "value": ["x"]}])
        nonce.assert_called_once()
        rate.assert_called_once_with("offer-fixture")

    async def test_wrong_scope_replay_private_or_model_fields_do_not_reach_source(self):
        from whatsapp_offer_economics_service import StageServiceUnauthorized
        service, nonce, rate, stamp = self.service()
        service._estimate = AsyncMock(side_effect=AssertionError("must not read"))
        bad = self.request_data()
        bad["recipient_phone"] = "synthetic-private"
        self.assertEqual(await service.read(**self.signed(bad, stamp)), {"status": "unavailable"})
        with self.assertRaises(StageServiceUnauthorized):
            await service.read(**self.signed(self.request_data(), stamp,
                         key=b"different-synthetic-economics-key-32!"))
        nonce.return_value = False
        with self.assertRaises(StageServiceUnauthorized):
            await service.read(**self.signed(self.request_data(), stamp))
        service._estimate.assert_not_awaited()

    async def test_source_failure_or_rate_limit_is_optional(self):
        service, nonce, rate, stamp = self.service()
        service._estimate = AsyncMock(side_effect=OSError("synthetic-private-error"))
        self.assertEqual(await service.read(**self.signed(self.request_data(), stamp)),
                         {"status": "unavailable"})
        rate.return_value = False
        self.assertEqual(await service.read(**self.signed(self.request_data(), stamp)),
                         {"status": "unavailable"})
        service._estimate.assert_awaited_once()

    async def test_only_explicit_unique_carrier_tariff_is_used(self):
        from whatsapp_offer_economics_service import configured_carrier_expense
        cfg = {"name": "SMSA", "cost_per_order": 20, "vat_percent": 15}
        settings = SimpleNamespace(find_one=AsyncMock(return_value={"shipping_companies": [cfg]}))
        db = SimpleNamespace(settings=settings)
        self.assertEqual(str(await configured_carrier_expense(db, "fixture-owner", "SMSA")), "23.0")
        settings.find_one.assert_awaited_once_with({"user_id": "fixture-owner"},
                         {"_id": 0, "shipping_companies": 1})
        for rows in ([{"name": "SMSA", "cost_per_order": 20}],
                     [cfg, {**cfg, "name": "سمسا"}],
                     [{**cfg, "vat_rate": 0.05}]):
            settings.find_one.return_value = {"shipping_companies": rows}
            self.assertIsNone(await configured_carrier_expense(db, "fixture-owner", "SMSA"))
