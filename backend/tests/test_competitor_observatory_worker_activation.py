"""Synthetic CLI boundaries; no server import, browser, or database connection."""
import argparse
import asyncio
import copy
import importlib
import json
import os
import signal
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import motor.motor_asyncio
import pytest

from competitor_observatory import collector, service, worker


INTERPRETER = "COMPETITOR_OBSERVATORY_WORKER_PYTHON"


def arguments(command, user_id="synthetic-owner", *, manual_only=False):
    return argparse.Namespace(command=command, user_id=user_id, manual_only=manual_only, interval=30)


@pytest.fixture
def runtime(monkeypatch):
    config = {"version": 1, "timezone": "Asia/Riyadh", "schedule_times": ["04:00", "18:00"],
              "user_ids": ["synthetic-owner", "synthetic-second-owner"],
              "profiles": [{"id": "synthetic", "host": "catalog.example",
                            "sources": [{"url": "https://catalog.example/products", "scope": "Synthetic list"}]}]}
    monkeypatch.setattr(worker, "load_private_config", lambda: copy.deepcopy(config))
    for key in ("COMPETITOR_OBSERVATORY_CONFIG", "COMPETITOR_OBSERVATORY_MONGO_URL",
                "COMPETITOR_OBSERVATORY_DB_NAME", INTERPRETER):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("COMPETITOR_OBSERVATORY_MONGO_URL", "mongodb://synthetic-db.invalid")
    monkeypatch.setenv("COMPETITOR_OBSERVATORY_DB_NAME", "synthetic_observatory")
    monkeypatch.setenv("MONGO_URL", "mongodb://operational-fallback.invalid")
    monkeypatch.setenv("DB_NAME", "operational_fallback_must_not_be_used")
    state = SimpleNamespace(config=config, db=object(), mongo_calls=[], closed=0, queue_constructed=0,
                            queue_initialized=0, queue_calls=[], service_constructed=0)

    class Client:
        def __getitem__(self, name):
            assert name == "synthetic_observatory"
            return state.db

        def close(self):
            state.closed += 1

    def mongo_factory(*args, **kwargs):
        state.mongo_calls.append((args, kwargs))
        return Client()

    monkeypatch.setattr(motor.motor_asyncio, "AsyncIOMotorClient", mongo_factory)
    state.publish = AsyncMock(return_value={"version": 1, "configuration_sha256": "a" * 64,
                                           "owner_id": "private-extra", "uri": "mongodb://private-extra.invalid"})
    config_store = ModuleType("competitor_observatory.config_store")
    config_store.publish_runtime_configuration = state.publish
    monkeypatch.setitem(sys.modules, config_store.__name__, config_store)

    async def unexpected_pending(*args, **kwargs):
        raise AssertionError("Test must define the synthetic preview queue outcome")

    state.pending = unexpected_pending
    state.initialize = AsyncMock()

    class Queue:
        def __init__(self, db):
            assert db is state.db
            state.queue_constructed += 1

        async def initialize(self):
            state.queue_initialized += 1
            await state.initialize()

        async def run_pending(self, accounts, config, *, limit):
            state.queue_calls.append((list(accounts), copy.deepcopy(config), limit))
            return await state.pending(accounts, config, limit=limit)

    preview_queue = ModuleType("competitor_observatory.preview_queue")
    preview_queue.PreviewQueue = Queue
    monkeypatch.setitem(sys.modules, preview_queue.__name__, preview_queue)

    def forbidden_service(*args, **kwargs):
        state.service_constructed += 1
        raise AssertionError("Configuration/preview commands must not construct the daily collector service")

    monkeypatch.setattr(service, "ObservatoryService", forbidden_service)
    monkeypatch.setattr(collector, "collect_source", AsyncMock(side_effect=AssertionError("Unexpected collection")))
    monkeypatch.setattr(collector, "preview_source", AsyncMock(side_effect=AssertionError("Unexpected direct preview")))
    return state


def intercept_signals(monkeypatch):
    loop = asyncio.get_running_loop()
    callbacks, removed = {}, []

    def add(sig, callback, *args):
        callbacks[sig] = lambda: callback(*args)

    def remove(sig):
        removed.append(sig)
        return True

    monkeypatch.setattr(loop, "add_signal_handler", add)
    monkeypatch.setattr(loop, "remove_signal_handler", remove)
    return SimpleNamespace(callbacks=callbacks, removed=removed)


@pytest.mark.parametrize("command", ["configure", "preview-serve"])
def test_new_commands_are_explicit_cli_choices(command, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["worker", command, "--user-id", "synthetic-owner"])
    args = worker._arguments()
    assert args.command == command and args.user_id == "synthetic-owner"


@pytest.mark.parametrize("command", ["check-config", "seed", "once", "serve"])
def test_original_cli_commands_remain_available(command, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["worker", command])
    assert worker._arguments().command == command


@pytest.mark.asyncio
async def test_configure_publishes_only_configuration(runtime, capsys):
    assert await worker.run(arguments("configure")) == 0
    runtime.publish.assert_awaited_once_with(runtime.db, "synthetic-owner", runtime.config)
    assert runtime.queue_constructed == runtime.service_constructed == 0
    assert runtime.closed == 1 and len(runtime.mongo_calls) == 1
    assert INTERPRETER not in os.environ
    assert json.loads(capsys.readouterr().out) == {
        "configuration_saved": True, "version": 1, "configuration_sha256": "a" * 64, "worker_started": False}


@pytest.mark.asyncio
@pytest.mark.parametrize("selected,code", [(None, "configure_requires_one_explicit_account"),
                                          ("outside-owner", "worker_account_not_allowed")])
async def test_configure_requires_one_explicit_allowlisted_account(runtime, selected, code):
    with pytest.raises(ValueError, match=code):
        await worker.run(arguments("configure", selected))
    assert not runtime.mongo_calls
    runtime.publish.assert_not_awaited()


@pytest.mark.asyncio
async def test_preview_serve_rejects_account_outside_private_allowlist(runtime):
    with pytest.raises(ValueError, match="worker_account_not_allowed"):
        await worker.run(arguments("preview-serve", "outside-owner"))
    assert not runtime.mongo_calls and runtime.queue_constructed == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["configure", "preview-serve"])
@pytest.mark.parametrize("missing", ["COMPETITOR_OBSERVATORY_MONGO_URL", "COMPETITOR_OBSERVATORY_DB_NAME"])
async def test_new_commands_require_explicit_database_without_operational_fallback(runtime, monkeypatch, command, missing):
    monkeypatch.delenv(missing)
    with pytest.raises(ValueError, match="worker_explicit_database_configuration_required"):
        await worker.run(arguments(command))
    assert not runtime.mongo_calls and INTERPRETER not in os.environ


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["configure", "preview-serve"])
@pytest.mark.parametrize("field", ["user_ids", "profiles"])
async def test_new_commands_refuse_empty_private_configuration(runtime, command, field):
    runtime.config[field] = []
    with pytest.raises(ValueError):
        await worker.run(arguments(command, None if field == "user_ids" else "synthetic-owner"))
    assert not runtime.mongo_calls


@pytest.mark.asyncio
@pytest.mark.parametrize("configured_interpreter", [None, "/approved/isolated/python"])
async def test_preview_serve_uses_queue_and_scoped_interpreter_default(runtime, monkeypatch, configured_interpreter):
    signals = intercept_signals(monkeypatch)
    if configured_interpreter is not None:
        monkeypatch.setenv(INTERPRETER, configured_interpreter)

    async def pending(accounts, config, *, limit):
        assert os.environ[INTERPRETER] == (configured_interpreter or sys.executable)
        assert accounts == ["synthetic-owner"] and config == runtime.config and limit == 2
        signals.callbacks[signal.SIGTERM]()
        return {"processed": 1, "previews": [{"status": "succeeded"}]}

    runtime.pending = pending
    assert await worker.run(arguments("preview-serve")) == 0
    assert runtime.queue_constructed == runtime.queue_initialized == len(runtime.queue_calls) == 1
    assert runtime.closed == 1 and runtime.service_constructed == 0
    runtime.publish.assert_not_awaited()
    assert os.environ.get(INTERPRETER) == configured_interpreter
    assert set(signals.removed) == {signal.SIGINT, signal.SIGTERM}


@pytest.mark.asyncio
async def test_preview_serve_can_use_all_explicitly_allowlisted_accounts(runtime, monkeypatch):
    signals = intercept_signals(monkeypatch)

    async def pending(accounts, config, *, limit):
        assert accounts == runtime.config["user_ids"]
        signals.callbacks[signal.SIGTERM]()
        return {"processed": 0, "previews": []}

    runtime.pending = pending
    assert await worker.run(arguments("preview-serve", None)) == 0


@pytest.mark.asyncio
async def test_preview_stop_drains_inflight_queue_before_closing_database(runtime, monkeypatch):
    signals = intercept_signals(monkeypatch)
    entered, release = asyncio.Event(), asyncio.Event()

    async def pending(accounts, config, *, limit):
        entered.set()
        await release.wait()
        assert runtime.closed == 0
        return {"processed": 2, "previews": [{"status": "succeeded"}, {"status": "failed"}]}

    runtime.pending = pending
    task = asyncio.create_task(worker.run(arguments("preview-serve")))
    await asyncio.wait_for(entered.wait(), 1)
    signals.callbacks[signal.SIGTERM]()
    await asyncio.sleep(0)
    assert not task.done() and runtime.closed == 0
    release.set()
    assert await asyncio.wait_for(task, 1) == 0
    assert len(runtime.queue_calls) == 1 and runtime.closed == 1


@pytest.mark.asyncio
async def test_preview_cancellation_awaits_queue_cleanup_before_client_close(runtime, monkeypatch):
    signals = intercept_signals(monkeypatch)
    entered, cleaned = asyncio.Event(), asyncio.Event()

    async def pending(accounts, config, *, limit):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            assert runtime.closed == 0
            cleaned.set()

    runtime.pending = pending
    task = asyncio.create_task(worker.run(arguments("preview-serve")))
    await asyncio.wait_for(entered.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cleaned.is_set() and runtime.closed == 1 and INTERPRETER not in os.environ
    assert set(signals.removed) == {signal.SIGINT, signal.SIGTERM}


@pytest.mark.asyncio
async def test_empty_preview_queue_waits_instead_of_busy_polling(runtime, monkeypatch):
    signals = intercept_signals(monkeypatch)

    async def pending(accounts, config, *, limit):
        assert len(runtime.queue_calls) == 1, "Empty queue was immediately polled again"
        asyncio.get_running_loop().call_later(.02, signals.callbacks[signal.SIGTERM])
        return {"processed": 0, "previews": []}

    runtime.pending = pending
    assert await asyncio.wait_for(worker.run(arguments("preview-serve")), 1) == 0
    assert len(runtime.queue_calls) == 1


@pytest.mark.asyncio
async def test_preview_initialization_error_restores_environment_and_closes_client(runtime, monkeypatch):
    signals = intercept_signals(monkeypatch)
    runtime.initialize.side_effect = RuntimeError("synthetic queue initialization failed")
    with pytest.raises(RuntimeError):
        await worker.run(arguments("preview-serve"))
    assert runtime.closed == 1 and not runtime.queue_calls and INTERPRETER not in os.environ
    assert set(signals.removed) == {signal.SIGINT, signal.SIGTERM}


@pytest.mark.parametrize("error,exit_code,code", [
    (ValueError("mongodb://private-extra.invalid synthetic-owner"), 2, "observatory_worker_configuration_invalid"),
    (RuntimeError("mongodb://private-extra.invalid synthetic-owner"), 1, "observatory_worker_failed"),
])
def test_configuration_command_errors_are_sanitized(runtime, monkeypatch, capsys, error, exit_code, code):
    runtime.publish.side_effect = error
    monkeypatch.setattr(worker, "_arguments", lambda: arguments("configure"))
    assert worker.main() == exit_code
    out = capsys.readouterr()
    assert json.loads(out.out)["error"] == code
    assert "private-extra" not in out.out + out.err and "synthetic-owner" not in out.out + out.err
    assert runtime.closed == 1


@pytest.mark.parametrize("published", [
    {"version": 1, "configuration_sha256": "mongodb://private-extra.invalid"},
    {"version": True, "configuration_sha256": "a" * 64},
])
def test_configure_does_not_echo_malformed_publication_metadata(runtime, monkeypatch, capsys, published):
    runtime.publish.return_value = published
    monkeypatch.setattr(worker, "_arguments", lambda: arguments("configure"))
    assert worker.main() == 2
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"error": "observatory_worker_configuration_invalid"}
    assert "private-extra" not in captured.out + captured.err and runtime.closed == 1


@pytest.mark.asyncio
async def test_check_config_still_starts_no_database_queue_or_browser(runtime, monkeypatch, capsys):
    monkeypatch.delenv("COMPETITOR_OBSERVATORY_MONGO_URL")
    monkeypatch.delenv("COMPETITOR_OBSERVATORY_DB_NAME")
    assert await worker.run(arguments("check-config", None)) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["worker_started"] is False and result["accounts"] == 2
    assert not runtime.mongo_calls and runtime.queue_constructed == runtime.service_constructed == 0
    assert INTERPRETER not in os.environ
    runtime.publish.assert_not_awaited()


def test_import_does_not_configure_or_start_preview_worker(runtime, monkeypatch):
    monkeypatch.delenv(INTERPRETER, raising=False)
    importlib.reload(worker)
    assert INTERPRETER not in os.environ and not runtime.mongo_calls
    assert runtime.queue_constructed == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("manual_only", [False, True])
async def test_existing_once_keeps_daily_queue_semantics(runtime, monkeypatch, capsys, manual_only):
    intercept_signals(monkeypatch)
    daily = SimpleNamespace(initialize=AsyncMock(), enqueue_due=AsyncMock(),
                            run_pending=AsyncMock(return_value={"processed": 1, "runs": []}))
    monkeypatch.setattr(service, "ObservatoryService", lambda *args, **kwargs: daily)
    assert await worker.run(arguments("once", manual_only=manual_only)) == 0
    daily.initialize.assert_awaited_once()
    if manual_only:
        daily.enqueue_due.assert_not_awaited()
    else:
        daily.enqueue_due.assert_awaited_once_with("synthetic-owner")
    daily.run_pending.assert_awaited_once_with(user_id="synthetic-owner", limit=1)
    assert json.loads(capsys.readouterr().out) == {"accounts_processed": 1, "results": 1}
    assert runtime.queue_constructed == 0 and runtime.closed == 1 and INTERPRETER not in os.environ
    runtime.publish.assert_not_awaited()


@pytest.mark.asyncio
async def test_existing_seed_is_separate_from_configuration_and_preview(runtime, monkeypatch, capsys):
    daily = SimpleNamespace(initialize=AsyncMock(), save_source=AsyncMock())
    monkeypatch.setattr(service, "ObservatoryService", lambda *args, **kwargs: daily)
    assert await worker.run(arguments("seed")) == 0
    daily.save_source.assert_awaited_once_with("synthetic-owner", {
        "url": "https://catalog.example/products", "profile_id": "synthetic", "scope": "Synthetic list", "sort": "best_selling"})
    assert json.loads(capsys.readouterr().out) == {"sources_saved": 1, "scheduled": False}
    assert runtime.queue_constructed == 0 and INTERPRETER not in os.environ and runtime.closed == 1
    runtime.publish.assert_not_awaited()


@pytest.mark.asyncio
async def test_existing_daily_serve_keeps_its_own_signal_and_queue_loop(runtime, monkeypatch):
    signals = intercept_signals(monkeypatch)

    async def pending(*, user_id, limit):
        assert user_id == "synthetic-owner" and limit == 1
        signals.callbacks[signal.SIGTERM]()
        return {"processed": 1, "runs": []}

    daily = SimpleNamespace(initialize=AsyncMock(), enqueue_due=AsyncMock(), run_pending=AsyncMock(side_effect=pending))
    monkeypatch.setattr(service, "ObservatoryService", lambda *args, **kwargs: daily)
    assert await worker.run(arguments("serve")) == 0
    daily.enqueue_due.assert_awaited_once_with("synthetic-owner")
    daily.run_pending.assert_awaited_once_with(user_id="synthetic-owner", limit=1)
    assert runtime.queue_constructed == 0 and runtime.closed == 1 and INTERPRETER not in os.environ
    runtime.publish.assert_not_awaited()
