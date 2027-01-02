"""Typed HTTPS transport for the explicitly launched, application-database-free worker.

Only an enrolled observatory credential is used. It is never passed to a browser
child, put in a URL, or included in error text. No work starts on import.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import ssl
import stat
from urllib.parse import parse_qsl, urlsplit
from uuid import uuid4

import httpx

from .config_store import _canonical_configuration, _runtime_configuration, _web_policy, configuration_fingerprint
from .http_contract import (API_PREFIX as _API, CLAIM_FIELDS, COLLECTION_ERRORS as _COLLECTION_ERRORS,
                            PREVIEW_ERRORS as _PREVIEW_ERRORS)
from .safety import canonicalize_url, profile_for_url
from .provider_limits import navigation_refusal, observed_rate_limit
from .worker_identity import WorkerCredential

_DIGEST = re.compile(r"[a-f0-9]{64}")
_OPAQUE = re.compile(r"[A-Za-z0-9_-]{1,200}")
_CAPABILITIES = {"observatory.collection", "observatory.preview", "observatory.probe"}
_PROOF_FIELDS = tuple(sorted(CLAIM_FIELDS))
_PRODUCT_FIELDS = ("product_id", "title", "url", "image_url", "rank", "price", "currency",
                   "availability", "rating", "rating_count")
_FACT_FIELDS = ("version", "binding", "dom_ids", "retired_ids", "live_dom_ids", "states", "pages", "errors",
                "malformed_cards", "pending_requests", "budgets", "end_reason")
_STATE_FIELDS = ("ordinal", "count", "exists", "loading", "more", "terminal", "has_more", "error",
                 "source", "source_values", "sort", "selected_sort")
_PAGE_FIELDS = ("http_status", "source", "sort", "scope_key", "request_page_key", "next_page_key",
                "next_known", "has_next", "cursor_protocol", "first_page", "page", "last_page", "total",
                "product_ids", "count")


class WorkerTransportError(ValueError):
    def __init__(self, code, *, status_code=None):
        self.code, self.status_code = code, status_code
        super().__init__(code)


def _origin(value):
    try:
        if (not isinstance(value, str) or len(value) > 2048 or re.search(r"[\x00-\x20\x7f\\]", value)
                or "?" in value or "#" in value):
            raise ValueError
        parsed = urlsplit(value)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.path not in ("", "/") or parsed.query or parsed.fragment
                or parsed.hostname.endswith(".")):
            raise ValueError
        host = parsed.hostname.encode("idna").decode("ascii").lower()
        port = parsed.port
        if port is not None and not 1 <= port <= 65535:
            raise ValueError
        if ":" in host:
            host = "[" + host + "]"
        return "https://" + host + (":" + str(port) if port not in (None, 443) else "")
    except (ValueError, UnicodeError):
        raise WorkerTransportError("worker_api_origin_invalid") from None


def _utc(value):
    try:
        if not isinstance(value, str) or len(value) > 60:
            raise ValueError
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise WorkerTransportError("worker_invalid_response") from None


def _json_bytes(value):
    try:
        return json.dumps(value, ensure_ascii=True, sort_keys=True, allow_nan=False,
                          separators=(",", ":")).encode("utf-8")
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise WorkerTransportError("worker_invalid_payload") from None


def _json_load(raw):
    def object_pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError
            result[key] = value
        return result
    def constant(_):
        raise ValueError
    return json.loads(raw, object_pairs_hook=object_pairs, parse_constant=constant)


@dataclass(frozen=True, repr=False)
class WorkerApproval:
    api_origin: str
    policy_ref: str
    config_epoch: int
    configuration_sha256: str

    def __post_init__(self):
        if (self.api_origin != _origin(self.api_origin) or type(self.config_epoch) is not int or self.config_epoch < 1
                or any(not isinstance(value, str) or not _DIGEST.fullmatch(value)
                       for value in (self.policy_ref, self.configuration_sha256))):
            raise WorkerTransportError("worker_approval_invalid")

    @classmethod
    def from_record(cls, record):
        if (not isinstance(record, dict) or set(record) != {"version", "api_origin", "policy_ref",
                "config_epoch", "configuration_sha256"} or type(record["version"]) is not int or record["version"] != 1
                or type(record["config_epoch"]) is not int or record["config_epoch"] < 1
                or any(not isinstance(record[k], str) or not _DIGEST.fullmatch(record[k])
                       for k in ("policy_ref", "configuration_sha256"))):
            raise WorkerTransportError("worker_approval_invalid")
        return cls(_origin(record["api_origin"]), record["policy_ref"], record["config_epoch"], record["configuration_sha256"])


def _private_record(value):
    """Read one small regular operator-owned file outside the checkout."""
    try:
        path = Path(value).expanduser()
        root = Path(__file__).resolve().parents[2]
        if (not path.is_absolute() or path.absolute() != path.resolve(strict=True)
                or path.resolve().is_relative_to(root)):
            raise ValueError
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or stat.S_ISLNK(before.st_mode) or before.st_size > 4096:
            raise ValueError
        if os.name != "nt" and (before.st_uid != os.geteuid() or stat.S_IMODE(before.st_mode) & 0o077):
            raise ValueError
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        descriptor = os.open(path, flags)
        with os.fdopen(descriptor, "rb") as handle:
            opened = os.fstat(handle.fileno())
            if (opened.st_ino, opened.st_dev) != (before.st_ino, before.st_dev):
                raise ValueError
            raw = handle.read(4097)
        if len(raw) > 4096:
            raise ValueError
        return _json_load(raw)
    except (OSError, ValueError, TypeError, UnicodeError, RecursionError):
        raise WorkerTransportError("worker_private_file_invalid") from None


def load_worker_files():
    try:
        origin = _origin(os.environ["COMPETITOR_OBSERVATORY_API_ORIGIN"])
        approval = WorkerApproval.from_record(_private_record(os.environ["COMPETITOR_OBSERVATORY_APPROVAL_FILE"]))
        credential = WorkerCredential.from_private_record(_private_record(os.environ["COMPETITOR_OBSERVATORY_TOKEN_FILE"]))
        if approval.api_origin != origin:
            raise WorkerTransportError("worker_approval_origin_mismatch")
        return approval, credential
    except KeyError:
        raise WorkerTransportError("worker_explicit_https_configuration_required") from None
    except ValueError as exc:
        if isinstance(exc, WorkerTransportError):
            raise
        raise WorkerTransportError("worker_credential_invalid") from None


def configuration_descriptor(config):
    return {"version": 1, "web_policy": _web_policy(config),
            "worker_config_sha256": configuration_fingerprint(config)}


def _transport_error(value):
    """Retain a typed 429 refusal, never provider text, headers or URLs."""
    if (not isinstance(value, dict) or value.get("kind") != "list_http_error"
            or type(value.get("status")) is not int or value["status"] != 429
            or not isinstance(value.get("source"), str)
            or value["source"] not in {"sales", "product.index.sales", "category", "categories"}
            or value.get("sort") not in (None, "", "bestSell", "best_selling", "sales")
            or not isinstance(value.get("scope_key"), str) or not _DIGEST.fullmatch(value["scope_key"])):
        return {"kind": "list_failure"}
    clean = {k: value[k] for k in ("kind", "status", "source", "sort", "scope_key")}
    delay = value.get("retry_after_seconds")
    if type(delay) is int and 0 <= delay < 10 ** 128:
        clean["retry_after_seconds"] = delay
    return clean


def _transport_result(result):
    # The server must see negative/incomplete facts too. Redaction is not local
    # qualification: no caller flag is turned into a trusted success or failure.
    if not isinstance(result, dict):
        raise WorkerTransportError("worker_invalid_payload")
    clean = {k: result[k] for k in ("url", "profile_id", "scope", "scope_kind", "sort") if k in result}
    for field in ("products", "sample"):
        if field in result:
            value = result[field]
            clean[field] = ([{k: p.get(k) for k in _PRODUCT_FIELDS} if isinstance(p, dict) else None for p in value]
                            if isinstance(value, list) else None)
    if "suggested_sources" in result:
        supplied = result["suggested_sources"]
        clean["suggested_sources"] = ([{k: p[k] for k in ("url", "profile_id", "scope", "sort") if k in p}
            if isinstance(p, dict) else None for p in supplied] if isinstance(supplied, list) else None)
    evidence = result.get("evidence")
    facts = evidence.get("observation_facts") if isinstance(evidence, dict) else None
    if isinstance(facts, dict):
        facts = {k: facts[k] for k in _FACT_FIELDS if k in facts}
        if isinstance(facts.get("binding"), dict):
            facts["binding"] = {k: facts["binding"][k] for k in ("source", "source_values", "sort", "selected_sort")
                                if k in facts["binding"]}
        for field, names in (("states", _STATE_FIELDS), ("pages", _PAGE_FIELDS)):
            if isinstance(facts.get(field), list):
                facts[field] = [{k: item.get(k) for k in names} if isinstance(item, dict) else None for item in facts[field]]
        if isinstance(facts.get("budgets"), dict):
            facts["budgets"] = {k: facts["budgets"][k] for k in ("duration_seconds", "batch_count", "request_count")
                                if k in facts["budgets"]}
        # A bounded typed refusal remains diagnosable across transport. Unknown
        # failures retain the old fixed marker; no arbitrary provider text.
        if isinstance(facts.get("errors"), list):
            facts["errors"] = [_transport_error(value) for value in facts["errors"][:20]]
        clean["evidence"] = {"observation_facts": facts}
    else:
        clean["evidence"] = {}
    refusal = navigation_refusal(evidence.get("provider_refusal")) if isinstance(evidence, dict) else None
    if refusal is not None:
        clean["evidence"]["provider_refusal"] = refusal
    return clean


class HTTPSWorkerClient:
    def __init__(self, api_origin, credential, approval, config, *, transport=None, tls_context=None, clock=None, cooldown=None):
        origin = _origin(api_origin)
        if not isinstance(approval, WorkerApproval) or approval.api_origin != origin:
            raise WorkerTransportError("worker_approval_origin_mismatch")
        canonical = _canonical_configuration(config)
        if _runtime_configuration(config)["_runtime_config_sha256"] != approval.configuration_sha256:
            raise WorkerTransportError("worker_configuration_changed")
        if tls_context is not None and (not isinstance(tls_context, ssl.SSLContext)
                or not tls_context.check_hostname or tls_context.verify_mode != ssl.CERT_REQUIRED):
            raise WorkerTransportError("worker_tls_verification_required")
        self.approval, self.config, self.origin = approval, canonical, origin
        self.cooldown = cooldown
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        async def dedicated_authority_only(request):
            # HTTPX otherwise retains Set-Cookie from an edge/app response.
            # Strip at the last build boundary, including manually seeded jars.
            request.headers.pop("Cookie", None)
        self.client = httpx.AsyncClient(base_url=origin, headers=credential.authorization(),
            verify=tls_context if tls_context is not None else True, trust_env=False, follow_redirects=False,
            timeout=httpx.Timeout(15, connect=5, read=15, write=15, pool=5),
            limits=httpx.Limits(max_connections=2, max_keepalive_connections=2), transport=transport,
            event_hooks={"request": [dedicated_authority_only]})

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        await self.aclose()

    async def aclose(self):
        await self.client.aclose()

    async def _request(self, method, path, *, payload=None, key=None, maximum=65_536, request_maximum=300_000):
        body = _json_bytes(payload) if payload is not None else None
        if body is not None and len(body) > request_maximum:
            raise WorkerTransportError("worker_request_too_large")
        headers = {"Content-Type": "application/json"}
        if key is not None:
            if not isinstance(key, str) or not _OPAQUE.fullmatch(key):
                raise WorkerTransportError("worker_invalid_retry_key")
            headers["Idempotency-Key"] = key
        try:
            async with asyncio.timeout(30):
                async with self.client.stream(method, _API + path, content=body, headers=headers) as response:
                    status = response.status_code
                    if 300 <= status < 400:
                        raise WorkerTransportError("worker_redirect_rejected", status_code=status)
                    if status == 204:
                        return None
                    if not 200 <= status < 300:
                        code = "worker_http_unauthorized" if status in (401, 403) else (
                            "worker_claim_stale" if status in (409, 410) else "worker_http_rejected")
                        raise WorkerTransportError(code, status_code=status)
                    declared = response.headers.get("content-length")
                    if declared is not None and (not declared.isdecimal() or int(declared) > maximum):
                        raise WorkerTransportError("worker_response_too_large")
                    if response.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
                        raise WorkerTransportError("worker_invalid_response")
                    chunks, size = [], 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > maximum:
                            raise WorkerTransportError("worker_response_too_large")
                        chunks.append(chunk)
                    data = _json_load(b"".join(chunks))
                    if not isinstance(data, dict):
                        raise ValueError
                    return data
        except WorkerTransportError:
            raise
        except (httpx.HTTPError, TimeoutError, OSError):
            raise WorkerTransportError("worker_transport_unavailable") from None
        except (ValueError, TypeError, RecursionError, UnicodeError):
            raise WorkerTransportError("worker_invalid_response") from None

    async def _retry(self, method, path, **kwargs):
        for attempt in range(3):
            try:
                return await self._request(method, path, **kwargs)
            except WorkerTransportError as exc:
                if attempt == 2 or not (exc.code == "worker_transport_unavailable"
                        or exc.status_code is not None and exc.status_code >= 500):
                    raise
                await asyncio.sleep(.25 * (attempt + 1))

    def _binding_matches(self, value):
        return (isinstance(value, dict) and value.get("policy_ref") == self.approval.policy_ref
                and type(value.get("config_epoch")) is int and value["config_epoch"] == self.approval.config_epoch
                and value.get("configuration_sha256") == self.approval.configuration_sha256)

    async def capabilities(self):
        result = await self._request("GET", "/capabilities")
        if (not isinstance(result, dict) or set(result) != {"authenticated", "capabilities", "policy_ref",
                "config_epoch", "configuration_sha256", "expires_at"} or result["authenticated"] is not True
                or not isinstance(result["capabilities"], list) or len(result["capabilities"]) != 3
                or set(result["capabilities"]) != _CAPABILITIES or not self._binding_matches(result)
                or _utc(result["expires_at"]) <= self.clock()):
            raise WorkerTransportError("worker_capabilities_mismatch")
        return result

    def _task(self, task, kind):
        fields = {"version", "id", "kind", "nonce", "attempt", "lease_token", "configuration_sha256", "policy_ref",
                  "config_epoch", "definition_key", "url", "source", "lease_until", "deadline", "limits"}
        if (not isinstance(task, dict) or set(task) != fields or type(task["version"]) is not int or task["version"] != 1
                or task["kind"] != kind or not self._binding_matches(task)
                or any(not isinstance(task[k], str) or not _OPAQUE.fullmatch(task[k])
                       for k in ("id", "nonce", "lease_token"))
                or not isinstance(task["definition_key"], str) or not _DIGEST.fullmatch(task["definition_key"])
                or type(task["attempt"]) is not int or task["attempt"] < 1 or not isinstance(task["source"], dict)):
            raise WorkerTransportError("worker_invalid_task")
        limits = task["limits"]
        if (not isinstance(limits, dict) or set(limits) != {"max_products", "max_pages", "max_response_bytes"}
                or any(type(limits[k]) is not int or limits[k] < 1 for k in limits)
                or limits["max_products"] > 10000 or limits["max_pages"] > 750
                or limits["max_response_bytes"] > (2_000_000 if kind == "preview" else 12_000_000)):
            raise WorkerTransportError("worker_invalid_task")
        try:
            url = canonicalize_url(task["url"])
            if url != task["url"] or canonicalize_url(task["source"].get("url", url)) != url:
                raise ValueError
            from .preview import _preview_profile
            profile = _preview_profile(url, self.config) if kind == "preview" else profile_for_url(url, self.config)
            supplied_sort = [v for k, v in parse_qsl(urlsplit(url).query, keep_blank_values=True)
                             if k in {"sort", "sort_by", "sortBy"}]
            if (profile is None or task["source"].get("profile_id", profile["id"]) != profile["id"]
                    or task["source"].get("sort", "best_selling") != "best_selling"
                    or len(supplied_sort) > 1 or any(v != "bestSell" for v in supplied_sort)
                    or task["source"].get("definition_key", task["definition_key"]) != task["definition_key"]):
                raise ValueError
        except (ValueError, TypeError):
            raise WorkerTransportError("worker_task_source_invalid") from None
        deadline, lease = _utc(task["deadline"]), _utc(task["lease_until"])
        remaining = (deadline - self.clock()).total_seconds()
        if not 0 < remaining <= (210 if kind == "preview" else 1200) or not self.clock() < lease <= deadline:
            raise WorkerTransportError("worker_task_expired")
        return task

    async def claim(self, kind, request_key):
        if kind not in {"preview", "collection"}:
            raise WorkerTransportError("worker_invalid_kind")
        result = await self._retry("POST", "/claims", payload={"kind": kind,
            "configuration_sha256": self.approval.configuration_sha256}, key=request_key)
        if result is None:
            return None
        if set(result) != {"task"}:
            raise WorkerTransportError("worker_invalid_task")
        return self._task(result["task"], kind)

    def proof(self, task):
        if (not isinstance(task, dict) or not self._binding_matches(task)
                or task.get("kind") not in {"preview", "collection"}
                or any(not isinstance(task.get(k), str) or not _OPAQUE.fullmatch(task[k])
                       for k in ("id", "nonce", "lease_token"))
                or not isinstance(task.get("definition_key"), str) or not _DIGEST.fullmatch(task["definition_key"])
                or type(task.get("attempt")) is not int or task["attempt"] < 1):
            raise WorkerTransportError("worker_invalid_task")
        return {k: task[k] for k in _PROOF_FIELDS}

    async def heartbeat(self, task):
        result = await self._request("POST", "/tasks/" + task["id"] + "/heartbeat", payload=self.proof(task))
        if (not isinstance(result, dict) or set(result) != {"lease_until", "deadline"}
                or result["deadline"] != task["deadline"]):
            raise WorkerTransportError("worker_invalid_heartbeat")
        lease = _utc(result["lease_until"])
        if not self.clock() < lease <= _utc(task["deadline"]) or lease < _utc(task["lease_until"]):
            raise WorkerTransportError("worker_claim_stale")
        task["lease_until"] = result["lease_until"]
        return result

    async def submit(self, task, *, result=None, error_code=None):
        if (result is None) == (error_code is None):
            raise WorkerTransportError("worker_invalid_payload")
        payload = {"claim": self.proof(task)}
        if error_code is not None:
            if error_code not in (_PREVIEW_ERRORS if task["kind"] == "preview" else _COLLECTION_ERRORS):
                raise WorkerTransportError("worker_invalid_error_code")
            payload["error_code"] = error_code
        else:
            public = _transport_result(result)
            if len(_json_bytes(public)) > task["limits"]["max_response_bytes"]:
                raise WorkerTransportError("worker_request_too_large")
            payload["result"] = public
        receipt = await self._retry("PUT", "/tasks/" + task["id"] + "/result", payload=payload,
                                    request_maximum=task["limits"]["max_response_bytes"] + 8192)
        if (not isinstance(receipt, dict) or not {"status", "receipt_id", "task_id", "result_sha256"} <= set(receipt)
                or set(receipt) - {"status", "receipt_id", "task_id", "result_sha256", "reason_code"}
                or receipt["task_id"] != task["id"] or receipt["status"] not in {"accepted", "failed", "rejected"}
                or "reason_code" in receipt and (not isinstance(receipt["reason_code"], str)
                    or not re.fullmatch(r"[a-z_]{1,100}", receipt["reason_code"]))
                or not isinstance(receipt["receipt_id"], str) or not _OPAQUE.fullmatch(receipt["receipt_id"])
                or not isinstance(receipt["result_sha256"], str) or not _DIGEST.fullmatch(receipt["result_sha256"])):
            raise WorkerTransportError("worker_invalid_receipt")
        return receipt

    async def _heartbeat_loop(self, task):
        while True:
            remaining = (_utc(task["lease_until"]) - self.clock()).total_seconds()
            if remaining <= 0:
                raise WorkerTransportError("worker_claim_stale")
            await asyncio.sleep(min(5, remaining / 3))
            remaining = (_utc(task["lease_until"]) - self.clock()).total_seconds()
            if remaining <= 0:
                raise WorkerTransportError("worker_claim_stale")
            try:
                await asyncio.wait_for(self.heartbeat(task), timeout=remaining)
            except TimeoutError:
                raise WorkerTransportError("worker_claim_stale") from None

    async def _guarded(self, awaitable, heartbeat, task):
        operation = asyncio.create_task(awaitable)
        try:
            remaining = (_utc(task["deadline"]) - self.clock()).total_seconds()
            if remaining <= 0:
                raise WorkerTransportError("worker_task_expired")
            done, _ = await asyncio.wait({operation, heartbeat}, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
            if heartbeat in done:
                await heartbeat
                raise WorkerTransportError("worker_claim_stale")
            if operation not in done:
                raise WorkerTransportError("worker_task_expired")
            return await operation
        finally:
            if not operation.done():
                operation.cancel()
            await asyncio.gather(operation, return_exceptions=True)

    async def _submit_with_reconciliation(self, task, heartbeat, *, result=None, error_code=None):
        try:
            return await self._guarded(self.submit(task, result=result, error_code=error_code), heartbeat, task)
        except WorkerTransportError as exc:
            if exc.code not in {"worker_claim_stale", "worker_task_expired", "worker_transport_unavailable"}:
                raise
            # This is only replay of an immutable finished result, never fresh
            # collection or a lease extension. The server may return its committed
            # receipt after expiry; an uncommitted stale submission is rejected.
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
            return await self.submit(task, result=result, error_code=error_code)

    async def run_once(self, kind, request_key=None):
        if self.cooldown is not None and self.cooldown.remaining():
            return None
        await self.capabilities()
        task = await self.claim(kind, request_key or uuid4().hex)
        if task is None:
            return None
        from .preview import PreviewWorkerError, collection_in_worker, preview_in_worker
        heartbeat = asyncio.create_task(self._heartbeat_loop(task))
        try:
            try:
                operation = (preview_in_worker(task["url"], self.config) if kind == "preview" else
                             collection_in_worker(task["source"], self.config))
                result = await self._guarded(operation, heartbeat, task)
            except WorkerTransportError:
                raise
            except Exception as exc:
                code = getattr(exc, "code", None) if isinstance(exc, PreviewWorkerError) else None
                if kind == "collection":
                    code = {"preview_worker_timeout": "collection_timeout",
                            "preview_worker_response_too_large": "collection_response_too_large",
                            "preview_worker_invalid_response": "collection_invalid_response"}.get(code, code)
                allowed = _PREVIEW_ERRORS if kind == "preview" else _COLLECTION_ERRORS
                if code not in allowed:
                    code = "preview_worker_unavailable" if kind == "preview" else (
                        "collection_timeout" if isinstance(exc, TimeoutError) else "collection_failed")
                return await self._submit_with_reconciliation(task, heartbeat, error_code=code)
            if self.cooldown is not None:
                limited, delay = observed_rate_limit(result)
                if limited:
                    self.cooldown.defer(delay)
            try:
                return await self._submit_with_reconciliation(task, heartbeat, result=result)
            except WorkerTransportError as exc:
                if exc.code != "worker_request_too_large":
                    raise
                code = "preview_worker_response_too_large" if kind == "preview" else "collection_response_too_large"
                return await self._submit_with_reconciliation(task, heartbeat, error_code=code)
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
