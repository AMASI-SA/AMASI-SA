"""Execute the real server mount statements with isolated synthetic services.

The application-wide startup is not imported here: it owns unrelated schedulers
and external integrations. The exact top-level statements, including the final
app.include_router(api), are parsed from server.py and executed unchanged.
"""
import ast
import asyncio
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "backend/server.py"
PROVENANCE = ROOT / "docs/operations/ERP-SOURCE-HOOK-2344/PROVENANCE.json"
MOUNTS = {
    "mount_erp_order_source": (
        "erp_order_source", "mount_erp_order_source_if_enabled",
        "erp_order_source_routes_mounted",
    ),
    "mount_erp_order_period": (
        "erp_order_source.period_routes", "mount_erp_order_period_if_enabled",
        "erp_order_period_routes_mounted",
    ),
}
SOURCE_PATHS = {
    "/api/internal/erp/original-order",
    "/api/internal/erp/order-period",
}


def server_statements():
    tree = ast.parse(SERVER.read_text(encoding="utf-8"), filename=str(SERVER))
    selected, expected = [], []
    for alias, (module, name, state) in MOUNTS.items():
        expected.extend(ast.parse(
            f"from {module} import {name} as {alias}\n"
            f"app.state.{state} = {alias}(api, db)\n"
        ).body)
    expected.append(ast.parse("app.include_router(api)\n").body[0])
    for node in tree.body:
        if any(ast.dump(node) == ast.dump(wanted) for wanted in expected):
            selected.append(node)
    if [ast.dump(n) for n in selected] != [ast.dump(n) for n in expected]:
        raise AssertionError("exact_source_mounts_missing_or_out_of_order")
    return tree, selected


class NoDatabase:
    def __getattr__(self, name):
        raise AssertionError("source_mount_touched_database")

    def __getitem__(self, name):
        raise AssertionError("source_mount_touched_database")


class MetadataHandlesOnly(NoDatabase):
    def __getitem__(self, name):
        # Motor collection-handle lookup is local; every database operation
        # still raises. Startup must not read an owner, token or source order.
        if name not in {"erp_order_source_nonces", "erp_order_source_rates"}:
            raise AssertionError("source_mount_selected_business_collection")
        return NoDatabase()


def mounted_app(env, db=None):
    from fastapi import APIRouter, FastAPI
    _, nodes = server_statements()
    app, api = FastAPI(), APIRouter(prefix="/api")

    @api.get("/existing-route")
    def existing_route():
        return {"preserved": True}

    namespace = {"app": app, "api": api, "db": MetadataHandlesOnly() if db is None else db}
    with patch.dict(os.environ, env, clear=True):
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SERVER), "exec"), namespace)
    return app


async def post(app, path, body=b"{}", headers=None):
    import httpx
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="https://fixture.invalid") as client:
        return await client.post(path, content=body,
                                 headers=headers or {"Content-Type": "application/json"})


def enabled_env(period="1"):
    from test_erp_order_source import environment
    return {**environment(), "MEZAN_ERP_PERIOD_SOURCE_ENABLED": period}


class SourceMountShapeTests(unittest.TestCase):
    def test_exact_server_mounts_precede_api_snapshot_and_follow_existing_bridges(self):
        tree, nodes = server_statements()
        last_handoff = [n.lineno for n in tree.body if isinstance(n, ast.Assign)
                        and any(isinstance(t, ast.Attribute)
                                and t.attr == "whatsapp_sales_handoff_routes_mounted"
                                for t in n.targets)]
        self.assertEqual(len(last_handoff), 1)
        self.assertLess(last_handoff[0], nodes[0].lineno)
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Attribute)
                 and isinstance(n.func.value, ast.Name)
                 and n.func.value.id == "app" and n.func.attr == "include_router"
                 and n.args and isinstance(n.args[0], ast.Name) and n.args[0].id == "api"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].lineno, nodes[-1].lineno)

    def test_transplanted_producer_files_match_frozen_upstream_provenance(self):
        # The original 20-file source remains immutable as historical evidence.
        # A separate reviewed v2 overlay pins the only two deliberate changes.
        raw = PROVENANCE.read_bytes()
        value = json.loads(raw)
        overlay = json.loads((PROVENANCE.parent / "ORIGINAL-DETAIL-DIAGNOSTIC-V2.json").read_text(encoding="utf-8"))
        self.assertEqual(overlay["schema"], "mezan-erp-original-detail-reviewed-overlay-v2")
        self.assertEqual(overlay["frozen_provenance_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(value["upstream_commit"], overlay["frozen_upstream_commit"])
        self.assertEqual(value["upstream_commit"], "3335ea3c61fed04e803a64d35e731476502721db")
        self.assertEqual(overlay["source_revision_commit"], "ec08f49f2b164f61f55ddec3939815efeddfcd38")
        self.assertEqual(len(value["transplanted_files"]), 20)
        self.assertEqual(overlay["unchanged_from_frozen"], 18)
        allowed = {"backend/erp_order_source/routes.py", "backend/erp_order_source/service.py"}
        self.assertEqual(set(overlay["override_paths"]), allowed)
        replacements = {row["path"]: row for row in overlay["overrides"]}
        self.assertEqual(set(replacements), allowed)
        candidate = json.loads((PROVENANCE.parent / "COUNTDOWN-READER-CANDIDATE.json").read_text())
        self.assertEqual(candidate["source_commit"], "cb2ac168712a1c39bbcf2d3ea3670bafab8f0c7f")
        changes = {row["path"]: row for row in candidate["files"]}
        self.assertEqual(set(changes), {
            "backend/erp_order_source/service.py", "backend/tests/test_erp_order_source.py",
            "backend/erp_order_source/countdown_reader.py",
        })
        replacements.update(changes)
        stage = json.loads((PROVENANCE.parent / "OBSERVATION-STAGE.json").read_text())
        self.assertEqual(stage["source_commit"], "ba6869b626cd0555130e0a58d9e8e65500cbc19a")
        observed = {row["path"]: row for row in stage["files"]}
        self.assertEqual(set(observed), set(changes) | allowed)
        replacements.update(observed)
        field = json.loads((PROVENANCE.parent / "OBSERVATION-FIELD.json").read_text())
        self.assertEqual(field["source_commit"], "4b89066c858c3ba53853c2ea53e1e79950a8098d")
        updates = {row["path"]: row for row in field["files"]}
        self.assertEqual(set(updates), set(observed))
        replacements.update(updates)
        links = json.loads((PROVENANCE.parent / "URL-COHERENCE.json").read_text())
        self.assertEqual(links["source_commit"], "3146bb1b26c03117be94f6fff3d5b6b1fac40f2d")
        rotation = {row["path"]: row for row in links["files"]}
        self.assertEqual(set(rotation), {"backend/erp_order_source/countdown_reader.py",
                                         "backend/tests/test_erp_order_source.py"})
        replacements.update(rotation)
        for entry in [*value["transplanted_files"], changes["backend/erp_order_source/countdown_reader.py"]]:
            with self.subTest(path=entry["path"]):
                data = (ROOT / entry["path"]).read_bytes()
                blob = b"blob " + str(len(data)).encode("ascii") + b"\0" + data
                expected = replacements.get(entry["path"], entry)
                self.assertEqual(hashlib.sha1(blob).hexdigest(), expected["git_blob_sha"])
                self.assertEqual(hashlib.sha256(data).hexdigest(), expected["sha256"])


class SourceMountRuntimeTests(unittest.TestCase):
    def test_unset_flags_leave_both_routes_absent_without_database_access(self):
        app = mounted_app({}, NoDatabase())
        self.assertFalse(app.state.erp_order_source_routes_mounted)
        self.assertFalse(app.state.erp_order_period_routes_mounted)
        for path in SOURCE_PATHS:
            self.assertEqual(asyncio.run(post(app, path)).status_code, 404)

    def test_explicitly_disabled_flags_do_not_validate_or_use_staged_secrets(self):
        app = mounted_app({"MEZAN_ERP_SOURCE_ENABLED": "0",
                           "MEZAN_ERP_PERIOD_SOURCE_ENABLED": "0",
                           "MEZAN_ERP_SOURCE_HMAC_KEY": "synthetic-invalid-staged-key",
                           "MEZAN_ERP_SOURCE_OWNER_ID": ""}, NoDatabase())
        for path in SOURCE_PATHS:
            self.assertEqual(asyncio.run(post(app, path)).status_code, 404)

    def test_original_only_does_not_mount_period(self):
        app = mounted_app(enabled_env(period="0"))
        self.assertTrue(app.state.erp_order_source_routes_mounted)
        self.assertFalse(app.state.erp_order_period_routes_mounted)
        self.assertEqual(asyncio.run(post(app, "/api/internal/erp/original-order")).status_code, 401)
        self.assertEqual(asyncio.run(post(app, "/api/internal/erp/order-period")).status_code, 404)

    def test_fully_configured_mounts_both_without_reading_tokens_at_startup(self):
        app = mounted_app(enabled_env())
        self.assertTrue(app.state.erp_order_source_routes_mounted)
        self.assertTrue(app.state.erp_order_period_routes_mounted)
        for path in SOURCE_PATHS:
            self.assertEqual(asyncio.run(post(app, path)).status_code, 401)
        self.assertEqual(app.openapi()["paths"].keys(), {"/api/existing-route"})

    def test_preexisting_api_route_remains_attached(self):
        import httpx
        app = mounted_app(enabled_env())

        async def exercise():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="https://fixture.invalid") as client:
                return await client.get("/api/existing-route")
        response = asyncio.run(exercise())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"preserved": True})

    def test_period_enabled_without_original_grant_fails_before_serving(self):
        with self.assertRaisesRegex(ValueError, "^erp_period_configuration_invalid$"):
            mounted_app({"MEZAN_ERP_PERIOD_SOURCE_ENABLED": "1"})

    def test_incomplete_enabled_grant_is_a_fixed_startup_error(self):
        env = enabled_env()
        env.pop("MEZAN_ERP_SOURCE_OWNER_ID")
        with self.assertRaisesRegex(ValueError, "^erp_source_configuration_invalid$"):
            mounted_app(env)

    def test_invalid_switches_do_not_implicitly_enable_a_scope(self):
        for field in ("MEZAN_ERP_SOURCE_ENABLED", "MEZAN_ERP_PERIOD_SOURCE_ENABLED"):
            with self.subTest(field=field):
                env = enabled_env()
                env[field] = "yes"
                with self.assertRaises(ValueError) as caught:
                    mounted_app(env)
                self.assertIn(str(caught.exception), {
                    "erp_source_configuration_invalid", "erp_period_configuration_invalid",
                })

    def test_browser_credentials_are_refused_before_database_or_provider_reads(self):
        app = mounted_app(enabled_env())
        for path in SOURCE_PATHS:
            for name in ("Cookie", "Authorization"):
                with self.subTest(path=path, name=name):
                    response = asyncio.run(post(app, path, headers={
                        "Content-Type": "application/json", name: "synthetic-browser-credential",
                    }))
                    self.assertEqual(response.status_code, 401)
                    self.assertNotIn("synthetic-browser-credential", response.text)

    def test_v2_fixed_diagnostics_only_after_valid_signed_original_source_request(self):
        from cryptography.fernet import Fernet
        from erp_order_source import service
        from test_erp_order_source import Database, NOW, TOKEN, PRIVATE, loopback_provider, request_bytes
        cases = {
            "wrong_store": "store_identity",
            "wrong_order": "store_identity",
            "changed_header": "observation_changed",
            "changed_items": "observation_changed",
            "partial_items": "items_incomplete",
            "redirect": "provider_contract",
        }
        for mode, expected_category in cases.items():
            with self.subTest(mode=mode), loopback_provider() as (provider, factory):
                fernet = Fernet(Fernet.generate_key())
                db = Database(fernet.encrypt(TOKEN.encode()))
                provider.mode = mode
                with patch.object(service, "_decrypt", lambda data: fernet.decrypt(data).decode()), \
                        patch.object(service, "SallaOriginalOrderReader", factory), \
                        patch.object(service, "utc_now", lambda: NOW):
                    app = mounted_app(enabled_env(), db)
                    _, body, headers = request_bytes()
                    response = asyncio.run(post(app, "/api/internal/erp/original-order", body, headers))
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json(), {"detail": "erp_source_unavailable"})
                self.assertEqual(response.headers.get("x-mezan-erp-source-diagnostic"), expected_category)
                visible = response.text + str(dict(response.headers))
                self.assertNotIn(TOKEN, visible)
                self.assertNotIn(PRIVATE, visible)

    def test_v2_diagnostics_never_exposed_to_unsigned_requests(self):
        from cryptography.fernet import Fernet
        from test_erp_order_source import Database, NOW, TOKEN, request_bytes
        fernet = Fernet(Fernet.generate_key())
        app = mounted_app(enabled_env(), Database(fernet.encrypt(TOKEN.encode())))
        _, body, headers = request_bytes()
        headers["x-mezan-erp-signature"] = "invalid"
        response = asyncio.run(post(app, "/api/internal/erp/original-order", body, headers))
        self.assertEqual(response.status_code, 401)
        self.assertNotIn("x-mezan-erp-source-diagnostic", response.headers)

    def test_actual_mounts_serve_signed_source_without_exporting_merchant_token(self):
        from cryptography.fernet import Fernet
        from erp_order_source import service, period_service, period_wire
        from erp_order_source.vendor.order_source_wire import verify_source_response
        from erp_order_source.metadata import NONCES, RATES
        from test_erp_order_source import (
            CONFIG, NOW, TOKEN, PRIVATE, Database, loopback_provider, request_bytes,
        )
        from test_erp_order_period import Provider, request_bytes as period_request_bytes

        # Exercise the exact production crypto implementation in isolation; its
        # package initializer also loads unrelated Salla webhooks and workers.
        spec = importlib.util.spec_from_file_location(
            "synthetic_source_hook_crypto", ROOT / "backend/salla_integration/crypto.py")
        crypto = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(crypto)
        key = Fernet.generate_key()
        environment = {**enabled_env(), "SALLA_TOKEN_ENC_KEY": key.decode("ascii")}
        with patch.dict(os.environ, environment, clear=True):
            ciphertext = crypto.encrypt_token(TOKEN)
        db = Database(ciphertext)
        before = deepcopy((db.users.rows, db.salla_integrations.rows))
        period_provider = Provider()
        output, errors = io.StringIO(), io.StringIO()

        with loopback_provider() as (provider, factory), \
                patch.object(service, "_decrypt", crypto.decrypt_token), \
                patch.object(service, "SallaOriginalOrderReader", factory), \
                patch.object(service, "utc_now", lambda: NOW), \
                patch.object(period_service, "SallaPeriodReader", period_provider.reader), \
                redirect_stdout(output), redirect_stderr(errors):
            app = mounted_app(environment, db)
            original_request, original_body, original_headers = request_bytes()
            original_response = asyncio.run(post(
                app, "/api/internal/erp/original-order", original_body, original_headers))
            self.assertEqual(original_response.status_code, 200, original_response.text)
            original = verify_source_response(
                original_response.content, expected_request=original_request,
                key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW.isoformat())
            self.assertEqual(original["original_order"]["id"], 60001)
            period_request, period_body, period_headers = period_request_bytes()
            period_response = asyncio.run(post(
                app, "/api/internal/erp/order-period", period_body, period_headers))
            self.assertEqual(period_response.status_code, 200, period_response.text)
            inventory = period_wire.verify_period_response(
                period_response.content, expected_request=period_request,
                key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
            self.assertTrue(inventory["complete"])
            self.assertFalse(inventory["details_complete"])
            self.assertEqual(len(provider.requests), 6)
            self.assertTrue(all(method == "GET" for method, _ in provider.requests))
            self.assertEqual(len(period_provider.requests), 2)
        self.assertEqual((db.users.rows, db.salla_integrations.rows), before)
        self.assertEqual(set(db.writes), {NONCES, RATES})
        visible = original_response.text + period_response.text + output.getvalue() + errors.getvalue()
        for secret in (TOKEN, CONFIG.secret.hex(), key.decode(), ciphertext.decode()):
            self.assertNotIn(secret, visible)
        self.assertNotIn(PRIVATE, period_response.text + output.getvalue() + errors.getvalue())
        self.assertIn("no-store", original_response.headers["cache-control"])
        self.assertIn("no-store", period_response.headers["cache-control"])


if __name__ == "__main__":
    unittest.main()
