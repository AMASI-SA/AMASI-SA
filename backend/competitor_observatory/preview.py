"""A bounded JSON bridge to a separate browser-worker Python environment.

The web environment needs neither Playwright nor Chromium. Only the explicitly
configured child interpreter imports the public-page browser collector.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import signal
import sys
from urllib.parse import urlsplit

from .safety import canonicalize_url, profile_for_url

MAX_REQUEST_BYTES = 300_000
MAX_RESPONSE_BYTES = 2_000_000
MAX_COLLECTION_RESPONSE_BYTES = 12_000_000
PREVIEW_TIMEOUT_SECONDS = 210
COLLECTION_TIMEOUT_SECONDS = 1150
_PREVIEW_SLOTS = asyncio.Semaphore(2)


class PreviewWorkerError(RuntimeError):
    def __init__(self, code, status_code=503):
        super().__init__(code)
        self.code = code
        self.status_code = status_code


def _preview_profile(url, config):
    profile = profile_for_url(url, config)
    if profile is not None:
        return profile
    parts = urlsplit(url)
    for candidate in config.get("profiles", []):
        if (candidate.get("host") == parts.hostname and parts.path in candidate.get("entry_paths", [])
                and candidate.get("default_list_path")):
            mapped = parts._replace(path=candidate["default_list_path"]).geturl()
            if profile_for_url(mapped, {"profiles": [candidate]}) is not None:
                return candidate
    return None


def _worker_environment():
    keys = {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "HOME", "LOCALAPPDATA", "PATH",
            "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "PLAYWRIGHT_BROWSERS_PATH"}
    result = {key: value for key, value in os.environ.items() if key.upper() in keys}
    result.update({"PYTHONPATH": str(Path(__file__).resolve().parents[1]),
                   "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1",
                   "PYTHONDONTWRITEBYTECODE": "1"})
    return result


async def _terminate(process):
    if process.returncode is not None:
        return
    if os.name == "nt":
        # Kill only this task's child tree; browser grandchildren must not outlive
        # a timed-out request. No shell or user-supplied command text is used.
        command = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe")
        try:
            killer = await asyncio.create_subprocess_exec(command, "/PID", str(process.pid), "/T", "/F",
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL, creationflags=0x08000000)
            await asyncio.wait_for(killer.wait(), timeout=5)
        except (OSError, asyncio.TimeoutError):
            process.kill()
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    await asyncio.wait_for(process.wait(), timeout=5)


async def _exchange(process, payload, *, maximum=None):
    process.stdin.write(payload)
    await process.stdin.drain()
    process.stdin.close()
    chunks, size = [], 0
    while True:
        chunk = await process.stdout.read(65536)
        if not chunk:
            break
        size += len(chunk)
        if size > (MAX_RESPONSE_BYTES if maximum is None else maximum):
            raise PreviewWorkerError("preview_worker_response_too_large")
        chunks.append(chunk)
    await process.wait()
    return b"".join(chunks)


async def preview_in_worker(url, config):
    # Limit browser pressure independently from the operational request pool.
    canonical = canonicalize_url(url)
    if _preview_profile(canonical, config) is None:
        return {"supported": False, "sort_verified": False, "sample": [], "suggested_sources": [],
                "error_code": "unsupported_source"}
    try:
        await asyncio.wait_for(_PREVIEW_SLOTS.acquire(), timeout=1)
    except asyncio.TimeoutError as exc:
        raise PreviewWorkerError("preview_worker_busy") from exc
    try:
        return await _run_preview_in_worker(canonical, config)
    finally:
        _PREVIEW_SLOTS.release()


async def _run_preview_in_worker(url, config):
    canonical = canonicalize_url(url)
    profile = _preview_profile(canonical, config)
    if profile is None:
        return {"supported": False, "sort_verified": False, "sample": [], "suggested_sources": [],
                "error_code": "unsupported_source"}
    request = {"url": canonical, "config": _child_configuration(profile)}
    return await _run_browser_child(request, preview=True)


def _child_configuration(profile):
    # A private profile may contain local probe paths or unrelated fields. The
    # browser receives only the same canonical collector policy used for its hash.
    from .config_store import _canonical_configuration
    return _canonical_configuration({"version": 1, "profiles": [profile],
                                     "timezone": "Asia/Riyadh", "schedule_times": []})


async def collection_in_worker(source, config):
    """A collection browser has the same filtered environment as a preview."""
    if not isinstance(source, dict):
        raise PreviewWorkerError("collection_worker_invalid_source")
    canonical = canonicalize_url(source.get("url", ""))
    profile = profile_for_url(canonical, config)
    if profile is None or source.get("profile_id", profile["id"]) != profile["id"] or source.get("sort") != "best_selling":
        return {"products": [], "complete": False, "sort_verified": False,
                "evidence": {"reason": "unsupported_source"}, "error_code": "unsupported_source"}
    try:
        await asyncio.wait_for(_PREVIEW_SLOTS.acquire(), timeout=1)
    except asyncio.TimeoutError as exc:
        raise PreviewWorkerError("collection_worker_busy") from exc
    try:
        public_source = {k: source[k] for k in ("id", "url", "store_name", "scope", "sort", "profile_id") if k in source}
        public_source["url"] = canonical
        request = {"kind": "collection", "source": public_source, "config": _child_configuration(profile)}
        return await _run_browser_child(request, preview=False)
    finally:
        _PREVIEW_SLOTS.release()


async def _run_browser_child(request, *, preview):
    selected = os.environ.get("COMPETITOR_OBSERVATORY_WORKER_PYTHON")
    interpreter = Path(selected).expanduser() if selected else None
    if interpreter is None or not interpreter.is_absolute() or not interpreter.is_file():
        raise PreviewWorkerError("preview_worker_not_configured")
    # Preserve the venv path rather than resolving its Python symlink to the
    # system interpreter. The path comes from server configuration, never input.
    payload = json.dumps(request, ensure_ascii=True, allow_nan=False).encode("utf-8")
    if len(payload) > MAX_REQUEST_BYTES:
        raise PreviewWorkerError("preview_worker_configuration_too_large")
    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            str(interpreter), "-m", "competitor_observatory.preview", "--worker",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            cwd=str(Path(__file__).resolve().parents[1]), env=_worker_environment(),
            **({"creationflags": 0x08000000} if os.name == "nt" else {"start_new_session": True}),
        )
        exchange = (_exchange(process, payload) if preview else
                    _exchange(process, payload, maximum=MAX_COLLECTION_RESPONSE_BYTES))
        output = await asyncio.wait_for(exchange,
            timeout=PREVIEW_TIMEOUT_SECONDS if preview else COLLECTION_TIMEOUT_SECONDS)
        if process.returncode != 0:
            raise PreviewWorkerError("preview_worker_unavailable")
        result = json.loads(output)
        if (not isinstance(result, dict) or preview and not isinstance(result.get("supported"), bool)
                or not preview and (not isinstance(result.get("complete"), bool) or not isinstance(result.get("products"), list))):
            raise PreviewWorkerError("preview_worker_invalid_response")
        return result
    except asyncio.TimeoutError as exc:
        raise PreviewWorkerError("preview_worker_timeout") from exc
    except (OSError, ValueError) as exc:
        raise PreviewWorkerError("preview_worker_unavailable") from exc
    finally:
        if process is not None and process.returncode is None:
            await _terminate(process)


async def _worker():
    from .collector import collect_source, preview_source

    raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
    if len(raw) > MAX_REQUEST_BYTES:
        return 2
    try:
        request = json.loads(raw)
        kind = request.get("kind", "preview")
        if kind == "preview" and set(request) <= {"kind", "url", "config"}:
            result = await asyncio.wait_for(preview_source(request["url"], request["config"]), timeout=180)
            maximum = MAX_RESPONSE_BYTES
        elif kind == "collection" and set(request) == {"kind", "source", "config"}:
            result = await asyncio.wait_for(collect_source(request["source"], request["config"]), timeout=1000)
            maximum = MAX_COLLECTION_RESPONSE_BYTES
        else:
            return 2
        raw_response = json.dumps(result, ensure_ascii=True, allow_nan=False).encode("utf-8")
        if len(raw_response) > maximum:
            return 2
        sys.stdout.buffer.write(raw_response)
        sys.stdout.buffer.flush()
        return 0
    except Exception:
        return 2


if __name__ == "__main__":
    if sys.argv[1:] != ["--worker"]:
        raise SystemExit(2)
    raise SystemExit(asyncio.run(_worker()))
