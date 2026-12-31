"""Generalized child boundary with synthetic subprocess IO only."""
import asyncio
import json
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from competitor_observatory import preview

CONFIG = {"profiles": [{"id": "fixture", "host": "shop.example", "allowed_hosts": ["shop.example"],
    "list_paths": ["/all"], "credentials": "private-sentinel", "_private_probe_dir": "/private-sentinel"}],
    "user_ids": ["private-sentinel"]}
SOURCE = {"id": "source_one", "url": "https://shop.example/all", "sort": "best_selling", "profile_id": "fixture",
          "user_id": "private-sentinel", "lease_token": "private-sentinel"}


class Input:
    def __init__(self):
        self.data = b""
    def write(self, data):
        self.data += data
    async def drain(self):
        pass
    def close(self):
        pass


class Process:
    returncode = None
    pid = 12345
    def __init__(self, data, *, eof=True):
        self.stdin, self.stdout = Input(), asyncio.StreamReader()
        self.stdout.feed_data(data)
        if eof:
            self.stdout.feed_eof()
    async def wait(self):
        self.returncode = 0
        return 0


@pytest.fixture
def interpreter(tmp_path, monkeypatch):
    target = tmp_path / "worker-python"
    target.touch()
    monkeypatch.setenv("COMPETITOR_OBSERVATORY_WORKER_PYTHON", str(target))
    return target


@pytest.mark.asyncio
async def test_collection_uses_filtered_child_and_never_passes_transport_or_database_authority(interpreter, monkeypatch):
    names = ("COMPETITOR_OBSERVATORY_TOKEN_FILE", "COMPETITOR_OBSERVATORY_APPROVAL_FILE",
             "COMPETITOR_OBSERVATORY_API_ORIGIN", "COMPETITOR_OBSERVATORY_MONGO_URL", "MONGO_URL", "DB_NAME", "JWT_SECRET")
    for name in names:
        monkeypatch.setenv(name, "private-sentinel")
    process = Process(json.dumps({"complete": False, "products": []}).encode())
    calls = []
    async def create(*args, **kwargs):
        calls.append((args, kwargs))
        return process
    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    result = await preview.collection_in_worker(SOURCE, CONFIG)
    assert result["complete"] is False
    args, kwargs = calls[0]
    assert args == (str(interpreter), "-m", "competitor_observatory.preview", "--worker")
    assert not set(names) & kwargs["env"].keys() and "private-sentinel" not in json.dumps(kwargs["env"])
    request = json.loads(process.stdin.data)
    assert request["kind"] == "collection" and request["source"]["id"] == "source_one"
    assert "private-sentinel" not in process.stdin.data.decode()
    assert "user_ids" not in request["config"] and "lease_token" not in request["source"]


@pytest.mark.asyncio
async def test_collection_has_its_own_larger_bounded_reply_budget(interpreter, monkeypatch):
    data = {"complete": False, "products": [], "evidence": {"synthetic": "x" * 2_000_001}}
    process = Process(json.dumps(data).encode())
    async def create(*args, **kwargs):
        return process
    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    assert len(json.dumps(await preview.collection_in_worker(SOURCE, CONFIG))) > preview.MAX_RESPONSE_BYTES


@pytest.mark.asyncio
async def test_collection_reply_over_limit_is_rejected_and_child_cleaned(interpreter, monkeypatch):
    process = Process(b"x" * 101)
    cleaned = []
    async def create(*args, **kwargs):
        return process
    async def terminate(child):
        cleaned.append(child)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    monkeypatch.setattr(preview, "_terminate", terminate)
    monkeypatch.setattr(preview, "MAX_COLLECTION_RESPONSE_BYTES", 100)
    with pytest.raises(preview.PreviewWorkerError, match="preview_worker_response_too_large"):
        await preview.collection_in_worker(SOURCE, CONFIG)
    assert cleaned == [process]


@pytest.mark.asyncio
async def test_collection_cancellation_awaits_child_cleanup(interpreter, monkeypatch):
    process = Process(b"", eof=False)
    started, cleaned = asyncio.Event(), asyncio.Event()
    async def create(*args, **kwargs):
        started.set()
        return process
    async def terminate(child):
        await asyncio.sleep(0)
        cleaned.set()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    monkeypatch.setattr(preview, "_terminate", terminate)
    active = asyncio.create_task(preview.collection_in_worker(SOURCE, CONFIG))
    await started.wait()
    active.cancel()
    with pytest.raises(asyncio.CancelledError):
        await active
    assert cleaned.is_set()


def test_actual_collection_child_rejects_unsupported_source_without_browser():
    request = {"kind": "collection", "source": SOURCE, "config": {"profiles": []}}
    result = subprocess.run([sys.executable, "-m", "competitor_observatory.preview", "--worker"],
        cwd=Path(__file__).resolve().parents[1], env=preview._worker_environment(), input=json.dumps(request).encode(),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15, check=False)
    assert result.returncode == 0 and result.stderr == b""
    assert json.loads(result.stdout)["complete"] is False
