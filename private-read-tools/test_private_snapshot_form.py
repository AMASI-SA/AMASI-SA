"""Synthetic HTTP/IPC tests; no production connection or credentials."""
import http.client
import json
import os
import pathlib
import re
import socket
import threading
import time
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import patch
from urllib.parse import urlencode

import private_snapshot_form as form


ORIGIN = "https://project.example.invalid"
SYNTHETIC_URI = "mongodb://synthetic:NOT_A_REAL_SECRET@database.example.invalid/test"
RECEIPT = {"source_git_sha": "a" * 40, "snapshot_read_concern": True,
           "collections": 2, "documents": 7, "bytes": 12345, "sha256": "b" * 64}


def successful_capture(uri, config):
    assert uri == SYNTHETIC_URI
    assert config == {"fixed_scope": True}
    # Deliberately hostile dependency diagnostics must be suppressed in child.
    print(uri)
    import sys
    print(uri, file=sys.stderr)
    os.write(1, uri.encode())
    os.write(2, uri.encode())
    return dict(RECEIPT)


def failing_capture(uri, config):
    raise RuntimeError(uri)


def invalid_receipt_capture(uri, config):
    return {**RECEIPT, "uri": uri}


def slow_capture(uri, config):
    time.sleep(30)
    return dict(RECEIPT)


class FormTests(unittest.TestCase):
    def setUp(self):
        self.server = None
        self.thread = None

    def tearDown(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.close_capture()
        if self.thread is not None:
            self.thread.join(timeout=3)

    def start(self, capture=successful_capture):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        config = form.FormConfig(ORIGIN, port, "password", 302, True, time.time())
        self.server = form.CaptureServer(config, {"fixed_scope": True}, capture)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = port

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=4)
        supplied = {"Host": "project.example.invalid"}
        supplied.update(headers or {})
        conn.request(method, path, body=body, headers=supplied)
        response = conn.getresponse()
        result = response.status, dict(response.getheaders()), response.read().decode()
        conn.close()
        return result

    def nonce(self):
        code, headers, body = self.request("GET", "/")
        self.assertEqual(code, 200)
        self.assertIn('type="password"', body)
        self.assertIn('name="mongo_uri"', body)
        self.assertIn("no-store", headers["Cache-Control"])
        self.assertIn("form-action 'self'", headers["Content-Security-Policy"])
        self.assertNotIn("Access-Control-Allow-Origin", headers)
        return re.search(r'name="nonce" value="([^"]+)"', body).group(1)

    def submit(self, nonce, uri=SYNTHETIC_URI, **extra):
        return self.request("POST", "/capture", urlencode({"nonce": nonce, "mongo_uri": uri, **extra}),
                            {"Origin": ORIGIN, "Content-Type": "application/x-www-form-urlencoded"})

    def final_state(self):
        for _ in range(100):
            result = self.request("GET", "/status")
            if self.server.state != "running":
                return result
            time.sleep(0.01)
        self.fail("worker failed to finish")

    def test_bound_loopback_and_successful_single_use_capture(self):
        self.start()
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        nonce = self.nonce()
        code, headers, body = self.submit(nonce)
        self.assertEqual(code, 303)
        self.assertEqual(headers["Location"], "./status")
        self.assertEqual(body, "")
        code, _, body = self.final_state()
        self.assertEqual(code, 200)
        self.assertIn('data-state="succeeded"', body)
        self.assertNotIn(SYNTHETIC_URI, body)
        self.assertNotIn("NOT_A_REAL_SECRET", body)
        self.assertEqual(self.server.receipt, RECEIPT)
        self.assertEqual(self.server.nonce, "")
        self.assertFalse(self.server.worker.is_alive())
        self.assertEqual(self.submit(nonce)[0], 409)

    def test_cross_origin_missing_origin_and_bad_nonce_rejected(self):
        self.start()
        nonce = self.nonce()
        payload = urlencode({"nonce": nonce, "mongo_uri": SYNTHETIC_URI})
        for origin in ("https://attacker.example.invalid", None, ORIGIN + "/"):
            headers = {"Content-Type": "application/x-www-form-urlencoded"}
            if origin is not None:
                headers["Origin"] = origin
            self.assertEqual(self.request("POST", "/capture", payload, headers)[0], 403)
        self.assertEqual(self.submit("incorrect")[0], 403)
        self.assertEqual(self.server.state, "waiting")
        self.assertIsNone(self.server.worker)

    def test_host_query_and_download_surfaces_rejected(self):
        self.start()
        self.assertEqual(self.request("GET", "/", headers={"Host": "attacker.example.invalid"})[0], 404)
        for path in ("/?mongo_uri=NOT_A_REAL_SECRET", "/snapshot.json", "/files", "/../snapshot.json"):
            code, _, body = self.request("GET", path)
            self.assertEqual(code, 404)
            self.assertNotIn("NOT_A_REAL_SECRET", body)

    def test_measured_same_project_proxy_host_preserves_public_origin(self):
        self.start()
        public = "https://vscode-synthetic.preview.emergentagent.com"
        internal = "vscode-synthetic.cluster-9.preview.emergentcf.cloud"
        self.server.form = replace(self.server.form, public_origin=public, proxy_host=internal)
        code, _, body = self.request("GET", "/", headers={"Host": internal})
        self.assertEqual(code, 200)
        nonce = re.search(r'name="nonce" value="([^"]+)"', body).group(1)
        code, _, _ = self.request("POST", "/capture",
            urlencode({"nonce": nonce, "mongo_uri": SYNTHETIC_URI}),
            {"Host": internal, "Origin": public,
             "Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(code, 303)
        self.assertEqual(self.server.state, "running")
        self.assertEqual(self.request("GET", "/", headers={
            "Host": "vscode-synthetic.cluster-8.preview.emergentcf.cloud"})[0], 404)

    def test_proxy_host_never_authorizes_internal_or_cross_origin_submission(self):
        self.start()
        public = "https://vscode-synthetic.preview.emergentagent.com"
        internal = "vscode-synthetic.cluster-9.preview.emergentcf.cloud"
        self.server.form = replace(self.server.form, public_origin=public, proxy_host=internal)
        payload = urlencode({"nonce": self.server.nonce, "mongo_uri": SYNTHETIC_URI})
        for origin in ("https://" + internal, "https://attacker.example.invalid", None):
            headers = {"Host": internal, "Content-Type": "application/x-www-form-urlencoded"}
            if origin is not None:
                headers["Origin"] = origin
            self.assertEqual(self.request("POST", "/capture", payload, headers)[0], 403)
        self.assertIsNone(self.server.worker)
        self.assertEqual(self.server.state, "waiting")

    def test_proxy_host_configuration_requires_exact_same_project_label(self):
        self.start()
        public = "https://vscode-synthetic.preview.emergentagent.com"
        for internal in (
            "vscode-other.cluster-9.preview.emergentcf.cloud",
            "vscode-synthetic.cluster-9.preview.emergentcf.cloud.attacker.invalid",
            "vscode-synthetic.cluster-9.preview.emergentcf.cloud:443",
            "*.preview.emergentcf.cloud", "localhost", "", 123,
        ):
            with self.assertRaises(ValueError):
                replace(self.server.form, public_origin=public, proxy_host=internal).validate()
        with self.assertRaises(ValueError):
            replace(self.server.form,
                proxy_host="vscode-synthetic.cluster-9.preview.emergentcf.cloud").validate()
        self.assertEqual(self.request("GET", "/", headers={
            "Host": "vscode-synthetic.cluster-9.preview.emergentcf.cloud"})[0], 404)

    def test_extra_scope_override_and_duplicate_fields_rejected(self):
        self.start()
        nonce = self.nonce()
        self.assertEqual(self.submit(nonce, query="{}")[0], 400)
        body = urlencode({"nonce": nonce, "mongo_uri": SYNTHETIC_URI}) + "&mongo_uri=second"
        self.assertEqual(self.request("POST", "/capture", body,
                                     {"Origin": ORIGIN, "Content-Type": "application/x-www-form-urlencoded"})[0], 400)
        self.assertIsNone(self.server.worker)

    def test_content_type_and_body_limit(self):
        self.start()
        self.assertEqual(self.request("POST", "/capture", "{}",
                                     {"Origin": ORIGIN, "Content-Type": "application/json"})[0], 400)
        self.assertEqual(self.request("POST", "/capture", "x" * (form.MAX_BODY + 1),
                                     {"Origin": ORIGIN, "Content-Type": "application/x-www-form-urlencoded"})[0], 413)
        self.assertIsNone(self.server.worker)

    def test_non_connection_input_and_control_characters_rejected(self):
        self.start()
        nonce = self.nonce()
        for value in ("", "file:///etc/passwd", "https://example.invalid", SYNTHETIC_URI + "\n", "mongodb://" + "x" * form.MAX_URI):
            self.assertEqual(self.submit(nonce, value)[0], 400)
        self.assertIsNone(self.server.worker)

    def test_expired_form_cannot_start_worker(self):
        self.start()
        nonce = self.nonce()
        self.server.started -= form.IDLE_SECONDS + 1
        self.assertEqual(self.submit(nonce)[0], 409)
        self.assertEqual(self.server.state, "expired")
        self.assertIsNone(self.server.worker)

    def test_proxy_proof_expiry_after_launch_revokes_live_nonce(self):
        self.start()
        nonce = self.nonce()
        checked = time.time() - 899
        self.server.form = replace(self.server.form, auth_checked_at=checked)
        with patch("private_snapshot_form.time.time", return_value=checked + 901):
            self.assertEqual(self.submit(nonce)[0], 409)
        self.assertEqual(self.server.state, "expired")
        self.assertEqual(self.server.nonce, "")
        self.assertIsNone(self.server.worker)

    def test_driver_exception_does_not_reflect_input(self):
        self.start(failing_capture)
        self.assertEqual(self.submit(self.nonce())[0], 303)
        _, _, body = self.final_state()
        self.assertEqual(self.server.state, "failed")
        self.assertNotIn(SYNTHETIC_URI, body)
        self.assertNotIn("RuntimeError", body)
        self.assertIsNone(self.server.receipt)

    def test_receipt_cannot_smuggle_secret_or_record(self):
        self.start(invalid_receipt_capture)
        self.assertEqual(self.submit(self.nonce())[0], 303)
        _, _, body = self.final_state()
        self.assertEqual(self.server.state, "failed")
        self.assertNotIn(SYNTHETIC_URI, body)
        self.assertIsNone(self.server.receipt)

    def test_capture_deadline_terminates_only_owned_child(self):
        self.start(slow_capture)
        self.assertEqual(self.submit(self.nonce())[0], 303)
        self.server.worker_started -= form.CAPTURE_SECONDS + 1
        self.request("GET", "/status")
        self.assertEqual(self.server.state, "failed")
        self.assertFalse(self.server.worker.is_alive())

    def test_proxy_proof_must_be_positive_and_fresh(self):
        good = dict(public_origin=ORIGIN, port=33007, auth_mode="password", unauthenticated_proxy_status=302,
                    same_origin_login_redirect=True, auth_checked_at=time.time())
        for change in ({"auth_mode": "none"}, {"unauthenticated_proxy_status": 200},
                       {"same_origin_login_redirect": False}, {"auth_checked_at": 0},
                       {"public_origin": "http://example.invalid"}, {"public_origin": ORIGIN + "/proxy/1/"}):
            with self.assertRaises(ValueError):
                form.FormConfig(**{**good, **change}).validate()

    def test_receipt_requires_typed_metadata_only(self):
        for change in ({"documents": True}, {"bytes": -1}, {"snapshot_read_concern": False},
                       {"source_git_sha": SYNTHETIC_URI}, {"sha256": "invalid"}):
            with self.assertRaises(ValueError):
                form.safe_receipt({**RECEIPT, **change})

    def test_config_rejects_symlink_and_broad_mode_before_read(self):
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "config.json"
            path.write_text("{}")
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                form.load_private_config(path)
            path.chmod(0o600)
            link = pathlib.Path(directory) / "link.json"
            link.symlink_to(path)
            with self.assertRaises(OSError):
                form.load_private_config(link)


if __name__ == "__main__":
    unittest.main()
