"""Explicit publication of private source policy to one authorized owner.

Only public-source policy is persisted. Operator accounts, connection strings,
probe paths and interpreter paths never become runtime settings.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re
from urllib.parse import urlsplit

from .private_config import validate_private_config
from .safety import canonicalize_url

SETTINGS = "competitor_observatory_settings"
MAX_CONFIGURATION_BYTES = 256_000
_PROFILE_FIELDS = frozenset({
    "id", "host", "store_name", "allowed_hosts", "list_paths", "entry_paths", "default_list_path",
    "default_sort", "selectors", "sources", "max_retained_cards", "max_seconds", "batch_timeout_seconds",
    "max_batches", "max_products", "max_requests", "load_images", "browser_channel",
})
_SELECTORS = frozenset({"list", "card", "title", "more", "error", "sort", "categories"})
_SOURCE_FIELDS = frozenset({"url", "scope", "sort"})
_WEB_PROFILE_FIELDS = frozenset({"id", "host", "store_name", "allowed_hosts", "list_paths",
                               "entry_paths", "default_list_path", "default_sort", "sources"})
_INVALID = "observatory_runtime_configuration_invalid"


def _owner(owner_id):
    if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 200:
        raise ValueError("observatory_runtime_owner_not_allowed")
    return owner_id


def _settings_id(owner_id):
    return "runtime-v1:" + hashlib.sha256(_owner(owner_id).encode()).hexdigest()


def _json_bytes(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def _validate_profile_shape(profile):
    hosts = profile.get("allowed_hosts")
    if not isinstance(hosts, list) or not 1 <= len(hosts) <= 30 or profile["host"] not in hosts:
        raise ValueError(_INVALID)
    for host in hosts:
        if not isinstance(host, str) or urlsplit(canonicalize_url("https://" + host + "/")).hostname != host:
            raise ValueError(_INVALID)
    for key in ("entry_paths",):
        values = profile.get(key, [])
        if not isinstance(values, list) or len(values) > 100 or any(
                not isinstance(v, str) or not v.startswith("/") or len(v) > 2048 for v in values):
            raise ValueError(_INVALID)
    for key in ("store_name", "default_sort", "default_list_path"):
        if key in profile and (not isinstance(profile[key], str) or len(profile[key]) > 2048):
            raise ValueError(_INVALID)
    if "default_list_path" in profile and not profile["default_list_path"].startswith("/"):
        raise ValueError(_INVALID)
    if "load_images" in profile and not isinstance(profile["load_images"], bool):
        raise ValueError(_INVALID)
    if profile.get("browser_channel") not in (None, "", "chrome", "msedge"):
        raise ValueError(_INVALID)
    for key, lower, upper in (("max_seconds", 30, 900), ("batch_timeout_seconds", 2, 90),
            ("max_batches", 1, 750), ("max_products", 1, 10000), ("max_requests", 50, 3000)):
        if key in profile and (type(profile[key]) is not int or not lower <= profile[key] <= upper):
            raise ValueError(_INVALID)
    selectors = profile.get("selectors", {})
    if not isinstance(selectors, dict) or any(not isinstance(v, str) or not v or len(v) > 4000 for v in selectors.values()):
        raise ValueError(_INVALID)
    sources = profile.get("sources", [])
    if not isinstance(sources, list) or len(sources) > 200:
        raise ValueError(_INVALID)
    for source in sources:
        if not isinstance(source, dict) or urlsplit(canonicalize_url(source.get("url"))).hostname != profile["host"]:
            raise ValueError(_INVALID)
        if any(key in source and (not isinstance(source[key], str) or len(source[key]) > 2048)
               for key in ("scope", "sort")):
            raise ValueError(_INVALID)


def _canonical_configuration(config):
    """Canonical PRIVATE worker policy; web metadata is projected separately."""
    try:
        validated = validate_private_config(config)
        profiles = []
        for original in validated["profiles"]:
            profile = {key: value for key, value in original.items() if key in _PROFILE_FIELDS}
            if "selectors" in profile:
                if not isinstance(profile["selectors"], dict):
                    raise ValueError(_INVALID)
                profile["selectors"] = {k: v for k, v in profile["selectors"].items() if k in _SELECTORS}
            if "sources" in profile:
                if not isinstance(profile["sources"], list) or any(not isinstance(s, dict) for s in profile["sources"]):
                    raise ValueError(_INVALID)
                profile["sources"] = [{k: v for k, v in source.items() if k in _SOURCE_FIELDS}
                                      for source in profile["sources"]]
            _validate_profile_shape(profile)
            profiles.append(profile)
        canonical = {"version": 1, "profiles": profiles, "timezone": validated["timezone"],
                     "schedule_times": validated["schedule_times"]}
        encoded = _json_bytes(canonical)
        if len(encoded) > MAX_CONFIGURATION_BYTES:
            raise ValueError(_INVALID)
        return json.loads(encoded)
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        raise ValueError(_INVALID) from None


def configuration_fingerprint(config):
    """Fingerprint the full PRIVATE worker policy, including execution settings."""
    return hashlib.sha256(_json_bytes(_canonical_configuration(config))).hexdigest()


def _web_policy(config):
    canonical = _canonical_configuration(config)
    return {**canonical, "profiles": [{k: v for k, v in p.items() if k in _WEB_PROFILE_FIELDS}
                                      for p in canonical["profiles"]]}


def _combined_revision(web_digest, worker_revision):
    return hashlib.sha256(_json_bytes({"version": 1, "web_policy_sha256": web_digest,
                                      "worker_config_sha256": worker_revision})).hexdigest()


def _runtime_configuration(private_config):
    policy = _web_policy(private_config)
    web_digest = hashlib.sha256(_json_bytes(policy)).hexdigest()
    worker_revision = configuration_fingerprint(private_config)
    return {**policy, "preview_transport": "mongo_queue", "_web_policy_sha256": web_digest,
            "_worker_config_sha256": worker_revision,
            "_runtime_config_sha256": _combined_revision(web_digest, worker_revision)}


def _runtime_revision(config):
    """Validate a published policy binding; a worker also checks its private copy."""
    if "_runtime_config_sha256" not in config:
        return _runtime_configuration(config)["_runtime_config_sha256"]
    try:
        policy = _web_policy(config)
        web_digest = hashlib.sha256(_json_bytes(policy)).hexdigest()
        worker_revision = config["_worker_config_sha256"]
        if (not isinstance(worker_revision, str) or not re.fullmatch(r"[a-f0-9]{64}", worker_revision)
                or _canonical_configuration(config) != policy or config.get("_web_policy_sha256") != web_digest
                or config["_runtime_config_sha256"] != _combined_revision(web_digest, worker_revision)):
            raise ValueError(_INVALID)
        return config["_runtime_config_sha256"]
    except (ValueError, TypeError, KeyError, RecursionError):
        raise ValueError(_INVALID) from None


async def publish_runtime_configuration(db, owner_id, config):
    """Explicit operator action; publishing policy never seeds or activates jobs."""
    owner = _owner(owner_id)
    accounts = config.get("user_ids") if isinstance(config, dict) else None
    if not isinstance(accounts, list) or any(not isinstance(v, str) or not v.strip() or len(v) > 200 for v in accounts) or owner not in accounts:
        raise ValueError("observatory_runtime_owner_not_allowed")
    control_key = "https-v1:" + hashlib.sha256(owner.encode()).hexdigest()
    if await db["competitor_observatory_service_control"].find_one({
            "_id": control_key, "owner_id": owner}, {"_id": 1}) is not None:
        raise ValueError("observatory_configuration_requires_owner_workflow")
    runtime = _runtime_configuration(config)
    canonical, digest = _web_policy(config), runtime["_runtime_config_sha256"]
    document = {"_id": _settings_id(owner), "user_id": owner, "version": 1,
                "config": canonical, "configuration_sha256": digest,
                "web_policy_sha256": runtime["_web_policy_sha256"],
                "worker_config_sha256": runtime["_worker_config_sha256"],
                "updated_at": datetime.now(timezone.utc).isoformat()}
    await db[SETTINGS].replace_one({"_id": document["_id"], "user_id": owner}, document, upsert=True)
    return {"version": 1, "configuration_sha256": digest}


async def publish_projected_configuration(db, owner_id, policy, worker_digest, *,
                                          config_epoch, control_update_id):
    """Monotonic publication used only by the owner-policy coordinator."""
    from pymongo.errors import DuplicateKeyError

    owner = _owner(owner_id)
    if (type(config_epoch) is not int or config_epoch < 1
            or not isinstance(control_update_id, str)
            or re.fullmatch(r"[a-f0-9]{32}", control_update_id) is None
            or not isinstance(worker_digest, str)
            or re.fullmatch(r"[a-f0-9]{64}", worker_digest) is None):
        raise ValueError(_INVALID)
    canonical = _web_policy(policy)
    if canonical != policy:
        raise ValueError(_INVALID)
    web_digest = hashlib.sha256(_json_bytes(canonical)).hexdigest()
    digest = _combined_revision(web_digest, worker_digest)
    document = {"_id": _settings_id(owner), "user_id": owner, "version": 1,
        "config": canonical, "configuration_sha256": digest,
        "web_policy_sha256": web_digest, "worker_config_sha256": worker_digest,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "config_epoch": config_epoch, "control_update_id": control_update_id}
    query = {"_id": document["_id"], "user_id": owner, "$or": [
        {"config_epoch": {"$exists": False}}, {"config_epoch": {"$lt": config_epoch}},
        {"config_epoch": config_epoch, "control_update_id": control_update_id}]}
    try:
        await db[SETTINGS].replace_one(query, document, upsert=True)
    except DuplicateKeyError:
        raise ValueError("observatory_configuration_publication_superseded") from None
    return {"version": 1, "configuration_sha256": digest, "config_epoch": config_epoch}


async def load_runtime_configuration(db, owner_id):
    owner = _owner(owner_id)
    row = await db[SETTINGS].find_one({"_id": _settings_id(owner), "user_id": owner})
    if row is None:
        return None
    try:
        fields = {"_id", "user_id", "version", "config", "configuration_sha256", "updated_at",
                  "web_policy_sha256", "worker_config_sha256"}
        if set(row) not in (fields, fields | {"config_epoch", "control_update_id"}):
            raise ValueError(_INVALID)
        if "config_epoch" in row and (type(row["config_epoch"]) is not int or row["config_epoch"] < 1
                or not isinstance(row["control_update_id"], str)
                or re.fullmatch(r"[a-f0-9]{32}", row["control_update_id"]) is None):
            raise ValueError(_INVALID)
        canonical = _web_policy(row["config"])
        runtime = {**canonical, "preview_transport": "mongo_queue", "_runtime_config_sha256": row["configuration_sha256"],
                   "_web_policy_sha256": row["web_policy_sha256"], "_worker_config_sha256": row["worker_config_sha256"]}
        digest = _runtime_revision(runtime)
        if "config_epoch" in row:
            runtime["_remote_config_epoch"] = row["config_epoch"]
        if (type(row.get("version")) is not int or row["version"] != 1
                or row.get("configuration_sha256") != digest or row["config"] != canonical):
            raise ValueError(_INVALID)
    except (ValueError, TypeError, KeyError, RecursionError):
        raise ValueError(_INVALID) from None
    return runtime
