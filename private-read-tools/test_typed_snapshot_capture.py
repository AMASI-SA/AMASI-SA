"""Synthetic-only snapshot, privacy, source identity and file boundary tests."""
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zlib

from bson import BSON, Binary, Decimal128, Int64, ObjectId, Timestamp, json_util
from pymongo.errors import OperationFailure

import typed_snapshot_capture as c

OWNER = "synthetic-owner"
URI = "mongodb://synthetic:NOT_A_REAL_SECRET@database.example.invalid/?tls=true"
POINT = Timestamp(1900000000, 7)


def packed_state():
    fields = {"facts": [{"amount": Decimal128("9007199254740993.01"),
                        "native_id": ObjectId("00112233445566778899aabb")}],
              "provider_fee_inputs": {"statement_payment_events": {"synthetic": {"fee": "2.00"}}}}
    data = BSON.encode({"owner_id": OWNER, "fields": fields})
    return {"_id": OWNER, "owner_id": OWNER, "revision": 3, "status": "active",
        "started_at": "2026-11-01T00:00:00+00:00", "engine": {"as_of": "2026-11-29",
            **{key: dict(c.PACKET_MARK) for key in fields}},
        c.PACKET: {"version": 1, "fields": sorted(fields), "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(), "data": Binary(zlib.compress(data))}}


def order(number, day="2026-11-24"):
    return {"_id": "order-" + str(number), "user_id": OWNER, "order_number": number,
        "order_date": day, "currency": "SAR", "total_amount": Decimal128("100.01"),
        "raw_by_source": {"salla_direct": {"payment_methods": [
            {"name": "wallet", "amount": "20"}, {"name": "mada", "amount": "80.01"}]}}}


def fixture():
    return {c.STATE: [packed_state()], "unified_orders": [order("1001"), order(1002, "2026-11-29")],
        "settings": [{"_id": ObjectId("10112233445566778899aabb"), "user_id": OWNER,
            "payment_methods": [], "updated_at": datetime(2026, 11, 28, 1, 2, 3, tzinfo=timezone.utc)}]}


def matches(row, query):
    for key, wanted in query.items():
        actual = row.get(key)
        if isinstance(wanted, dict):
            for op, value in wanted.items():
                if op == "$in" and not any(type(actual) is type(v) and actual == v for v in value):
                    return False
                if op == "$gte" and (actual is None or actual < value):
                    return False
                if op == "$lte" and (actual is None or actual > value):
                    return False
        elif type(actual) is not type(wanted) or actual != wanted:
            return False
    return True


class FakeCursor:
    def __init__(self, client, name, query, rows):
        self.client, self.name, self.query, self.rows = client, name, query, rows
        self.maximum = None
        self.closed = False

    def limit(self, maximum):
        self.maximum = maximum
        return self

    def __iter__(self):
        client = self.client
        concern = {"level": "snapshot"}
        if client.finds:
            concern["atClusterTime"] = POINT
        if client.defect == "read_concern":
            concern = {"level": "majority"}
        client.finds.append((self.name, deepcopy(self.query)))
        command = {"find": self.name, "filter": deepcopy(self.query), "readConcern": concern}
        client.listener.started(SimpleNamespace(command_name="find", command=command, database_name=client.database))
        if client.defect == "auth":
            client.listener.failed(SimpleNamespace(command_name="find"))
            raise OperationFailure("synthetic secret " + URI, code=18)
        if client.defect == "snapshot_unsupported":
            client.listener.failed(SimpleNamespace(command_name="find"))
            raise OperationFailure("synthetic unsupported snapshot " + URI, code=246)
        point = Timestamp(1900000001, 1) if client.defect == "changed_timestamp" and len(client.finds) == 2 else POINT
        cursor = {} if client.defect == "missing_timestamp" else {"atClusterTime": point}
        client.listener.succeeded(SimpleNamespace(command_name="find", reply={"cursor": cursor}))
        if client.defect == "unexpected_command":
            client.listener.started(SimpleNamespace(command_name="insert", command={}, database_name=client.database))
        rows = self.rows if self.maximum is None else self.rows[:self.maximum]
        for index, row in enumerate(rows):
            if client.defect == "cursor_failure" and self.name == "unified_orders" and index == 1:
                client.listener.failed(SimpleNamespace(command_name="getMore"))
                raise RuntimeError("synthetic driver failed " + URI)
            yield deepcopy(row)

    def close(self):
        self.closed = True


class FakeCollection:
    def __init__(self, client, name):
        self.client, self.name = client, name
    def find(self, query, *, session, max_time_ms):
        if session is not self.client.session or not session.entered:
            raise AssertionError("session missing")
        rows = [row for row in self.client.data.get(self.name, []) if matches(row, query)]
        if self.client.defect == "foreign_owner" and self.name == "settings":
            rows = [{"_id": "foreign", "user_id": "another-owner"}]
        cursor = FakeCursor(self.client, self.name, deepcopy(query), rows)
        self.client.cursors.append(cursor)
        return cursor


class FakeDatabase:
    def __init__(self, client):
        self.client = client
    def __getitem__(self, name):
        return FakeCollection(self.client, name)


class FakeSession:
    def __init__(self):
        self.entered = self.closed = False
    def __enter__(self):
        self.entered = True
        return self
    def __exit__(self, *args):
        self.closed = True
        self.entered = False


class FakeClient:
    def __init__(self, data, defect, uri, kwargs):
        if uri != URI:
            raise AssertionError("unexpected synthetic input")
        self.data, self.defect, self.kwargs = deepcopy(data), defect, kwargs
        self.listener = kwargs["event_listeners"][0]
        self.finds, self.cursors, self.session_calls = [], [], []
        self.session, self.closed, self.database = FakeSession(), False, None
    def __getitem__(self, database):
        self.database = database
        return FakeDatabase(self)
    def start_session(self, **kwargs):
        self.session_calls.append(kwargs)
        return self.session
    def close(self):
        self.closed = True


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.checkout = self.root / "checkout"
        self.checkout.mkdir()
        subprocess.run(["git", "init", "-q", str(self.checkout)], check=True, capture_output=True)
        (self.checkout / "source.txt").write_text("synthetic source\n")
        subprocess.run(["git", "-C", str(self.checkout), "add", "source.txt"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(self.checkout), "-c", "user.name=Synthetic", "-c",
            "user.email=synthetic@example.invalid", "commit", "-qm", "synthetic"], check=True, capture_output=True)
        self.source = subprocess.check_output(["git", "-C", str(self.checkout), "rev-parse", "HEAD"], text=True).strip()
        self.output = self.root / "output"
        self.output.mkdir(mode=0o700)
        self.config = c.CaptureConfig(database="synthetic_database", owner_id=OWNER,
            source_sha=self.source, checkout=self.checkout, output_dir=self.output)
        self.clients = []

    def tearDown(self):
        self.temporary.cleanup()

    def run_capture(self, data=None, defect=None, config=None, uri=URI):
        data = fixture() if data is None else data
        def factory(value, **kwargs):
            client = FakeClient(data, defect, value, kwargs)
            self.clients.append(client)
            return client
        with patch.object(c, "MongoClient", side_effect=factory):
            return c.capture(uri, config or self.config)

    def failure(self):
        self.assertFalse((self.output / "typed_snapshot.json").exists())
        path = self.output / "failure.json"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        result = json.loads(path.read_text())
        self.assertEqual(set(result), {"failure_code", "collection"})
        self.assertIn(result["failure_code"], c.FAILURE_CODES)
        self.assertNotIn("NOT_A_REAL_SECRET", path.read_text())
        return result

    def test_lossless_full_state_and_bson_types_with_real_snapshot_evidence(self):
        original = fixture()
        original[c.STATE][0]["engine"]["nested_authority"] = {
            "z_last_alphabetically": {"z": Int64(7), "a": Binary(b"\x00\xff\x01", subtype=128)},
            "a_first_alphabetically": [{"z": Int64(2), "a": {"y": 3, "b": 4}}],
        }
        receipt = self.run_capture(original)
        self.assertEqual(set(receipt), {"source_git_sha", "snapshot_read_concern", "collections", "documents", "bytes", "sha256"})
        path = self.output / "typed_snapshot.json"
        payload = path.read_bytes()
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(receipt["sha256"], hashlib.sha256(payload).hexdigest())
        self.assertEqual(receipt["bytes"], len(payload))
        self.assertNotIn(URI.encode(), payload)
        bundle = json.loads(payload)
        self.assertEqual(bundle["metadata"]["capture_kind"], "mongodb_readonly_snapshot")
        self.assertTrue(bundle["metadata"]["atomic_snapshot"])
        stored = bundle["collections"][c.STATE][0]["documents"][0]["value"]
        decoded = json_util.loads(json.dumps(stored))
        # BSON nested equality and application hashes can depend on field
        # order. Canonical EJSON must retain both type and insertion order.
        self.assertEqual(BSON.encode(decoded), BSON.encode(original[c.STATE][0]))
        self.assertEqual(decoded[c.PACKET]["data"], bytes(original[c.STATE][0][c.PACKET]["data"]))
        nested = decoded["engine"]["nested_authority"]
        self.assertEqual(list(nested), ["z_last_alphabetically", "a_first_alphabetically"])
        self.assertEqual(list(nested["z_last_alphabetically"]), ["z", "a"])
        self.assertIs(type(nested["z_last_alphabetically"]["z"]), Int64)
        self.assertEqual(nested["z_last_alphabetically"]["a"].subtype, 128)
        settings = bundle["collections"]["settings"][0]["documents"][0]["value"]
        self.assertEqual(settings, c.typed(original["settings"][0]))
        self.assertEqual(BSON.encode(json_util.loads(json.dumps(settings))), BSON.encode(original["settings"][0]))
        proof = bundle["metadata"]["snapshot_evidence"]
        self.assertEqual(proof["selected_at_cluster_time"], {"$timestamp": {"t": POINT.time, "i": POINT.inc}})
        self.assertEqual(proof["read_count"], len(bundle["capture_manifest"]))
        self.assertEqual(proof["manifest_sha256"], hashlib.sha256(c.canonical(bundle["capture_manifest"]).encode()).hexdigest())
        self.assertEqual(proof["read_outcomes"], {"failed": 0, "succeeded": proof["read_count"]})
        client = self.clients[0]
        self.assertEqual(client.session_calls, [{"snapshot": True, "causal_consistency": False}])
        self.assertTrue(client.closed and client.session.closed and all(cur.closed for cur in client.cursors))
        self.assertFalse(client.kwargs["retryWrites"])
        self.assertFalse(client.kwargs["retryReads"])

    def test_fixed_manifest_preserves_week_and_full_owner_authority(self):
        specs = dict(c.build_manifest(self.config, fixture()["unified_orders"]))
        self.assertEqual(specs[c.STATE], {"_id": OWNER, "owner_id": OWNER})
        self.assertEqual(specs[c.STATEMENTS], {"owner_id": OWNER})
        for name in ("mezan_products_v2", "analyses", "settlement_entries", "settlement_files",
                     "operating_recurring_invoices_v2", "mezan_snapchat_sync_runs_v2"):
            self.assertEqual(specs[name], {"user_id": OWNER})
        self.assertEqual(specs["unified_orders"]["order_date"], {"$gte": "2026-11-23", "$lte": "2026-11-29"})
        self.assertEqual(set(specs["order_payment_transactions_v2"]["order_number"]["$in"]), {1001, "1001", 1002, "1002"})
        self.assertIn("mezan_snapchat_manual_spend_snapshots_v2", specs)
        self.assertNotIn("users", specs)
        self.assertNotIn("credentials", specs)

    def test_unrelated_week_rows_are_not_captured(self):
        data = fixture()
        data["unified_orders"].extend([order("old", "2026-11-22"), order("later", "2026-11-30")])
        self.run_capture(data)
        bundle = json.loads((self.output / "typed_snapshot.json").read_text())
        self.assertEqual(bundle["collections"]["unified_orders"][0]["expected_count"], 2)

    def test_manual_snapshot_period_scope_preserves_job_publication_inputs(self):
        data = fixture()
        name = "mezan_snapchat_manual_spend_snapshots_v2"
        rows = [{"_id": f"{job}:synthetic-account", "user_id": OWNER, "scope": "snapchat_spend_only",
                 "date_from": "2026-11-23", "date_to": "2026-11-29", "job_id": job,
                 "ad_account_id": "synthetic-account", "hours": [{"z": Int64(1), "a": Binary(b"hour", 128)}]}
                for job in ("published-job", "unpublished-job")]
        data[name] = rows + [{**deepcopy(rows[0]), "_id": "other-period", "date_to": "2026-11-30"}]
        self.assertTrue(self.run_capture(data))
        captured = json.loads((self.output / "typed_snapshot.json").read_text())["collections"][name][0]
        self.assertEqual(captured["scope"], {"user_id": OWNER, "scope": "snapchat_spend_only",
                         "date_from": "2026-11-23", "date_to": "2026-11-29"})
        self.assertEqual(captured["expected_count"], 2)
        decoded = [json_util.loads(json.dumps(row["value"])) for row in captured["documents"]]
        self.assertEqual([BSON.encode(row) for row in decoded], [BSON.encode(row) for row in rows])

    def test_payment_adjustment_date_only_upper_day_is_inclusive(self):
        data = fixture()
        name = "payment_adjustments"
        data[name] = [{"_id": day, "user_id": OWNER, "adjusted_at": day}
                      for day in ("2026-11-22", "2026-11-23", "2026-11-29", "2026-11-30")]
        self.assertTrue(self.run_capture(data))
        captured = json.loads((self.output / "typed_snapshot.json").read_text())["collections"][name][0]
        self.assertEqual(captured["scope"]["adjusted_at"], {"$gte": "2026-11-23", "$lte": "2026-11-29"})
        self.assertEqual([row["value"]["adjusted_at"] for row in captured["documents"]],
                         ["2026-11-23", "2026-11-29"])

    def test_stale_or_changed_source_fails_before_connection(self):
        (self.checkout / "source.txt").write_text("changed\n")
        self.assertEqual(self.run_capture(), {})
        self.assertEqual(self.clients, [])
        self.assertEqual(self.failure()["failure_code"], "capture_source_not_clean_and_pinned")

    def test_string_paths_from_private_config_are_supported(self):
        config = replace(self.config, checkout=str(self.checkout), output_dir=str(self.output))
        self.assertTrue(self.run_capture(config=config))

    def test_public_database_period_and_arbitrary_filter_are_rejected(self):
        for update in ({"database": "admin"}, {"from_date": "2026-11-22"}, {"owner_id": " padded "},
                       {"max_total_documents": True}, {"filters": {"query": "{}"}}):
            with self.subTest(update=update):
                self.assertEqual(self.run_capture(config=replace(self.config, **update)), {})
        self.assertEqual(self.clients, [])

    def test_loopback_plaintext_and_disabled_tls_validation_are_rejected(self):
        for uri in ("mongodb://synthetic@localhost/test", URI + "&tlsInsecure=true",
                    URI + "&tlsAllowInvalidCertificates=true", URI + "&tls=false", URI + "\n"):
            with self.subTest(uri_kind=uri.split("?")[0].split(":")[0]):
                self.assertEqual(self.run_capture(uri=uri), {})
        self.assertEqual(self.clients, [])

    def test_local_credential_files_and_ambient_auth_never_reach_driver(self):
        options = ["tlsCertificateKeyFile=/synthetic.pem", "tlsCertificateKeyFilePassword=synthetic",
                   "tlsCAFile=/synthetic-ca.pem", "tlsCRLFile=/synthetic.crl",
                   "ssl_certfile=/synthetic.pem", "ssl_keyfile=/synthetic.key",
                   "ssl_ca_certs=/synthetic-ca.pem", "ssl_crlfile=/synthetic.crl",
                   "ssl_pem_passphrase=synthetic", "authMechanismProperties=ENVIRONMENT:azure",
                   "gssapiServiceName=synthetic", "authSource=%24external"]
        options += ["authMechanism=" + mechanism for mechanism in
                    ("MONGODB-AWS", "GSSAPI", "MONGODB-X509", "MONGODB-OIDC", "PLAIN")]
        for option in options:
            with self.subTest(option_name=option.split("=")[0]):
                self.assertEqual(self.run_capture(uri=URI + "&" + option), {})
        self.assertEqual(self.run_capture(uri="mongodb+srv://database.example.invalid/"), {})
        self.assertEqual(self.clients, [])

    def test_revocation_bypass_and_ambiguous_security_options_are_rejected(self):
        for option in ("tlsDisableCertificateRevocationCheck=true", "tlsDisableOCSPEndpointCheck=true",
                       "TLS=true", "authMechanism=SCRAM-SHA-256&AuthMechanism=MONGODB-AWS",
                       "replicaSet=synthetic;tlsCertificateKeyFile=/synthetic.pem"):
            with self.subTest(option_name=option.split("=")[0]):
                self.assertEqual(self.run_capture(uri=URI + "&" + option), {})
        self.assertEqual(self.clients, [])

    def test_uri_supplied_default_and_scram_auth_are_supported_without_local_files(self):
        for option in ("", "&authMechanism=DEFAULT", "&authMechanism=SCRAM-SHA-1",
                       "&authMechanism=SCRAM-SHA-256&authSource=admin",
                       "&tlsDisableCertificateRevocationCheck=false&tlsDisableOCSPEndpointCheck=false"):
            c._validate_uri(URI + option)
        c._validate_uri("mongodb+srv://synthetic:NOT_A_REAL_SECRET@database.example.invalid/")

    def test_wrong_owner_or_fence_rows_cannot_be_accepted_as_state(self):
        data = fixture()
        data[c.STATE] = [{"_id": OWNER, "owner_id": OWNER, "revision": 4, "version": 5}]
        self.assertEqual(self.run_capture(data), {})
        self.assertEqual(self.failure()["failure_code"], "capture_critical_state_schema_invalid")
        self.assertEqual(len(self.clients[0].finds), 1)

    def test_missing_packed_state_cannot_be_synthetic_initial_state(self):
        data = fixture(); del data[c.STATE][0][c.PACKET]
        self.assertEqual(self.run_capture(data), {})
        self.assertEqual(self.failure()["failure_code"], "capture_critical_packed_state_required")

    def test_packet_owner_marker_hash_and_length_are_bound(self):
        for defect in ("owner", "marker", "hash", "length", "trailing"):
            with self.subTest(defect=defect):
                state = packed_state(); packet = state[c.PACKET]
                if defect == "owner":
                    payload = BSON.encode({"owner_id": "foreign", "fields": {"facts": [], "provider_fee_inputs": {}}})
                    packet.update(data=Binary(zlib.compress(payload)), size=len(payload), sha256=hashlib.sha256(payload).hexdigest())
                elif defect == "marker": state["engine"]["facts"] = []
                elif defect == "hash": packet["sha256"] = "0" * 64
                elif defect == "length": packet["size"] += 1
                else: packet["data"] += b"trailing"
                with self.assertRaises(c.CaptureFailure):
                    c.validate_packed_state(state, OWNER)

    def test_foreign_returned_owner_is_fatal(self):
        self.assertEqual(self.run_capture(defect="foreign_owner"), {})
        failed = self.failure()
        self.assertEqual(failed["failure_code"], "capture_returned_owner_or_identity_invalid")
        self.assertEqual(failed["collection"], "settings")

    def test_cursor_failure_is_not_exhausted_empty(self):
        self.assertEqual(self.run_capture(defect="cursor_failure"), {})
        self.assertEqual(self.failure()["collection"], "unified_orders")
        self.assertTrue(self.clients[0].closed)

    def test_row_caps_never_certify_truncated_scope(self):
        self.assertEqual(self.run_capture(config=replace(self.config, max_documents_per_collection=1)), {})
        self.assertEqual(self.failure()["failure_code"], "capture_source_size_limit")

    def test_total_and_encoded_byte_caps_fail_closed(self):
        self.assertEqual(self.run_capture(config=replace(self.config, max_total_documents=1)), {})
        self.assertEqual(self.failure()["failure_code"], "capture_source_size_limit")
        (self.output / "failure.json").unlink()
        self.assertEqual(self.run_capture(config=replace(self.config, max_output_bytes=1024)), {})
        self.assertIn(self.failure()["failure_code"], {"capture_source_size_limit", "capture_encoded_size_limit"})

    def test_duplicate_physical_identity_cannot_merge_rows(self):
        data = fixture(); data["unified_orders"].append(deepcopy(data["unified_orders"][0]))
        self.assertEqual(self.run_capture(data), {})
        self.assertEqual(self.failure()["failure_code"], "capture_duplicate_physical_identity")

    def test_unknown_order_identity_blocks_dependent_slices(self):
        data = fixture(); data["unified_orders"][0]["order_number"] = True
        self.assertEqual(self.run_capture(data), {})
        self.assertEqual(self.failure()["failure_code"], "capture_order_identity_unproved")

    def test_snapshot_requires_server_timestamp_and_actual_read_concern(self):
        for defect in ("read_concern", "missing_timestamp", "changed_timestamp", "unexpected_command"):
            with self.subTest(defect=defect):
                path = self.output / "failure.json"
                if path.exists(): path.unlink()
                self.assertEqual(self.run_capture(defect=defect), {})
                self.assertIn(self.failure()["failure_code"], {"capture_read_audit_failed", "capture_snapshot_evidence_incomplete"})

    def test_auth_and_snapshot_errors_get_only_fixed_private_codes(self):
        for defect, expected in (("auth", "capture_authentication_failed"),
                                 ("snapshot_unsupported", "capture_snapshot_unavailable")):
            with self.subTest(defect=defect):
                path = self.output / "failure.json"
                if path.exists(): path.unlink()
                self.assertEqual(self.run_capture(defect=defect), {})
                self.assertEqual(self.failure()["failure_code"], expected)

    def test_incoming_uri_and_dependency_prints_never_escape(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        def bad_client(*args, **kwargs):
            print(URI)
            import sys
            print(URI, file=sys.stderr)
            raise RuntimeError(URI)
        with patch.object(c, "MongoClient", side_effect=bad_client), patch("sys.stdout", stdout), patch("sys.stderr", stderr):
            result = c.capture(URI, self.config)
        self.assertEqual(result, {})
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), "")
        self.assertEqual(self.failure()["failure_code"], "capture_failed")

    def test_source_credentials_never_reach_capture_file(self):
        data = fixture(); data["settings"][0]["access_token"] = "NOT_A_REAL_SECRET"
        self.assertEqual(self.run_capture(data), {})
        self.assertEqual(self.failure()["failure_code"], "capture_sensitive_source_field")

    def test_private_file_no_overwrite_or_symlink_follow(self):
        target = self.root / "target"
        target.write_text("unchanged")
        (self.output / "typed_snapshot.json").symlink_to(target)
        self.assertEqual(self.run_capture(), {})
        self.assertEqual(target.read_text(), "unchanged")
        self.assertEqual(json.loads((self.output / "failure.json").read_text())["failure_code"], "capture_private_output_failed")

    def test_failure_receipt_is_not_overwritten(self):
        path = self.output / "failure.json"
        path.write_text("previous receipt")
        path.chmod(0o600)
        self.assertEqual(self.run_capture(defect="auth"), {})
        self.assertEqual(path.read_text(), "previous receipt")

    def test_nonprivate_or_symlink_output_and_checkout_output_are_rejected(self):
        self.output.chmod(0o755)
        self.assertEqual(self.run_capture(), {})
        self.output.chmod(0o700)
        link = self.root / "link"; link.symlink_to(self.output, target_is_directory=True)
        self.assertEqual(self.run_capture(config=replace(self.config, output_dir=link)), {})
        self.assertEqual(self.run_capture(config=replace(self.config, output_dir=self.checkout)), {})
        self.assertEqual(self.clients, [])


if __name__ == "__main__":
    unittest.main()
