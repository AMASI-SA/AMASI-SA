"""One-use loopback form for an already authenticated project proxy.

No credential is accepted via CLI, environment, config, GET or a status API.
The Mongo URI exists only in the submitted form and process/driver memory.
This does not claim that Python reference removal securely erases memory.
Actual proxy authentication must be independently observed before launch.
"""
from __future__ import annotations

import argparse
import contextlib
import html
import json
import logging
import multiprocessing
import os
import pathlib
import re
import resource
import secrets
import stat
import sys
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

MAX_BODY = 16_384
MAX_URI = 4_096
IDLE_SECONDS = 900
CAPTURE_SECONDS = 1_200
FINAL_SECONDS = 120


@dataclass(frozen=True)
class FormConfig:
    public_origin: str
    port: int
    auth_mode: str
    unauthenticated_proxy_status: int
    same_origin_login_redirect: bool
    auth_checked_at: float
    proxy_host: str | None = None

    def validate(self, *, now: float | None = None) -> None:
        u = urlsplit(self.public_origin)
        if (u.scheme != "https" or not u.hostname or u.username or u.password
                or u.path or u.query or u.fragment or u.port is not None):
            raise ValueError("invalid_public_origin")
        if type(self.port) is not int or not 1024 <= self.port <= 65535:
            raise ValueError("invalid_loopback_port")
        if self.proxy_host is not None:
            # The authenticated project proxy can replace Host with its own
            # same-project cluster hostname. Accept only the measured value
            # supplied in private configuration, never arbitrary forwarded
            # headers, a different project, or a whole trusted domain.
            public = re.fullmatch(r"(vscode-[a-z0-9-]+)\.preview\.emergentagent\.com", u.hostname)
            if (not isinstance(self.proxy_host, str) or public is None
                    or re.fullmatch(re.escape(public.group(1))
                        + r"\.cluster-[0-9]+\.preview\.emergentcf\.cloud", self.proxy_host) is None):
                raise ValueError("invalid_same_project_proxy_host")
        if (self.auth_mode != "password" or self.unauthenticated_proxy_status != 302
                or self.same_origin_login_redirect is not True):
            raise ValueError("private_proxy_not_proved")
        current = time.time() if now is None else now
        if not isinstance(self.auth_checked_at, (int, float)) or not 0 <= current - self.auth_checked_at <= 900:
            raise ValueError("stale_proxy_auth_evidence")

    @property
    def allowed_hosts(self) -> set[str]:
        hosts = {urlsplit(self.public_origin).netloc, f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        if self.proxy_host is not None:
            hosts.add(self.proxy_host)
        return hosts


def safe_receipt(value: Any) -> dict[str, Any]:
    """Only fixed non-financial metadata may cross the worker/status boundary."""
    if not isinstance(value, dict):
        raise ValueError("invalid_receipt")
    allowed = {"source_git_sha", "snapshot_read_concern", "collections", "documents", "bytes", "sha256"}
    if set(value) != allowed:
        raise ValueError("invalid_receipt_fields")
    if not isinstance(value["source_git_sha"], str) or not re.fullmatch(r"[0-9a-f]{40}", value["source_git_sha"]):
        raise ValueError("invalid_source_receipt")
    if value["snapshot_read_concern"] is not True:
        raise ValueError("snapshot_not_proved")
    for key in ("collections", "documents", "bytes"):
        if type(value[key]) is not int or value[key] < 1:
            raise ValueError("invalid_count_receipt")
    if not isinstance(value["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", value["sha256"]):
        raise ValueError("invalid_digest_receipt")
    return {key: value[key] for key in sorted(allowed)}


def _child(capture: Callable, uri: str, capture_config: Any, pipe: Any, inherited_socket: Any) -> None:
    """A separate bounded process owns the driver and exits after one read."""
    inherited_socket.close()
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    sink_fd = os.open(os.devnull, os.O_WRONLY)
    os.dup2(sink_fd, 1)
    os.dup2(sink_fd, 2)
    if sink_fd > 2:
        os.close(sink_fd)
    logging.disable(logging.CRITICAL)
    sys.tracebacklimit = 0
    sys.unraisablehook = lambda _: None
    outcome: dict[str, Any] = {"ok": False}
    try:
        # Third-party diagnostics must never echo a credential or server message.
        with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            outcome = {"ok": True, "receipt": safe_receipt(capture(uri, capture_config))}
    except BaseException:
        outcome = {"ok": False}
    finally:
        uri = ""
        try:
            pipe.send_bytes(json.dumps(outcome, separators=(",", ":")).encode())
        except BaseException:
            pass
        pipe.close()


class CaptureServer(HTTPServer):
    allow_reuse_address = False

    def __init__(self, form: FormConfig, capture_config: Any, capture: Callable):
        form.validate()
        self.form = form
        self.capture_config = capture_config
        self.capture = capture
        budget = getattr(capture_config, "timeout_seconds", CAPTURE_SECONDS)
        self.capture_seconds = min(CAPTURE_SECONDS, budget + 30) if type(budget) is int and budget > 0 else CAPTURE_SECONDS
        self.nonce = secrets.token_urlsafe(32)
        self.state = "waiting"
        self.started = time.monotonic()
        self.worker_started: float | None = None
        self.finished: float | None = None
        self.worker: Any = None
        self.pipe: Any = None
        self.receipt: dict[str, Any] | None = None
        super().__init__(("127.0.0.1", form.port), FormHandler)
        self.timeout = 1

    def handle_error(self, request: Any, client_address: Any) -> None:
        # BaseServer otherwise prints a traceback, possibly containing input.
        pass

    def begin(self, uri: str) -> None:
        if self.state != "waiting":
            raise ValueError("already_used")
        self.state = "running"
        self.nonce = ""
        self.worker_started = time.monotonic()
        # Spawn transports arguments through an anonymous pipe, not argv/env,
        # and avoids inheriting unrelated process state or forking live threads.
        ctx = multiprocessing.get_context("spawn")
        self.pipe, child_pipe = ctx.Pipe(duplex=False)
        self.worker = ctx.Process(target=_child, args=(self.capture, uri, self.capture_config, child_pipe, self.socket))
        try:
            self.worker.start()
        except BaseException:
            self.state = "failed"
            self.finished = time.monotonic()
        finally:
            child_pipe.close()
            uri = ""

    def tick(self) -> None:
        now = time.monotonic()
        if self.state == "waiting":
            try:
                self.form.validate()
                still_fresh = now - self.started <= IDLE_SECONDS
            except ValueError:
                still_fresh = False
            if not still_fresh:
                self.nonce = ""
                self.state = "expired"
                self.finished = now
        if self.state != "running":
            return
        if self.worker_started is None or now - self.worker_started > self.capture_seconds:
            self.worker.terminate()
            self.worker.join(timeout=2)
            self.state = "failed"
            self.finished = now
            return
        if self.pipe.poll():
            try:
                result = json.loads(self.pipe.recv_bytes(maxlength=8192))
                if result.get("ok") is not True:
                    raise ValueError("capture_failed")
                self.receipt = safe_receipt(result["receipt"])
                self.state = "succeeded"
            except BaseException:
                self.state = "failed"
            self.finished = now
            self.worker.join(timeout=2)
            if self.worker.is_alive():
                self.worker.terminate()
                self.worker.join(timeout=2)
                self.state = "failed"
                self.receipt = None
            self.pipe.close()
        elif not self.worker.is_alive():
            self.state = "failed"
            self.finished = now

    def close_capture(self) -> None:
        if self.worker is not None and self.worker.is_alive():
            self.worker.terminate()
            self.worker.join(timeout=2)
        if self.pipe is not None:
            self.pipe.close()
        self.server_close()


class FormHandler(BaseHTTPRequestHandler):
    server: CaptureServer
    server_version = "PrivateRead"
    sys_version = ""

    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(5)

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        self._respond(code, "Request rejected.")

    def _respond(self, code: int, body: str, *, location: str | None = None) -> None:
        encoded = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'none'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        self.send_header("Connection", "close")
        if location is not None:
            self.send_header("Location", location)
        self.end_headers()
        self.wfile.write(encoded)
        self.close_connection = True

    def _valid_host_path(self) -> str | None:
        hosts = self.headers.get_all("Host", [])
        if len(hosts) != 1 or hosts[0] not in self.server.form.allowed_hosts:
            return None
        parsed = urlsplit(self.path)
        if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
            return None
        return parsed.path

    def do_GET(self) -> None:
        self.server.tick()
        path = self._valid_host_path()
        if path not in ("/", "/status"):
            self._respond(404, "Request rejected.")
            return
        if path == "/" and self.server.state == "waiting":
            nonce = html.escape(self.server.nonce, quote=True)
            body = f'''<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8">
<title>قراءة خاصة لقاعدة الإنتاج</title><h1>قراءة قاعدة البيانات فقط</h1>
<p>اتصال لمرة واحدة لقراءة الأسبوع المطلوب. تحفظ النسخة داخل بيئة المشروع الخاصة.</p>
<form method="post" action="./capture" autocomplete="off">
<input type="hidden" name="nonce" value="{nonce}">
<label for="mongo_uri">رابط MongoDB للإنتاج</label>
<input id="mongo_uri" name="mongo_uri" type="password" autocomplete="off" spellcheck="false" required maxlength="4096">
<button type="submit">بدء القراءة فقط</button></form></html>'''
            self._respond(200, body)
            return
        messages = {"waiting": "بانتظار الاتصال.", "running": "جارٍ تنفيذ القراءة الخاصة.",
                    "succeeded": "اكتمل حفظ القراءة الخاصة. المطابقة المالية خطوة مستقلة.",
                    "failed": "لم تكتمل القراءة. لم يصدر اعتماد للمطابقة.", "expired": "انتهت صلاحية النموذج."}
        body = '<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8"><title>حالة القراءة</title><h1>حالة القراءة الخاصة</h1>'
        body += f'<p data-testid="capture-state" data-state="{self.server.state}">{messages[self.server.state]}</p>'
        if self.server.receipt:
            body += '<pre data-testid="capture-receipt">' + html.escape(json.dumps(self.server.receipt, sort_keys=True)) + '</pre>'
        body += '<a href="./status">تحديث الحالة</a></html>'
        self._respond(200, body)

    def do_POST(self) -> None:
        self.server.tick()
        path = self._valid_host_path()
        origins = self.headers.get_all("Origin", [])
        if path != "/capture" or origins != [self.server.form.public_origin]:
            self._respond(403, "Request rejected.")
            return
        if self.server.state != "waiting":
            self._respond(409, "This form has already been used or expired.")
            return
        if self.headers.get("Transfer-Encoding") or self.headers.get_content_type() != "application/x-www-form-urlencoded":
            self._respond(400, "Request rejected.")
            return
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,6}", lengths[0]):
            self._respond(400, "Request rejected.")
            return
        length = int(lengths[0])
        if not 1 <= length <= MAX_BODY:
            self._respond(413, "Request rejected.")
            return
        body = b""
        fields: dict[str, list[str]] = {}
        uri = ""
        try:
            body = self.rfile.read(length)
            if len(body) != length:
                raise ValueError("truncated_body")
            fields = parse_qs(body.decode("utf-8", errors="strict"), keep_blank_values=True,
                              strict_parsing=True, max_num_fields=4, encoding="utf-8", errors="strict")
            if set(fields) != {"nonce", "mongo_uri"} or any(len(x) != 1 for x in fields.values()):
                raise ValueError("invalid_form_fields")
            if not secrets.compare_digest(fields["nonce"][0], self.server.nonce):
                self._respond(403, "Request rejected.")
                return
            uri = fields["mongo_uri"][0]
            if not 1 <= len(uri) <= MAX_URI or not uri.startswith(("mongodb://", "mongodb+srv://")) or any(ord(c) < 32 for c in uri):
                raise ValueError("invalid_connection_input")
            self.server.begin(uri)
            self._respond(303, "", location="./status")
        except (ValueError, UnicodeError, TimeoutError, OSError):
            self._respond(400, "Request rejected.")
        finally:
            body = b""
            fields.clear()
            uri = ""


def load_private_config(path: pathlib.Path) -> tuple[FormConfig, Any]:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "r") as handle:
        st = os.fstat(handle.fileno())
        if not stat.S_ISREG(st.st_mode) or stat.S_IMODE(st.st_mode) != 0o600 or st.st_uid != os.getuid():
            raise ValueError("config_must_be_private_regular_file")
        data = json.load(handle)
    if set(data) != {"form", "capture"}:
        raise ValueError("invalid_config_fields")
    form = FormConfig(**data["form"])
    form.validate()
    from typed_snapshot_capture import CaptureConfig
    capture_config = CaptureConfig(**data["capture"])
    return form, capture_config


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=pathlib.Path, required=True)
    args = parser.parse_args()
    server: CaptureServer | None = None
    try:
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        form, config = load_private_config(args.config)
        from typed_snapshot_capture import capture
        server = CaptureServer(form, config, capture)
        print("PRIVATE_SNAPSHOT_FORM_READY " + json.dumps({"port": form.port, "loopback_only": True, "single_use": True}), flush=True)
        while True:
            server.handle_request()
            server.tick()
            if server.finished is not None and time.monotonic() - server.finished > FINAL_SECONDS:
                break
        print("PRIVATE_SNAPSHOT_FORM_CLOSED " + json.dumps({"state": server.state, "receipt": server.receipt}), flush=True)
        return 0 if server.state == "succeeded" else 1
    except BaseException:
        print("PRIVATE_SNAPSHOT_FORM_FAILED", flush=True)
        return 1
    finally:
        if server is not None:
            server.close_capture()


if __name__ == "__main__":
    raise SystemExit(main())
