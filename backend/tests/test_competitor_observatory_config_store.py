"""Synthetic owner-scoped configuration; never loads operator credentials."""
from copy import deepcopy
import hashlib
import json

import pytest
from mongomock_motor import AsyncMongoMockClient

from competitor_observatory.config_store import (
    SETTINGS, configuration_fingerprint, load_runtime_configuration,
    publish_runtime_configuration,
)
from competitor_observatory.private_config import load_private_config, validate_private_config


def private_config(*owners):
    return {"version": 1, "user_ids": list(owners or ("owner-a",)),
            "timezone": "Asia/Riyadh", "schedule_times": ["08:40", "19:10"],
            "profiles": [{"id": "synthetic", "host": "catalog.example",
                "store_name": "Synthetic store", "allowed_hosts": ["catalog.example", "images.example"],
                "list_paths": [r"/products", r"/category/[a-z]+"],
                "entry_paths": ["/"], "default_list_path": "/products", "default_sort": "best_selling",
                "selectors": {"list": "public-list", "card": ".product", "title": "h3",
                    "more": "button.more", "sort": "select.sort", "error": ".error", "categories": "a.category"},
                "sources": [{"url": "https://catalog.example/products?sort=bestSell",
                             "scope": "Synthetic list", "sort": "best_selling"}],
                "max_retained_cards": 40, "max_seconds": 120, "batch_timeout_seconds": 12,
                "max_batches": 20, "max_products": 100, "max_requests": 100,
                "load_images": False, "browser_channel": "chrome"}]}


@pytest.fixture
def db():
    return AsyncMongoMockClient().db


@pytest.mark.asyncio
async def test_publish_load_and_fingerprint_have_one_canonical_private_subset(db):
    config = private_config()
    config.update({"mongo_url": "synthetic-credential", "config_path": "/private/operator.json"})
    profile = config["profiles"][0]
    profile.update({"_private_probe_dir": "/private/evidence", "password": "synthetic-password"})
    profile["selectors"]["token"] = "synthetic-token"
    config_before = deepcopy(config)
    result = await publish_runtime_configuration(db, "owner-a", config)
    loaded = await load_runtime_configuration(db, "owner-a")
    assert result == {"version": 1, "configuration_sha256": loaded["_runtime_config_sha256"]}
    assert loaded["_runtime_config_sha256"] == result["configuration_sha256"]
    assert loaded["preview_transport"] == "mongo_queue"
    execution_fields = {"selectors", "browser_channel", "max_retained_cards", "max_seconds", "max_batches",
                        "max_products", "max_requests", "batch_timeout_seconds", "load_images"}
    assert not execution_fields & loaded["profiles"][0].keys()
    assert loaded["profiles"][0]["sources"] == profile["sources"]
    assert loaded["_worker_config_sha256"] == configuration_fingerprint(config)
    assert config == config_before
    raw = json.dumps(await db[SETTINGS].find_one({"user_id": "owner-a"}), default=str)
    assert all(value not in raw for value in ("synthetic-credential", "synthetic-password", "synthetic-token", "/private/", "user_ids"))
    assert await load_runtime_configuration(db, "owner-b") is None
    loaded["profiles"][0]["list_paths"].append("/changed-in-memory")
    assert "/changed-in-memory" not in (await load_runtime_configuration(db, "owner-a"))["profiles"][0]["list_paths"]


@pytest.mark.asyncio
async def test_publish_requires_explicit_private_owner_and_is_idempotent(db):
    for config in (private_config("owner-b"), {**private_config(), "user_ids": "owner-a"}):
        with pytest.raises(ValueError, match="^observatory_runtime_owner_not_allowed$"):
            await publish_runtime_configuration(db, "owner-a", config)
    assert await db[SETTINGS].count_documents({}) == 0
    one = await publish_runtime_configuration(db, "owner-a", private_config())
    two = await publish_runtime_configuration(db, "owner-a", private_config())
    assert one == two and await db[SETTINGS].count_documents({"user_id": "owner-a"}) == 1
    assert await db.list_collection_names() == [SETTINGS]


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", [
    {"configuration_sha256": "0" * 64}, {"version": 9}, {"config": {"version": 1, "profiles": "bad"}},
    {"config": {**private_config(), "user_ids": ["synthetic-leaked-owner"]}},
    {"unexpected_secret": "synthetic-hidden-value"},
])
async def test_corrupt_or_noncanonical_documents_fail_closed(db, mutation):
    await publish_runtime_configuration(db, "owner-a", private_config())
    await db[SETTINGS].update_one({"user_id": "owner-a"}, {"$set": mutation})
    with pytest.raises(ValueError, match="^observatory_runtime_configuration_invalid$"):
        await load_runtime_configuration(db, "owner-a")


@pytest.mark.asyncio
async def test_two_owners_keep_independent_configuration_and_republication(db):
    first = private_config("owner-a", "owner-b")
    second = deepcopy(first)
    second["profiles"][0]["store_name"] = "Second synthetic owner"
    await publish_runtime_configuration(db, "owner-a", first)
    await publish_runtime_configuration(db, "owner-b", second)
    assert (await load_runtime_configuration(db, "owner-a"))["profiles"][0]["store_name"] == "Synthetic store"
    assert (await load_runtime_configuration(db, "owner-b"))["profiles"][0]["store_name"] == "Second synthetic owner"
    first["schedule_times"] = []
    await publish_runtime_configuration(db, "owner-a", first)
    assert (await load_runtime_configuration(db, "owner-a"))["schedule_times"] == []
    assert (await load_runtime_configuration(db, "owner-b"))["schedule_times"] == ["08:40", "19:10"]


def test_validator_reuses_file_validation_without_weakening_external_path_rules(tmp_path):
    config = private_config()
    path = tmp_path / "synthetic.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    assert validate_private_config(config) == load_private_config(path)
    with pytest.raises(ValueError, match="external_absolute_path"):
        load_private_config("synthetic.json")
    from pathlib import Path
    with pytest.raises(ValueError, match="outside_repository"):
        load_private_config(Path(__file__).resolve().parents[1] / "synthetic.json")
    with pytest.raises(ValueError, match="schedule_invalid"):
        validate_private_config({**config, "schedule_times": [{"not": "a time"}]})
    with pytest.raises(ValueError, match="paths_invalid"):
        validate_private_config({**config, "profiles": [{**config["profiles"][0], "list_paths": ["["]}]})


def test_fingerprint_is_deterministic_bounded_and_covers_all_runtime_public_fields():
    config = private_config()
    canonical = {k: v for k, v in config.items() if k != "user_ids"}
    expected = hashlib.sha256(json.dumps(canonical, sort_keys=True, ensure_ascii=True,
        allow_nan=False, separators=(",", ":")).encode()).hexdigest()
    assert configuration_fingerprint(config) == expected
    changed = deepcopy(config)
    changed["profiles"][0]["selectors"]["sort"] = "select.another"
    assert configuration_fingerprint(changed) != expected
    with pytest.raises(ValueError, match="^observatory_runtime_configuration_invalid$"):
        configuration_fingerprint({**config, "profiles": [{**config["profiles"][0], "store_name": "x" * 256_001}]})


@pytest.mark.asyncio
async def test_execution_change_updates_authoritative_revision_without_exposing_execution_fields(db):
    config = private_config()
    await publish_runtime_configuration(db, "owner-a", config)
    before = await load_runtime_configuration(db, "owner-a")
    config["profiles"][0]["selectors"]["card"] = ".new-private-selector"
    await publish_runtime_configuration(db, "owner-a", config)
    after = await load_runtime_configuration(db, "owner-a")
    assert before["profiles"] == after["profiles"]
    assert before["_web_policy_sha256"] == after["_web_policy_sha256"]
    assert before["_worker_config_sha256"] != after["_worker_config_sha256"]
    assert before["_runtime_config_sha256"] != after["_runtime_config_sha256"]
    assert ".new-private-selector" not in json.dumps(await db[SETTINGS].find_one({"user_id": "owner-a"}))


def test_imports_have_no_database_or_browser_side_effects():
    from pathlib import Path
    import subprocess
    import sys
    code = """
import asyncio, socket, subprocess, sys
import motor.motor_asyncio
def forbidden(*a, **kw): raise AssertionError('unexpected external action')
socket.create_connection = forbidden
subprocess.Popen = forbidden
motor.motor_asyncio.AsyncIOMotorClient = forbidden
from competitor_observatory import config_store, preview_queue
assert 'playwright' not in sys.modules
assert 'competitor_observatory.collector' not in sys.modules
"""
    result = subprocess.run([sys.executable, "-B", "-c", code],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=15, check=False)
    assert result.returncode == 0, result.stderr.decode(errors="replace")
