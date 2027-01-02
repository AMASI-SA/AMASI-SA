"""The explicit external worker CLI: HTTPS only, no operational side effects."""
import asyncio
import builtins
import importlib
import json
import os
from pathlib import Path
import signal
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from competitor_observatory import https_worker, worker

CONFIG = {"version": 1, "profiles": [{"id": "fixture", "host": "shop.example", "allowed_hosts": ["shop.example"],
    "list_paths": ["/all"], "selectors": {"card": ".private"}}], "user_ids": [],
    "timezone": "Asia/Riyadh", "schedule_times": []}


def arguments(command, **kwargs):
    return SimpleNamespace(command=command, user_id=None, manual_only=False, interval=30, **kwargs)


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    events, handlers = [], {}
    monkeypatch.setenv("COMPETITOR_OBSERVATORY_COOLDOWN_FILE", str(tmp_path / "provider-cooldown.sqlite3"))
    monkeypatch.setattr(worker, "load_private_config", lambda: CONFIG)
    monkeypatch.setattr(https_worker, "load_worker_files", lambda: (SimpleNamespace(api_origin="https://application.example"), object()))
    class Client:
        def __init__(self, *args, **kwargs):
            events.append("client")
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            events.append("close")
        async def run_once(self, kind):
            events.append(kind)
            return {"status": "accepted"}
    monkeypatch.setattr(https_worker, "HTTPSWorkerClient", Client)
    original_import = builtins.__import__
    def import_without_database(name, *args, **kwargs):
        if name.split(".")[0] in {"motor", "pymongo"} or name == "server":
            raise AssertionError("External worker must not import database/application modules")
        return original_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", import_without_database)
    return SimpleNamespace(events=events, Client=Client, handlers=handlers)


def intercept_signals(monkeypatch, runtime):
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "add_signal_handler", lambda sig, callback: runtime.handlers.update({sig: callback}))
    monkeypatch.setattr(loop, "remove_signal_handler", lambda sig: runtime.handlers.pop(sig, None))


@pytest.mark.asyncio
async def test_persistent_roles_require_explicit_private_cooldown_state_before_http(runtime, monkeypatch):
    monkeypatch.delenv("COMPETITOR_OBSERVATORY_COOLDOWN_FILE")
    with pytest.raises(ValueError, match="worker_provider_cooldown_invalid"):
        await worker.run(arguments("serve"))
    assert runtime.events == []


@pytest.mark.asyncio
async def test_signal_during_provider_wait_stops_without_claim_or_browser(runtime, monkeypatch):
    from competitor_observatory.provider_cooldown import ProviderCooldown
    ProviderCooldown(os.environ["COMPETITOR_OBSERVATORY_COOLDOWN_FILE"]).defer(9999)
    intercept_signals(monkeypatch, runtime)
    active = asyncio.create_task(worker.run(arguments("serve")))
    await asyncio.sleep(.02)
    runtime.handlers[signal.SIGTERM]()
    assert await asyncio.wait_for(active, timeout=1) == 0
    assert runtime.events == ["client", "close"]


@pytest.mark.asyncio
async def test_once_reports_existing_provider_wait_without_waiting_or_claiming(runtime, capsys):
    from competitor_observatory.provider_cooldown import ProviderCooldown
    ProviderCooldown(os.environ["COMPETITOR_OBSERVATORY_COOLDOWN_FILE"]).defer(9999)
    assert await asyncio.wait_for(worker.run(arguments("once")), timeout=1) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["results"] == 0 and result["provider_waiting"] is True
    assert runtime.events == ["client", "close"]


@pytest.mark.parametrize("command", ["check-config", "configure", "seed", "once", "serve", "preview-serve"])
def test_original_cli_commands_remain_explicit_choices(command, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["worker", command])
    assert worker._arguments().command == command


@pytest.mark.asyncio
async def test_check_config_starts_no_http_database_queue_or_browser(runtime, monkeypatch, capsys):
    monkeypatch.delenv("COMPETITOR_OBSERVATORY_WORKER_PYTHON", raising=False)
    assert await worker.run(arguments("check-config")) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["transport"] == "https" and result["worker_started"] is False
    assert runtime.events == [] and "COMPETITOR_OBSERVATORY_WORKER_PYTHON" not in os.environ


@pytest.mark.asyncio
async def test_configure_only_exports_minimal_descriptor_without_credentials_or_network(runtime, monkeypatch, capsys):
    monkeypatch.delenv("COMPETITOR_OBSERVATORY_WORKER_PYTHON", raising=False)
    assert await worker.run(arguments("configure")) == 0
    result = json.loads(capsys.readouterr().out)
    assert set(result) == {"version", "web_policy", "worker_config_sha256"}
    assert all(v not in json.dumps(result) for v in ("selectors", ".private", "user_ids", "token"))
    assert runtime.events == [] and "COMPETITOR_OBSERVATORY_WORKER_PYTHON" not in os.environ


@pytest.mark.asyncio
async def test_seed_requires_the_owner_workflow_and_never_seeds_from_worker(runtime):
    with pytest.raises(ValueError, match="owner_workflow_required"):
        await worker.run(arguments("seed"))
    assert runtime.events == []


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["configure", "once", "serve", "preview-serve"])
async def test_payload_or_cli_cannot_choose_a_tenant(runtime, command):
    args = arguments(command)
    args.user_id = "untrusted-selection"
    with pytest.raises(ValueError, match="worker_owner_selection_not_supported"):
        await worker.run(args)
    assert runtime.events == []


@pytest.mark.asyncio
async def test_worker_does_not_override_application_schedule(runtime):
    args = arguments("once")
    args.manual_only = True
    with pytest.raises(ValueError, match="worker_scheduling_requires_owner_workflow"):
        await worker.run(args)


@pytest.mark.asyncio
@pytest.mark.parametrize("selected", [None, "/operator/approved/python"])
async def test_only_explicit_consumers_set_the_child_interpreter_default(runtime, monkeypatch, selected, capsys):
    intercept_signals(monkeypatch, runtime)
    if selected is None:
        monkeypatch.delenv("COMPETITOR_OBSERVATORY_WORKER_PYTHON", raising=False)
    else:
        monkeypatch.setenv("COMPETITOR_OBSERVATORY_WORKER_PYTHON", selected)
    async def once(self, kind):
        assert kind == "collection"
        assert os.environ["COMPETITOR_OBSERVATORY_WORKER_PYTHON"] == (selected or sys.executable)
        runtime.events.append("collection")
        return {"status": "accepted"}
    monkeypatch.setattr(runtime.Client, "run_once", once)
    assert await worker.run(arguments("once")) == 0
    assert json.loads(capsys.readouterr().out)["results"] == 1
    assert runtime.events == ["client", "collection", "close"]
    assert os.environ.get("COMPETITOR_OBSERVATORY_WORKER_PYTHON") == selected
    assert runtime.handlers == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("command,kind", [("serve", "collection"), ("preview-serve", "preview")])
async def test_daily_and_preview_roles_consume_only_their_own_kind(runtime, monkeypatch, command, kind):
    intercept_signals(monkeypatch, runtime)
    async def once(self, selected):
        runtime.events.append(selected)
        runtime.handlers[signal.SIGTERM]()
        return None
    monkeypatch.setattr(runtime.Client, "run_once", once)
    assert await worker.run(arguments(command)) == 0
    assert runtime.events == ["client", kind, "close"] and runtime.handlers == {}


@pytest.mark.asyncio
async def test_preview_stop_drains_owned_task_before_http_client_close(runtime, monkeypatch):
    intercept_signals(monkeypatch, runtime)
    started, finish = asyncio.Event(), asyncio.Event()
    async def once(self, kind):
        started.set()
        await finish.wait()
        runtime.events.append("task-drained")
        return {"status": "accepted"}
    monkeypatch.setattr(runtime.Client, "run_once", once)
    active = asyncio.create_task(worker.run(arguments("preview-serve")))
    await started.wait()
    runtime.handlers[signal.SIGTERM]()
    assert not active.done() and "close" not in runtime.events
    finish.set()
    assert await active == 0
    assert runtime.events[-2:] == ["task-drained", "close"]


@pytest.mark.asyncio
async def test_preview_cancellation_awaits_task_cleanup_and_restores_environment(runtime, monkeypatch):
    intercept_signals(monkeypatch, runtime)
    monkeypatch.delenv("COMPETITOR_OBSERVATORY_WORKER_PYTHON", raising=False)
    started = asyncio.Event()
    async def once(self, kind):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            runtime.events.append("task-cleaned")
    monkeypatch.setattr(runtime.Client, "run_once", once)
    active = asyncio.create_task(worker.run(arguments("preview-serve")))
    await started.wait()
    active.cancel()
    with pytest.raises(asyncio.CancelledError):
        await active
    assert runtime.events[-2:] == ["task-cleaned", "close"] and runtime.handlers == {}
    assert "COMPETITOR_OBSERVATORY_WORKER_PYTHON" not in os.environ


@pytest.mark.asyncio
async def test_empty_preview_queue_waits_instead_of_busy_polling(runtime, monkeypatch):
    intercept_signals(monkeypatch, runtime)
    original = asyncio.wait_for
    waits = []
    async def wait(awaitable, timeout):
        waits.append(timeout)
        runtime.handlers[signal.SIGTERM]()
        return await original(awaitable, timeout=.1)
    monkeypatch.setattr(worker.asyncio, "wait_for", wait)
    monkeypatch.setattr(runtime.Client, "run_once", lambda self, kind: asyncio.sleep(0, result=None))
    assert await worker.run(arguments("preview-serve")) == 0
    assert waits == [1]


@pytest.mark.parametrize("error,status", [(OSError("private URL secret"), 2),
    (ValueError("https://private.example"), 2), (RuntimeError("private token"), 1)])
def test_configuration_and_runtime_errors_are_sanitized(runtime, monkeypatch, capsys, error, status):
    async def fail(args):
        raise error
    monkeypatch.setattr(worker, "run", fail)
    monkeypatch.setattr(worker, "_arguments", lambda: arguments("once"))
    assert worker.main() == status
    output = capsys.readouterr().out
    assert all(v not in output for v in ("private", "https", "token"))


def test_import_does_not_configure_or_start_any_worker(runtime, monkeypatch):
    monkeypatch.delenv("COMPETITOR_OBSERVATORY_WORKER_PYTHON", raising=False)
    importlib.reload(worker)
    assert runtime.events == [] and "COMPETITOR_OBSERVATORY_WORKER_PYTHON" not in os.environ
