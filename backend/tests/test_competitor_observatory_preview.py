import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from competitor_observatory import preview

CONFIG = {"profiles": [{"id": "synthetic", "host": "catalog.example", "store_name": "Synthetic store",
                         "allowed_hosts": ["catalog.example"], "list_paths": ["/products"]}]}


class Input:
    def __init__(self):
        self.data = b""

    def write(self, value):
        self.data += value

    async def drain(self):
        pass

    def close(self):
        pass


class Process:
    returncode = None
    pid = 12345

    def __init__(self, result):
        self.stdin = Input()
        self.stdout = asyncio.StreamReader()
        self.stdout.feed_data(result)
        self.stdout.feed_eof()

    async def wait(self):
        self.returncode = 0
        return 0


@pytest.mark.asyncio
async def test_preview_runs_separate_interpreter_without_operational_secrets(tmp_path, monkeypatch):
    interpreter = tmp_path / "worker-python"
    interpreter.touch()
    monkeypatch.setenv("COMPETITOR_OBSERVATORY_WORKER_PYTHON", str(interpreter))
    monkeypatch.setenv("JWT_SECRET", "synthetic-test-value")
    monkeypatch.setenv("MONGO_URL", "mongodb://synthetic.invalid")
    monkeypatch.setenv("HTTP_PROXY", "http://synthetic.invalid")
    process = Process(json.dumps({"supported": True, "sort_verified": True, "sample": []}).encode())
    calls = []

    async def create(*args, **kwargs):
        calls.append((args, kwargs))
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    result = await preview.preview_in_worker("https://catalog.example/products?utm_source=test", CONFIG)
    assert result["supported"]
    args, kwargs = calls[0]
    assert args == (str(interpreter), "-m", "competitor_observatory.preview", "--worker")
    assert not {"JWT_SECRET", "MONGO_URL", "HTTP_PROXY", "COMPETITOR_OBSERVATORY_MONGO_URL"} & kwargs["env"].keys()
    assert kwargs.get("shell") is None
    payload = json.loads(process.stdin.data)
    assert payload["url"] == "https://catalog.example/products"
    assert payload["config"]["profiles"][0]["id"] == "synthetic"


@pytest.mark.asyncio
async def test_missing_worker_reports_unavailable_instead_of_unsupported_store(monkeypatch):
    monkeypatch.delenv("COMPETITOR_OBSERVATORY_WORKER_PYTHON", raising=False)
    with pytest.raises(preview.PreviewWorkerError) as error:
        await preview.preview_in_worker("https://catalog.example/products", CONFIG)
    assert error.value.code == "preview_worker_not_configured"
    result = await preview.preview_in_worker("https://other.example/products", CONFIG)
    assert result["supported"] is False and result["error_code"] == "unsupported_source"


@pytest.mark.asyncio
async def test_store_homepage_reaches_private_default_list_in_separate_worker(tmp_path, monkeypatch):
    interpreter = tmp_path / "worker-python"
    interpreter.touch()
    monkeypatch.setenv("COMPETITOR_OBSERVATORY_WORKER_PYTHON", str(interpreter))
    config = {"profiles": [{**CONFIG["profiles"][0], "entry_paths": ["/"], "default_list_path": "/products"}]}
    process = Process(json.dumps({"supported": True, "sort_verified": True, "sample": []}).encode())

    async def create(*args, **kwargs):
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    assert (await preview.preview_in_worker("https://catalog.example/", config))["supported"]
    request = json.loads(process.stdin.data)
    assert request["url"] == "https://catalog.example/"
    assert request["config"]["profiles"][0]["default_list_path"] == "/products"


@pytest.mark.asyncio
async def test_oversized_worker_reply_is_bounded_and_process_is_cleaned_up(tmp_path, monkeypatch):
    interpreter = tmp_path / "worker-python"
    interpreter.touch()
    monkeypatch.setenv("COMPETITOR_OBSERVATORY_WORKER_PYTHON", str(interpreter))
    process = Process(b"x" * 101)
    monkeypatch.setattr(preview, "MAX_RESPONSE_BYTES", 100)
    closed = []

    async def create(*args, **kwargs):
        return process

    async def terminate(proc):
        closed.append(proc)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    monkeypatch.setattr(preview, "_terminate", terminate)
    with pytest.raises(preview.PreviewWorkerError, match="preview_worker_response_too_large"):
        await preview.preview_in_worker("https://catalog.example/products", CONFIG)
    assert closed == [process]


def test_actual_child_json_protocol_needs_no_browser_in_web_environment():
    backend = Path(__file__).resolve().parents[1]
    environment = preview._worker_environment()
    result = subprocess.run([sys.executable, "-m", "competitor_observatory.preview", "--worker"],
        cwd=backend, env=environment, input=json.dumps({"url": "https://unknown.example/products", "config": {"profiles": []}}).encode(),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15, check=False)
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert json.loads(result.stdout)["supported"] is False
