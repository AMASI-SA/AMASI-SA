"""HTTPS worker protocol tests at HTTPX's network boundary; no live services."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import ssl
import sys

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from competitor_observatory.config_store import _runtime_configuration
from competitor_observatory.https_worker import (
    HTTPSWorkerClient, WorkerApproval, WorkerTransportError, configuration_descriptor, load_worker_files,
)
from competitor_observatory.worker_identity import WorkerCredential

NOW = datetime(2026, 12, 30, tzinfo=timezone.utc)
CONFIG = {"version": 1, "profiles": [{"id": "fixture", "host": "shop.example",
    "allowed_hosts": ["shop.example", "images.example"], "list_paths": ["/all"],
    "selectors": {"card": ".synthetic"}, "_private_probe_dir": "/private/never-export",
    "credentials": "never-export"}], "user_ids": [], "timezone": "Asia/Riyadh", "schedule_times": []}
ORIGIN = "https://application.example"
DIGEST = _runtime_configuration(CONFIG)["_runtime_config_sha256"]
APPROVAL = WorkerApproval(ORIGIN, "a" * 64, 1, DIGEST)
API = "/api/competitor-observatory/worker"


def capabilities():
    return {"authenticated": True, "capabilities": ["observatory.collection", "observatory.preview", "observatory.probe"],
            "policy_ref": APPROVAL.policy_ref, "config_epoch": 1, "configuration_sha256": DIGEST,
            "expires_at": (NOW + timedelta(hours=1)).isoformat()}


def task(kind="preview"):
    return {"version": 1, "id": "job_one", "kind": kind, "nonce": "nonce_one", "attempt": 1,
            "lease_token": "lease_one", "configuration_sha256": DIGEST, "policy_ref": APPROVAL.policy_ref,
            "config_epoch": 1, "definition_key": "d" * 64, "url": "https://shop.example/all",
            "source": {"id": "source_one", "url": "https://shop.example/all", "profile_id": "fixture", "sort": "best_selling"},
            "lease_until": (NOW + timedelta(seconds=20)).isoformat(),
            "deadline": (NOW + timedelta(seconds=100)).isoformat(),
            "limits": {"max_products": 10000, "max_pages": 750,
                       "max_response_bytes": 2_000_000 if kind == "preview" else 12_000_000}}


def receipt():
    return {"status": "accepted", "receipt_id": "receipt_one", "task_id": "job_one", "result_sha256": "b" * 64}


def client(handler, **kwargs):
    return HTTPSWorkerClient(ORIGIN, WorkerCredential.generate(), APPROVAL, CONFIG,
                            transport=httpx.MockTransport(handler), clock=lambda: NOW, **kwargs)


def test_descriptor_exposes_only_policy_and_private_fingerprint():
    result = configuration_descriptor(CONFIG)
    assert set(result) == {"version", "web_policy", "worker_config_sha256"}
    encoded = json.dumps(result)
    assert all(value not in encoded for value in ("selectors", "credentials", "user_ids", "never-export", "browser_channel"))
    assert len(result["worker_config_sha256"]) == 64


@pytest.mark.parametrize("origin", ["http://application.example", "https://u:secret@application.example",
    "https://application.example/other", "https://application.example?key=secret", "https://application.example#fragment",
    "https://application.example\\@other.example"])
def test_unapproved_or_non_https_origins_reject_without_network(origin):
    with pytest.raises(WorkerTransportError):
        HTTPSWorkerClient(origin, WorkerCredential.generate(), APPROVAL, CONFIG)


def test_tls_verification_cannot_be_disabled():
    unsafe = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    unsafe.check_hostname = False
    unsafe.verify_mode = ssl.CERT_NONE
    with pytest.raises(WorkerTransportError, match="worker_tls_verification_required"):
        client(lambda _: None, tls_context=unsafe)


def test_changed_private_execution_profile_fails_before_http():
    changed = deepcopy(CONFIG)
    changed["profiles"][0]["selectors"]["card"] = ".different"
    with pytest.raises(WorkerTransportError, match="worker_configuration_changed"):
        HTTPSWorkerClient(ORIGIN, WorkerCredential.generate(), APPROVAL, changed)


@pytest.mark.asyncio
async def test_capability_identity_is_exactly_pinned():
    async with client(lambda _: httpx.Response(200, json=capabilities())) as connection:
        result = await connection.capabilities()
        assert result["policy_ref"] == APPROVAL.policy_ref
    for field, value in (("policy_ref", "c" * 64), ("config_epoch", 2), ("configuration_sha256", "c" * 64),
                         ("capabilities", ["observatory.preview", "admin"]), ("authenticated", False)):
        changed = {**capabilities(), field: value}
        async with client(lambda _: httpx.Response(200, json=changed)) as connection:
            with pytest.raises(WorkerTransportError):
                await connection.capabilities()


@pytest.mark.asyncio
async def test_edge_set_cookie_and_seeded_cookie_jar_never_reach_worker_routes():
    requests = []
    def handle(request):
        requests.append(request)
        assert "Cookie" not in request.headers
        if request.url.path.endswith("/capabilities"):
            return httpx.Response(200, json=capabilities(), headers={"Set-Cookie": "native_session=synthetic; Path=/; Secure"})
        return httpx.Response(204)
    async with client(handle) as connection:
        await connection.capabilities()
        assert connection.client.cookies.get("native_session") == "synthetic"
        connection.client.cookies.set("other_native_session", "synthetic", domain="application.example", path="/")
        assert await connection.claim("preview", "cookie_free_claim") is None
    assert len(requests) == 2 and all("Authorization" in request.headers for request in requests)


@pytest.mark.asyncio
async def test_claim_retry_reuses_original_key_and_never_follows_redirects():
    calls = []
    async def handle(request):
        calls.append(request)
        assert request.url.host == "application.example"
        assert request.headers["Authorization"].startswith("Bearer obsw_")
        if len(calls) == 1:
            raise httpx.ReadError("unsafe URL and token must not escape", request=request)
        return httpx.Response(200, json={"task": task()})
    async with client(handle) as connection:
        assert (await connection.claim("preview", "stable_claim"))["id"] == "job_one"
    assert len(calls) == 2
    assert {r.headers["Idempotency-Key"] for r in calls} == {"stable_claim"}
    assert calls[0].content == calls[1].content
    redirected = []
    def redirect(request):
        redirected.append(request)
        return httpx.Response(307, headers={"Location": "https://unapproved.example/steal"})
    async with client(redirect) as connection:
        with pytest.raises(WorkerTransportError, match="worker_redirect_rejected"):
            await connection.capabilities()
    assert len(redirected) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [("attempt", True), ("nonce", "../other"), ("id", "//other.example"),
    ("policy_ref", "c" * 64), ("config_epoch", 2), ("configuration_sha256", "c" * 64),
    ("kind", "shell"), ("definition_key", "../source")])
async def test_foreign_or_malformed_task_is_not_executed(field, value):
    changed = {**task(), field: value}
    async with client(lambda _: httpx.Response(200, json={"task": changed})) as connection:
        with pytest.raises(WorkerTransportError):
            await connection.claim("preview", "test_claim")


@pytest.mark.asyncio
async def test_task_destination_deadline_and_resource_limits_are_checked():
    mutations = [lambda t: t.update(url="https://other.example/all"),
                 lambda t: t.update(deadline=(NOW - timedelta(seconds=1)).isoformat()),
                 lambda t: t.update(lease_until=(NOW + timedelta(seconds=200)).isoformat()),
                 lambda t: t["limits"].update(max_products=10001),
                 lambda t: t["limits"].update(max_response_bytes=2_000_001)]
    for mutate in mutations:
        changed = task()
        mutate(changed)
        async with client(lambda _: httpx.Response(200, json={"task": changed})) as connection:
            with pytest.raises(WorkerTransportError):
                await connection.claim("preview", "test_claim")


@pytest.mark.asyncio
async def test_heartbeat_cannot_reset_original_deadline_or_shorten_lease():
    for response in ({"lease_until": (NOW + timedelta(seconds=30)).isoformat(),
                      "deadline": (NOW + timedelta(seconds=110)).isoformat()},
                     {"lease_until": (NOW + timedelta(seconds=5)).isoformat(), "deadline": task()["deadline"]}):
        async with client(lambda _: httpx.Response(200, json=response)) as connection:
            with pytest.raises(WorkerTransportError):
                await connection.heartbeat(task())


@pytest.mark.asyncio
async def test_result_ack_loss_retries_identical_body_and_retains_negative_facts():
    calls = []
    def handle(request):
        calls.append(request)
        if len(calls) == 1:
            raise httpx.ReadError("private error must not escape", request=request)
        return httpx.Response(200, json=receipt())
    observed = {"products": [], "complete": True, "qualified": True, "credentials": "secret-test-value",
                "evidence": {"selectors": "secret-test-value", "observation_facts": {
                    "version": 1, "end_reason": "loading_stalled", "errors": [],
                    "budgets": {"duration_seconds": 1, "batch_count": 1, "request_count": 2,
                                "max_seconds": 900}, "browser_channel": "secret-test-value"}}}
    async with client(handle) as connection:
        assert (await connection.submit(task("collection"), result=observed)) == receipt()
    assert len(calls) == 2 and calls[0].content == calls[1].content
    sent = json.loads(calls[0].content)
    assert sent["result"]["evidence"]["observation_facts"]["end_reason"] == "loading_stalled"
    assert all(word not in calls[0].content.decode() for word in ("secret-test-value", "qualified", "complete", "max_seconds"))
    assert set(sent["claim"]) == {"nonce", "attempt", "lease_token", "config_epoch", "configuration_sha256", "definition_key"}


@pytest.mark.asyncio
async def test_committed_result_can_be_reconciled_after_expiry_without_recollection(monkeypatch):
    from competitor_observatory import preview
    browser_calls, submitted = [], []
    short = task()
    short["lease_until"] = (NOW + timedelta(seconds=.06)).isoformat()
    async def child(*args):
        browser_calls.append(True)
        return {"sample": [], "evidence": {}}
    def handle(request):
        if request.url.path.endswith("/capabilities"):
            return httpx.Response(200, json=capabilities())
        if request.url.path.endswith("/claims"):
            return httpx.Response(200, json={"task": short})
        if request.url.path.endswith("/heartbeat"):
            return httpx.Response(409, json={"error": "claim_stale"})
        submitted.append(request.content)
        if len(submitted) == 1:
            # Publication committed, but transport lost the acknowledgement.
            raise httpx.ReadError("synthetic lost acknowledgement", request=request)
        return httpx.Response(200, json=receipt())
    monkeypatch.setattr(preview, "preview_in_worker", child)
    async with client(handle) as connection:
        assert await connection.run_once("preview") == receipt()
    assert len(browser_calls) == 1 and len(submitted) == 2 and submitted[0] == submitted[1]


@pytest.mark.asyncio
async def test_direct_receipt_replay_after_deadline_never_creates_browser():
    expired = task()
    expired.update(lease_until=(NOW - timedelta(seconds=2)).isoformat(), deadline=(NOW - timedelta(seconds=1)).isoformat())
    requests = []
    def handle(request):
        requests.append(request)
        return httpx.Response(200, json={**receipt(), "status": "rejected", "reason_code": "remote_evidence_missing"})
    async with client(handle) as connection:
        response = await connection.submit(expired, result={"sample": [], "evidence": {}})
    assert response["status"] == "rejected" and len(requests) == 1


@pytest.mark.asyncio
async def test_full_preview_result_is_qualified_across_the_http_boundary(monkeypatch):
    from competitor_observatory import preview
    from competitor_observatory.result_validation import validate_remote_result
    from backend.tests.test_competitor_observatory_remote_validation import capture
    observed = capture()
    observed["sample"] = observed.pop("products")[:6]
    observed["evidence"]["observation_facts"]["end_reason"] = "preview_only"
    child_calls, verified = [], []
    async def child(*args):
        child_calls.append(True)
        return observed
    def handle(request):
        if request.url.path.endswith("/capabilities"):
            return httpx.Response(200, json=capabilities())
        if request.url.path.endswith("/claims"):
            return httpx.Response(200, json={"task": task()})
        body = json.loads(request.content)
        assert "result" in body and "error_code" not in body
        verified.append(validate_remote_result("preview", body["result"], task()["source"], CONFIG))
        return httpx.Response(200, json=receipt())
    monkeypatch.setattr(preview, "preview_in_worker", child)
    async with client(handle) as connection:
        assert await connection.run_once("preview") == receipt()
    assert len(child_calls) == 1 and verified[0]["supported"] is True and len(verified[0]["sample"]) == 6


@pytest.mark.asyncio
async def test_invalid_capture_reaches_server_validator_as_a_result_not_a_success_flag(monkeypatch):
    from competitor_observatory import preview
    from competitor_observatory.result_validation import RemoteEvidenceError, validate_remote_result
    child_calls, results = [], []
    async def child(*args):
        child_calls.append(True)
        return {"complete": True, "sort_verified": True, "products": [], "evidence": {"exhausted": True}}
    def handle(request):
        if request.url.path.endswith("/capabilities"):
            return httpx.Response(200, json=capabilities())
        if request.url.path.endswith("/claims"):
            return httpx.Response(200, json={"task": task("collection")})
        body = json.loads(request.content)
        assert "result" in body and "error_code" not in body
        try:
            validate_remote_result("collection", body["result"], task()["source"], CONFIG)
        except RemoteEvidenceError as exc:
            results.append(exc.code)
        return httpx.Response(200, json={**receipt(), "status": "rejected", "reason_code": results[-1]})
    monkeypatch.setattr(preview, "collection_in_worker", child)
    async with client(handle) as connection:
        assert (await connection.run_once("collection"))["status"] == "rejected"
    assert child_calls == [True] and results == ["remote_evidence_missing"]


@pytest.mark.asyncio
async def test_error_submission_has_fixed_codes_and_no_arbitrary_exception_text():
    async with client(lambda _: httpx.Response(200, json=receipt())) as connection:
        for kwargs in ({}, {"result": {}, "error_code": "collection_failed"},
                       {"error_code": "unsafe https://private.example credentials"}):
            with pytest.raises(WorkerTransportError):
                await connection.submit(task("collection"), **kwargs)


@pytest.mark.asyncio
async def test_provider_cooldown_prevents_even_a_new_native_claim():
    from types import SimpleNamespace
    requests = []
    def handle(request):
        requests.append(request)
        if request.url.path.endswith("/capabilities"):
            return httpx.Response(200, json=capabilities())
        return httpx.Response(204)
    async with client(handle) as connection:
        connection.cooldown = SimpleNamespace(remaining=lambda: 3600)
        assert await connection.run_once("collection") is None
    assert requests == []


@pytest.mark.asyncio
async def test_worker_records_full_provider_wait_before_submitting_its_one_observation(monkeypatch):
    from types import SimpleNamespace
    from competitor_observatory import preview
    from backend.tests.test_competitor_observatory_rate_limit import limited_capture
    deferred, child_calls, submissions = [], [], []
    observed = limited_capture()
    observed["evidence"]["observation_facts"]["errors"][0]["retry_after_seconds"] = 9999
    async def child(*args):
        child_calls.append(True)
        return observed
    def handle(request):
        if request.url.path.endswith("/capabilities"):
            return httpx.Response(200, json=capabilities())
        if request.url.path.endswith("/claims"):
            return httpx.Response(200, json={"task": task("collection")})
        submissions.append(request)
        assert deferred == [9999]
        return httpx.Response(200, json={**receipt(), "status": "rejected", "reason_code": "remote_provider_rate_limited"})
    monkeypatch.setattr(preview, "collection_in_worker", child)
    async with client(handle) as connection:
        connection.cooldown = SimpleNamespace(remaining=lambda: 0, defer=deferred.append)
        assert (await connection.run_once("collection"))["status"] == "rejected"
    assert deferred == [9999] and child_calls == [True] and len(submissions) == 1


class Chunks(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b"{" + b" " * 40000
        yield b" " * 40000 + b"}"


@pytest.mark.asyncio
async def test_streamed_response_is_bounded_without_content_length():
    async with client(lambda _: httpx.Response(200, headers={"Content-Type": "application/json"}, stream=Chunks())) as connection:
        with pytest.raises(WorkerTransportError, match="worker_response_too_large"):
            await connection.capabilities()


@pytest.mark.asyncio
async def test_response_errors_never_include_the_remote_body_or_url():
    async with client(lambda _: httpx.Response(401, text="private-token https://secret.example")) as connection:
        with pytest.raises(WorkerTransportError) as raised:
            await connection.capabilities()
        assert str(raised.value) == "worker_http_unauthorized"


@pytest.mark.asyncio
async def test_lease_loss_cancels_and_awaits_browser_cleanup_before_return(monkeypatch):
    from competitor_observatory import preview
    started, cleaned = asyncio.Event(), asyncio.Event()
    posted = []
    short = task()
    short["lease_until"] = (NOW + timedelta(seconds=.06)).isoformat()
    async def child(*args):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.set()
    def handle(request):
        if request.url.path.endswith("/capabilities"):
            return httpx.Response(200, json=capabilities())
        if request.url.path.endswith("/claims"):
            return httpx.Response(200, json={"task": short})
        if request.url.path.endswith("/heartbeat"):
            return httpx.Response(409, json={"error": "claim_stale"})
        posted.append(request)
        return httpx.Response(200, json=receipt())
    monkeypatch.setattr(preview, "preview_in_worker", child)
    async with client(handle) as connection:
        with pytest.raises(WorkerTransportError, match="worker_claim_stale"):
            await connection.run_once("preview")
    assert started.is_set() and cleaned.is_set() and posted == []


@pytest.mark.asyncio
async def test_client_cancellation_awaits_owned_child_cleanup(monkeypatch):
    from competitor_observatory import preview
    started, cleaned = asyncio.Event(), asyncio.Event()
    async def child(*args):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.set()
    def handle(request):
        return httpx.Response(200, json=capabilities() if request.url.path.endswith("/capabilities") else {"task": task()})
    monkeypatch.setattr(preview, "preview_in_worker", child)
    async with client(handle) as connection:
        active = asyncio.create_task(connection.run_once("preview"))
        await started.wait()
        active.cancel()
        with pytest.raises(asyncio.CancelledError):
            await active
    assert cleaned.is_set()


def test_private_files_are_separate_explicit_and_approval_origin_is_pinned(tmp_path, monkeypatch):
    credential = WorkerCredential.generate()
    token_file, approval_file = tmp_path / "credential.json", tmp_path / "approval.json"
    token_file.write_text(json.dumps(credential.private_record()), encoding="utf-8")
    approval_file.write_text(json.dumps({"version": 1, "api_origin": ORIGIN, "policy_ref": APPROVAL.policy_ref,
        "config_epoch": 1, "configuration_sha256": DIGEST}), encoding="utf-8")
    token_file.chmod(0o600)
    approval_file.chmod(0o600)
    monkeypatch.setenv("COMPETITOR_OBSERVATORY_API_ORIGIN", ORIGIN)
    monkeypatch.setenv("COMPETITOR_OBSERVATORY_TOKEN_FILE", str(token_file))
    monkeypatch.setenv("COMPETITOR_OBSERVATORY_APPROVAL_FILE", str(approval_file))
    approved, loaded = load_worker_files()
    assert approved.policy_ref == APPROVAL.policy_ref
    assert loaded.authorization() == credential.authorization()
    assert credential.private_record()["token"] not in repr(loaded)
    monkeypatch.setenv("COMPETITOR_OBSERVATORY_API_ORIGIN", "https://other.example")
    with pytest.raises(WorkerTransportError, match="worker_approval_origin_mismatch"):
        load_worker_files()
