"""Offline checks against the published Mezan signer, service and cache reader.

All credentials, owners and products below are synthetic fixtures. No live
probe, application mount, MongoDB connection, or configuration write occurs.
"""
import asyncio
import copy
from datetime import timedelta
import hashlib
import importlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import types
import unittest
from unittest import mock

import connection_check as check


# Use a namespace that never executes backend or order_engine __init__.py.
ROOT = Path(__file__).resolve().parents[2]
PACKAGE = "_readiness_published_contract"
namespace = types.ModuleType(PACKAGE)
namespace.__path__ = [str(ROOT / "backend" / "order_engine")]
namespace.__package__ = PACKAGE
namespace.__spec__ = importlib.machinery.ModuleSpec(PACKAGE, loader=None, is_package=True)
sys.modules[PACKAGE] = namespace
service_module = importlib.import_module(PACKAGE + ".whatsapp_product_commercial_service")
cache_module = importlib.import_module(PACKAGE + ".whatsapp_product_commercial_cache")
fixtures = importlib.import_module(PACKAGE + ".test_whatsapp_product_commercial_cache")
NOW = fixtures.NOW
OWNER = "fixture-owner"
KEY = b"private-fixture-only-key-not-production-0001"
KEY_ID = "fixture-product-key"
PID = "123"
NONCE = "fixture_nonce_unique_00000000001"


def settings(**changes):
    values = {
        "MONGO_URL": "mongodb://fixture.invalid/never-connected",
        "DB_NAME": "fixture-never-connected",
        "AMASI_WHATSAPP_PRODUCT_COMMERCIAL_ENABLED": "1",
        "AMASI_WHATSAPP_PRODUCT_COMMERCIAL_OWNER_ID": OWNER,
        "AMASI_WHATSAPP_PRODUCT_COMMERCIAL_KEY_ID": KEY_ID,
        "AMASI_WHATSAPP_PRODUCT_COMMERCIAL_KEY_HEX": KEY.hex(),
    }
    values.update(changes)
    return values


def document():
    return cache_module.prepare_document(**fixtures.inputs())


class ServiceTransport:
    """The real HMAC verifier and cache projector behind an in-memory wire."""
    def __init__(self, row=None, *, clock=NOW, rate=True, secret=KEY, owner=OWNER):
        self.collection = fixtures.Collection(row)
        self.seen = set()
        self.calls = []

        def claim(digest, ttl):
            if digest in self.seen or ttl != 601:
                return False
            self.seen.add(digest)
            return True

        self.service = service_module.ProductCommercialReadService(
            self.collection, fixed_owner_id=owner, active_keys={KEY_ID: secret},
            claim_nonce=claim, rate_limit=lambda _: rate, clock=lambda: clock)

    def __call__(self, *, url, body, headers, timeout):
        self.calls.append((url, body, headers, timeout))
        try:
            value = asyncio.run(self.service.read(
                method="POST", path=url.removeprefix(check.ORIGIN), body=body,
                timestamp=headers["x-amasi-timestamp"], nonce=headers["x-amasi-nonce"],
                key_id=headers["x-amasi-key-id"], signature=headers["x-amasi-signature"]))
        except service_module.StageServiceUnauthorized:
            return check.HTTPResult(401, {}, b"")
        return check.HTTPResult(200, {"Content-Type": "application/json", "Cache-Control": "no-store"},
                                json.dumps(value, separators=(",", ":")).encode())


def probe(transport, ids=None, env=None, **kw):
    return check.probe_product_connection(settings() if env is None else env,
                                         [PID] if ids is None else ids,
                                         transport=transport, now=NOW, **kw)


def changed_response(change, *, row=None):
    service = ServiceTransport(document() if row is None else row)

    def transport(**kwargs):
        response = service(**kwargs)
        value = json.loads(response.body)
        change(value)
        return check.HTTPResult(response.status, response.headers, json.dumps(value).encode())
    return transport


class OfflineCase(unittest.TestCase):
    def setUp(self):
        self.connect = mock.patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden"))
        self.create = mock.patch.object(socket, "create_connection", side_effect=AssertionError("network forbidden"))
        self.connect.start()
        self.create.start()
        self.addCleanup(self.connect.stop)
        self.addCleanup(self.create.stop)


class ConfigurationTests(OfflineCase):
    def test_minimal_independent_product_configuration(self):
        env = settings()
        before = dict(env)
        result = check.check_configuration(env)
        self.assertTrue(result["config_valid"])
        self.assertIsNone(result["route_authenticated"])
        self.assertFalse(result["data_ready"])
        self.assertEqual(env, before)
        self.assertNotIn("backend.server", sys.modules)

    def test_required_fields_and_flags_fail_closed_without_transport(self):
        cases = [{}, settings(AMASI_WHATSAPP_PRODUCT_COMMERCIAL_ENABLED="0"),
                 settings(AMASI_WHATSAPP_COMMERCIAL_ENABLED="true"), settings(MONGO_URL=""),
                 settings(AMASI_WHATSAPP_PRODUCT_COMMERCIAL_OWNER_ID=""),
                 settings(AMASI_WHATSAPP_PRODUCT_COMMERCIAL_KEY_ID="bad/key"),
                 settings(AMASI_WHATSAPP_PRODUCT_COMMERCIAL_KEY_HEX="not hex"),
                 settings(AMASI_WHATSAPP_PRODUCT_COMMERCIAL_KEY_HEX="aa" * 31),
                 settings(AMASI_WHATSAPP_PRODUCT_COMMERCIAL_KEY_HEX="aa" * 129)]
        for env in cases:
            with self.subTest(case=cases.index(env)):
                transport = mock.Mock(side_effect=AssertionError("must not send"))
                self.assertFalse(probe(transport, env=env)["config_valid"])
                transport.assert_not_called()

    def test_disabled_scope_keys_and_ids_must_be_distinct(self):
        for scope in ("STAGE", "COMMERCIAL", "OFFER_ECONOMICS", "OUTCOME"):
            for field, value in (("KEY_HEX", " ".join(KEY.hex().upper()[i:i+2]
                                                     for i in range(0, len(KEY.hex()), 2))),
                                 ("KEY_ID", KEY_ID)):
                env = settings(**{check.PREFIX + scope + "_" + field: value})
                result = check.check_configuration(env)
                self.assertFalse(result["config_valid"], (scope, field))
                self.assertIn("scope_keys_not_distinct" if field == "KEY_HEX" else "scope_key_ids_not_distinct",
                              result["issues"])

    def test_disabled_malformed_key_prevents_unproven_separation(self):
        result = check.check_configuration(settings(AMASI_WHATSAPP_OFFER_ECONOMICS_KEY_HEX="broken"))
        self.assertFalse(result["config_valid"])
        self.assertIn("invalid_scope_key_hex", result["issues"])

    def test_distinct_keys_and_same_owner_for_all_enabled_scopes(self):
        env = settings()
        for index, scope in enumerate(("COMMERCIAL", "OFFER_ECONOMICS")):
            env.update({check.PREFIX + scope + "_ENABLED": "1",
                        check.PREFIX + scope + "_OWNER_ID": OWNER,
                        check.PREFIX + scope + "_KEY_ID": "fixture-scope-" + str(index),
                        check.PREFIX + scope + "_KEY_HEX": bytes([index + 1] * 32).hex()})
        self.assertTrue(check.check_configuration(env)["config_valid"])
        env["AMASI_WHATSAPP_COMMERCIAL_OWNER_ID"] = "other-fixture-owner"
        self.assertIn("scope_owners_do_not_match", check.check_configuration(env)["issues"])

    def test_offline_cli_never_probes_and_does_not_print_private_values(self):
        output, transport = io.StringIO(), mock.Mock()
        code = check.main([], environ=settings(), transport=transport, stdout=output)
        self.assertEqual(code, 0)
        transport.assert_not_called()
        result = json.loads(output.getvalue())
        self.assertEqual(result["state"], "not_probed")
        for private in (OWNER, KEY.hex(), KEY.decode(), KEY_ID, "fixture.invalid"):
            self.assertNotIn(private, output.getvalue())

    def test_missing_product_ids_never_choose_a_live_product(self):
        for ids in ([], ["0"], ["001"], ["1.2"], ["$where"], ["1"] * 2,
                    ["1", "2", "3", "4", "5", "6"], ["9" * 17], [True]):
            transport = mock.Mock()
            result = probe(transport, ids)
            self.assertEqual(result["state"], "probe_input_invalid")
            transport.assert_not_called()

    def test_argument_errors_and_exceptions_never_echo_values(self):
        for args in (["--secret-key", KEY.hex()], ["--product-id", OWNER]):
            out = io.StringIO()
            self.assertEqual(check.main(args, environ=settings(), stdout=out), 2)
            self.assertNotIn(KEY.hex(), out.getvalue())
            self.assertNotIn(OWNER, out.getvalue())
        for exc in (RuntimeError(KEY.hex()), check.SafeProblem("privateplaintextcredential")):
            result = probe(mock.Mock(side_effect=exc))
            text = json.dumps(result)
            self.assertNotIn(str(exc), text)
            self.assertFalse(result["data_ready"])


@unittest.skipUnless(importlib.util.find_spec("dotenv") is not None, "python-dotenv optional")
class EnvironmentFileTests(OfflineCase):
    def test_dotenv_disabled_matches_server_and_never_reads_file(self):
        env = settings(PYTHON_DOTENV_DISABLED="YES")
        with mock.patch.object(check.os, "open", side_effect=AssertionError("file must not be read")):
            loaded, conflict = check.load_environment(env, "/nonexistent/private.env")
        self.assertTrue(check.check_configuration(loaded)["config_valid"])
        self.assertFalse(conflict)
        out = io.StringIO()
        self.assertEqual(check.main(["--env-file", "/nonexistent/private.env"], environ=env, stdout=out), 0)
        self.assertIn("env_file_disabled_by_process", json.loads(out.getvalue())["issues"])
        self.assertNotIn("private.env", out.getvalue())

    def test_process_environment_wins_including_interpolation_and_reports_conflict(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "fixture.env"
            path.write_text("BASE=file-value\n"
                            "AMASI_WHATSAPP_PRODUCT_COMMERCIAL_OWNER_ID=${BASE}\n"
                            "AMASI_WHATSAPP_PRODUCT_COMMERCIAL_ENABLED=0\n"
                            "UNRELATED_SECRET=never-return-this\n", encoding="utf-8")
            path.chmod(0o600)
            env = settings(BASE=OWNER)
            del env["AMASI_WHATSAPP_PRODUCT_COMMERCIAL_OWNER_ID"]
            before = dict(env)
            loaded, conflict = check.load_environment(env, path)
            self.assertTrue(conflict)
            self.assertEqual(loaded["AMASI_WHATSAPP_PRODUCT_COMMERCIAL_ENABLED"], "1")
            self.assertEqual(loaded["AMASI_WHATSAPP_PRODUCT_COMMERCIAL_OWNER_ID"], OWNER)
            self.assertNotIn("UNRELATED_SECRET", loaded)
            self.assertEqual(env, before)
            self.assertNotIn("UNRELATED_SECRET", os.environ)

    def test_file_never_executes_shell_and_missing_dependency_is_safe(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "fixture.env"
            path.write_text("UNRELATED_SECRET=$(do-not-run)\n", encoding="utf-8")
            path.chmod(0o600)
            env, conflict = check.load_environment(settings(), path)
            self.assertTrue(check.check_configuration(env)["config_valid"])
            self.assertFalse(conflict)
            with mock.patch.dict(sys.modules, {"dotenv.parser": None}):
                with self.assertRaisesRegex(check.SafeProblem, "env_file_requires_python_dotenv"):
                    check.load_environment(settings(), path)

    def test_symlink_world_write_and_parse_error_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path, link = Path(folder) / "fixture.env", Path(folder) / "link.env"
            path.write_text("valid=value\n", encoding="utf-8")
            path.chmod(0o600)
            link.symlink_to(path)
            with self.assertRaises(check.SafeProblem):
                check.load_environment(settings(), link)
            path.chmod(0o666)
            with self.assertRaises(check.SafeProblem):
                check.load_environment(settings(), path)
            path.chmod(0o600)
            path.write_text("broken='unterminated\n", encoding="utf-8")
            with self.assertRaisesRegex(check.SafeProblem, "env_file_parse_failed"):
                check.load_environment(settings(), path)


class PublishedServiceTests(OfflineCase):
    def test_real_signature_and_cache_projection_are_accepted_with_no_business_write(self):
        transport = ServiceTransport(document())
        result = probe(transport)
        self.assertTrue(result["route_authenticated"])
        self.assertTrue(result["contract_valid"])
        self.assertTrue(result["data_ready"])
        self.assertEqual(result["useful_product_count"], 1)
        self.assertEqual(len(transport.collection.reads), 1)
        self.assertEqual(transport.collection.writes, [])
        self.assertEqual(len(transport.seen), 1)
        url, body, headers, timeout = transport.calls[0]
        self.assertEqual(url, "https://mezansalla.com/api/internal/whatsapp/product-commercial/read")
        self.assertEqual(body, b'{"action":"read","product_ids":["123"]}')
        self.assertEqual(timeout, 10)
        self.assertEqual(set(headers) & {"owner_id", "owner"}, set())
        self.assertNotIn(OWNER.encode(), body)
        self.assertNotIn(PID, json.dumps(result))

    def test_five_ids_are_bounded_and_missing_ids_are_partial_not_auth_failure(self):
        transport = ServiceTransport(document())
        result = probe(transport, ["123", "456", "789", "987", "654"])
        self.assertTrue(result["route_authenticated"])
        self.assertTrue(result["contract_valid"])
        self.assertFalse(result["data_ready"])
        self.assertEqual(result["state"], "authenticated_partial_coverage")
        self.assertEqual(result["covered_product_count"], 2)
        self.assertEqual(result["missing_product_count"], 3)
        self.assertEqual(result["unknown_only_product_count"], 1)
        self.assertLessEqual(len(transport.calls[0][1]), 256)

    def test_unavailable_and_rate_limit_are_authenticated_but_not_ready(self):
        for transport in (ServiceTransport(), ServiceTransport(document(), rate=False)):
            result = probe(transport)
            self.assertTrue(result["route_authenticated"])
            self.assertTrue(result["contract_valid"])
            self.assertFalse(result["data_ready"])
            self.assertEqual(result["state"], "authenticated_data_unavailable")
            self.assertEqual(result["missing_product_count"], 1)

    def test_all_unknown_history_row_is_not_useful_evidence(self):
        result = probe(ServiceTransport(document()), ["456"])
        self.assertTrue(result["route_authenticated"])
        self.assertTrue(result["coverage_complete"])
        self.assertFalse(result["data_ready"])
        self.assertEqual(result["unknown_only_product_count"], 1)

    def test_inventory_only_matrix_including_unknown_zero_age_and_expiry(self):
        for signal in ("observed_positive", "observed_zero", "unknown"):
            row = document()
            row["history_as_of"] = None
            row["catalog_stock"] = {
                "inventory_generation": "fixture-inventory", "as_of": NOW,
                "products": {PID: signal},
                "age_by_product": {PID: {"weighted_age_days": "10.8", "oldest_available_lot_days": 20}}}
            result = probe(ServiceTransport(row))
            self.assertTrue(result["contract_valid"], signal)
            self.assertEqual(result["data_ready"], signal != "unknown")
            row["catalog_stock"]["as_of"] = NOW - timedelta(minutes=11)
            result = probe(ServiceTransport(row))
            self.assertTrue(result["response_envelope_fresh"])
            self.assertTrue(result["route_authenticated"])
            self.assertFalse(result["data_ready"])

    def test_dashboard_independent_windows_and_stock_are_accepted(self):
        row = document()
        row["history_as_of"] = None
        for days, margin in ((7, "positive"), (30, "unknown"), (90, "negative")):
            row["dashboard_" + str(days)] = {
                "generation": "fixture-dash-" + str(days), "window_days": days,
                "as_of": NOW, "products": {PID: {"reported_volume_observed": True,
                                                   "reported_product_margin": margin}}}
        row["dashboard_stock"] = {
            "inventory_generation": "fixture-inventory", "dashboard_generation": "fixture-dash-30",
            "as_of": NOW, "products": {PID: "observed_positive"},
            "age_by_product": {PID: {"weighted_age_days": "3.2", "oldest_available_lot_days": 5}}}
        result = probe(ServiceTransport(row))
        self.assertTrue(result["contract_valid"])
        self.assertTrue(result["data_ready"])

    def test_coherent_unknown_window_can_have_independent_reported_30d_margin(self):
        row = document()
        row["dashboard_30"] = {
            "generation": "fixture-dash-30", "window_days": 30, "as_of": NOW,
            "products": {"456": {"reported_volume_observed": True, "reported_product_margin": "positive"}}}
        result = probe(ServiceTransport(row), ["456"])
        self.assertTrue(result["contract_valid"])
        self.assertTrue(result["data_ready"])

    def test_stale_sources_cannot_be_made_ready_by_fresh_response_time(self):
        row = document()
        row["history_as_of"] = NOW - timedelta(days=1)
        result = probe(ServiceTransport(row))
        self.assertTrue(result["response_envelope_fresh"])
        self.assertTrue(result["route_authenticated"])
        self.assertFalse(result["data_ready"])
        self.assertEqual(result["source_freshness"], "enforced_by_service_projection_not_response_as_of")

    def test_replay_wrong_secret_and_cross_path_fail_real_authentication(self):
        transport = ServiceTransport(document())
        self.assertTrue(probe(transport, nonce_factory=lambda: NONCE)["data_ready"])
        replay = probe(transport, nonce_factory=lambda: NONCE)
        self.assertFalse(replay["route_authenticated"])
        self.assertEqual(len(transport.collection.reads), 1)
        result = probe(ServiceTransport(document(), secret=b"x" * 32))
        self.assertIn("route_authentication_rejected", result["issues"])
        for mutation in ("body", "path"):
            target = ServiceTransport(document())
            def tamper(**kwargs):
                if mutation == "body":
                    kwargs["body"] += b" "
                else:
                    kwargs["url"] = check.ORIGIN + "/api/internal/whatsapp/commercial-summary/read"
                return target(**kwargs)
            result = probe(tamper)
            self.assertFalse(result["route_authenticated"])
            self.assertEqual(target.collection.reads, [])


class ResponseContractTests(OfflineCase):
    def test_dashboard_evidence_and_trend_must_match_published_projection(self):
        def dashboard(value):
            row = value["products"][0]
            row.update(sales_history_basis="dashboard_financial_cohort_not_paid_net",
                       recent_sales_rate="unknown", physical_stock_signal="unknown",
                       observed_sales_windows={"7": "unknown", "30": "unknown", "90": "unknown"})
            return row

        def impossible_margin(value):
            dashboard(value)["reported_30d_margin_before_other_costs"] = "positive"

        def impossible_trend(value):
            row = dashboard(value)
            row.update(observed_sales_windows={"7": "observed", "30": "observed", "90": "unknown"},
                       recent_sales_rate="higher_recent_rate", reported_30d_margin_before_other_costs="positive",
                       history_observation_basis="independent_completed_windows_not_common_revision",
                       reported_margin_before_other_costs_by_window={"7": "positive", "30": "positive"})

        def incomplete_window_margins(value):
            row = dashboard(value)
            row.update(observed_sales_windows={"7": "observed", "30": "observed", "90": "unknown"},
                       reported_30d_margin_before_other_costs="positive",
                       history_observation_basis="independent_completed_windows_not_common_revision",
                       reported_margin_before_other_costs_by_window={"7": "positive"})

        for change in (impossible_margin, impossible_trend, incomplete_window_margins, dashboard):
            result = probe(changed_response(change))
            self.assertFalse(result["contract_valid"])
            self.assertFalse(result["data_ready"])

    def test_digest_schema_and_extra_private_envelope_fields_are_rejected(self):
        cases = [lambda x: x.update(request_digest="0" * 64),
                 lambda x: x.update(schema="other-schema"),
                 lambda x: x.update(owner_id=OWNER)]
        for change in cases:
            result = probe(changed_response(change))
            self.assertFalse(result["contract_valid"])
            self.assertFalse(result["data_ready"])
            self.assertNotIn(OWNER, json.dumps(result))

    def test_response_envelope_freshness_bounds_and_invalid_times(self):
        cases = [((NOW - timedelta(seconds=301)).isoformat(), "response_envelope_stale"),
                 ((NOW + timedelta(seconds=31)).isoformat(), "response_envelope_stale"),
                 (NOW.replace(tzinfo=None).isoformat(), "response_time_invalid"),
                 ("tomorrow", "response_time_invalid")]
        for value, expected in cases:
            result = probe(changed_response(lambda x: x.update(as_of=value)))
            self.assertFalse(result["data_ready"])
            self.assertIn(expected, result["issues"])

    def test_capability_booleans_extra_cost_fields_and_impossible_stock_age_rejected(self):
        changes = [{"can_commit_offer": True}, {"can_commit_offer": 0}, {"profit_verified": True},
                   {"saleability_verified": True}, {"reported_cost_sar": "999.00"},
                   {"observed_stock_age_days": True, "stock_age_basis": "original_posted_intake_weighted_available_units"},
                   {"observed_stock_age_days": 36501, "stock_age_basis": "original_posted_intake_weighted_available_units"},
                   {"physical_stock_signal": {"unsafe": "value"}},
                   {"observed_sales_windows": {"7": "observed", "30": "unknown"}}]
        for changeset in changes:
            result = probe(changed_response(lambda x: x["products"][0].update(changeset)))
            self.assertFalse(result["data_ready"])
            self.assertFalse(result["contract_valid"])
            self.assertNotIn("999.00", json.dumps(result))

    def test_foreign_or_duplicate_product_ids_fail_but_subsets_are_valid(self):
        foreign = probe(changed_response(lambda x: x["products"][0].update(product_id="987")))
        self.assertIn("response_product_coverage_invalid", foreign["issues"])
        duplicate = probe(changed_response(lambda x: x["products"].append(copy.deepcopy(x["products"][0]))),
                          ["123", "789"])
        self.assertIn("response_product_coverage_invalid", duplicate["issues"])
        partial = probe(ServiceTransport(document()), ["123", "789"])
        self.assertTrue(partial["contract_valid"])
        self.assertFalse(partial["coverage_complete"])

    def test_duplicate_json_keys_nan_html_and_large_responses_fail_closed(self):
        malformed = [b'{"schema":"a","schema":"b"}', b'{"value":NaN}', b'[{"value":Infinity}]',
                     b'<html>private fixture page</html>', b'[]', b'"text"', b'\xff',
                     b' ' * (check.MAX_RESPONSE_BYTES + 1)]
        for body in malformed:
            result = probe(lambda **kw: check.HTTPResult(200, {"Content-Type": "application/json",
                                                               "Cache-Control": "no-store"}, body))
            self.assertFalse(result["contract_valid"])
            self.assertFalse(result["data_ready"])
            self.assertNotIn("private fixture page", json.dumps(result))

    def test_content_type_cache_policy_and_status_are_not_success(self):
        cases = [(200, {"Content-Type": "text/html", "Cache-Control": "no-store"}),
                 (200, {"Content-Type": "application/json"}),
                 (301, {"Location": "https://credential-capture.invalid/"}),
                 (401, {}), (403, {}), (404, {}), (500, {})]
        for status, headers in cases:
            result = probe(lambda **kw: check.HTTPResult(status, headers, b"private response"))
            self.assertFalse(result["data_ready"])
            self.assertFalse(result["route_authenticated"])
            self.assertNotIn("private response", json.dumps(result))

    def test_default_transport_rejects_redirect_and_unapproved_destination(self):
        with self.assertRaisesRegex(check.SafeProblem, "redirect_rejected"):
            check._NoRedirect().redirect_request(None, None, 302, "", {}, "https://fixture.invalid")
        with self.assertRaisesRegex(check.SafeProblem, "destination_rejected"):
            check._https_transport(url="https://fixture.invalid", body=b"", headers={}, timeout=10)
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.geturl.return_value = check.URL
        response.status = 200
        response.headers = {"Content-Type": "application/json"}
        response.read.return_value = b"x" * (check.MAX_RESPONSE_BYTES + 1)
        opener = mock.Mock()
        opener.open.return_value = response
        with mock.patch.object(check.urllib.request, "build_opener", return_value=opener) as build:
            with self.assertRaisesRegex(check.SafeProblem, "response_too_large"):
                check._https_transport(url=check.URL, body=b"{}", headers={}, timeout=10)
            handlers = build.call_args.args
            https = next(x for x in handlers if isinstance(x, check.urllib.request.HTTPSHandler))
            self.assertTrue(https._context.check_hostname)
            self.assertEqual(https._context.verify_mode, check.ssl.CERT_REQUIRED)
            proxy = next(x for x in handlers if isinstance(x, check.urllib.request.ProxyHandler))
            self.assertEqual(proxy.proxies, {})
            response.read.assert_called_once_with(check.MAX_RESPONSE_BYTES + 1)

    def test_cli_authentication_without_data_exits_three_and_prints_only_summary(self):
        out = io.StringIO()
        # Use a current service clock because CLI deliberately exposes no clock override.
        transport = ServiceTransport(clock=check.datetime.now(check.timezone.utc))
        code = check.main(["--probe", "--product-id", PID], environ=settings(), transport=transport, stdout=out)
        self.assertEqual(code, 3)
        result = json.loads(out.getvalue())
        self.assertTrue(result["route_authenticated"])
        self.assertFalse(result["data_ready"])
        for private in (PID, OWNER, KEY_ID, KEY.hex(), "request_digest"):
            self.assertNotIn(private, out.getvalue())


if __name__ == "__main__":
    unittest.main()
