"""UNBOUND one-shot continuation of the authenticated rubyopt-v1 preparation.

The final reviewer renders CONTINUATION_CONTRACT exactly once. Until then no
dependency is imported, host file is read, journal is created, or stage is
dispatched. This wrapper owns only a new continuation namespace. The installed
20-member program, earlier journals, credential files, and prepared profiles
remain inputs. The successor pairing module is a separately reviewed input.
"""
import contextlib
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
import types
import zipfile

CONTINUATION_CONTRACT = {'schema': 'amasi267_rubyopt_continuation_contract_v1', 'source_sha': 'e478f1454ec6c8b28a5c9eb51e39ac53baf847dc', 'revision': 'rubyopt-v1', 'profile_sha256': '1ec5371a31adcc32b882a8fe50a6a44ed9be233ce4ae09c51a464a63d9d7c939', 'controller_sha256': '932c30759ac352563fdf3b579cabbdc6e2ef96c1d8225e894788971774648fd4', 'revision_package_sha256': 'ad6bf6bf7e4c8c359bb3798437bda98d0c50fc082e5a4115eeae9dcb84b19a24', 'revision_manifest_sha256': 'f8a9306b8c758a13d7fdf7bfd84bd2ba6fcba05fb58b0f6e6b10292742ec8499', 'prepare_result_sha256': '3da2b370e8a2e4923275cac8d4eb88d3aa5fb1d08bf2abc6bad88ac01588e5f0', 'input_sources': {'AMASI-267-Activation-Package.zip': {'bytes': 130423, 'sha256': 'f43430f8b96fe8c333dae7fc43d480715b0ce3d10e35bdf6feba44c2d20947bb'}, 'AMASI-267-Rubyopt-Revision-Build.json': {'bytes': 4419, 'sha256': 'f8a9306b8c758a13d7fdf7bfd84bd2ba6fcba05fb58b0f6e6b10292742ec8499'}, 'AMASI-267-Rubyopt-Revision.zip': {'bytes': 390169, 'sha256': 'ad6bf6bf7e4c8c359bb3798437bda98d0c50fc082e5a4115eeae9dcb84b19a24'}, 'diagnose267_preflight_host.py': {'bytes': 58155, 'sha256': '461e88a0b2e0915a5b5845965d6f73507e874837aecdc4d04ed3f982591ae9d4'}, 'diagnose267_prepare_host.py': {'bytes': 18756, 'sha256': '924cf9c9f1fdd46ecc3491c0dd8dc57df8c42faf9ae3a1cd6d8d7c582bb86aae'}, 'inspect267_environment_host.py': {'bytes': 47894, 'sha256': 'd7e21d94b5b368a8c3d9b42e4e312c9f720f1be2fc4c848bdf2f46622191985d'}, 'mezan2340-publication-proof.json': {'bytes': 3308, 'sha256': 'd60b7f9abca47ca560a8ed6698d24b997e939dc41093104cd19b5de2df132f73'}, 'pair267_rubyopt_live_host.py': {'bytes': 42928, 'sha256': '0c21c188cb56cd0d348805d93c92ccc95607fee4cf3e4221355705aa3f7a5dcd'}, 'prepare267_rubyopt_host.py': {'bytes': 58462, 'sha256': 'dfc60223e4b1c5815cbc71806621e1d69e9e8db36d13b829475dde31fbe75532'}, 'provision267_purpose_host.py': {'bytes': 25860, 'sha256': '038307e1b07aeb0ddf37c2314c62bacca11524a15c7d93545eb21211597666f3'}, 'resume267_postpurpose_host.py': {'bytes': 25272, 'sha256': '918ea123e158cd6abc3667a83136eab06f201af292d27999ba49daf9bf88aea8'}}, 'pair_module_name': 'pair267_rubyopt_live_host.py', 'publication_name': 'mezan2340-publication-proof.json', 'publication': {'observation': {'activation_performed': False, 'boot_started_at_observations': ['2026-12-10T16:03:29.495701+00:00', '2026-12-10T16:05:22.726672+00:00'], 'branch': 'hotfix/prod-snap-meta-final', 'checks': 3, 'completed_at': '2026-12-10T18:24:00.800126+00:00', 'configuration_changed': False, 'dependency_sha256': {'backend/frontend_build_identity.py': '7896dfa2c9b4fea8c426b47c5b75e331380c0a4a3f947028aa4f5afa101f9d87', 'backend/release_protocol_v5.py': '1961ac18a5363ec425ceec4f98f96f611d378b09e19380d4756bd6776987d8ef'}, 'deployment_sha': '9fa90163cf70d0a660d5280d4b7959b90fa66eeb', 'frontend_artifact_tree_sha256': 'da4a2a3bcd09b40776461ffde38987db711fe9ad679dc7978bd4dd8c4a90b652', 'frontend_checked_requests_per_round': [772, 772, 772], 'frontend_request_list_sha256': 'ddf9887ed31aa63fb9c661fa7b75e9c7fb52046fdafe2ccd79d8d416a52b2a57', 'guard_inactive_after': True, 'guard_inactive_before': True, 'guard_source_sha256': '4e56f1f60f5f79931658b8f95a0aeb2269471025ca84f7e5b651cd284806349a', 'historical_verification_completed_at': None, 'historical_verifier_exit_code': None, 'historical_verifier_stdout_available': False, 'intent_sha256': 'd8e61c7dd55aa0d96844b472d384c15b19163dfd9cb767a71a8ba0062abf683f', 'local_runtime_verified': True, 'ok': True, 'origin': 'https://mezansalla.com', 'publication_performed': False, 'publisher_handoff_url': 'https://github.com/AMASI-SA/AMASI-SA/pull/2340#issuecomment-7590620977', 'read_only': True, 'reason_code': 'CURRENT_OBSERVATION_PASS', 'release_id': 'rg5-e27b43a52a808f51bff58ced0882736ce95ddb1bebe1f4bdd5173530cfda4fb9', 'rounds': [{'boot_started_at': '2026-12-10T16:05:22.726672+00:00', 'completed_at': '2026-12-10T18:14:49.323383+00:00', 'frontend_checked_requests': 772, 'frontend_request_list_sha256': 'ddf9887ed31aa63fb9c661fa7b75e9c7fb52046fdafe2ccd79d8d416a52b2a57', 'frontend_verified': True, 'index': 1, 'started_at': '2026-12-10T18:09:33.417328+00:00'}, {'boot_started_at': '2026-12-10T16:03:29.495701+00:00', 'completed_at': '2026-12-10T18:19:17.921657+00:00', 'frontend_checked_requests': 772, 'frontend_request_list_sha256': 'ddf9887ed31aa63fb9c661fa7b75e9c7fb52046fdafe2ccd79d8d416a52b2a57', 'frontend_verified': True, 'index': 2, 'started_at': '2026-12-10T18:14:51.719329+00:00'}, {'boot_started_at': '2026-12-10T16:03:29.495701+00:00', 'completed_at': '2026-12-10T18:23:58.996203+00:00', 'frontend_checked_requests': 772, 'frontend_request_list_sha256': 'ddf9887ed31aa63fb9c661fa7b75e9c7fb52046fdafe2ccd79d8d416a52b2a57', 'frontend_verified': True, 'index': 3, 'started_at': '2026-12-10T18:19:20.290226+00:00'}], 'runtime_identity_sha256': '61d1b4a04bde1d8e97d79fc002e21e999ac85ae480909760478f5e875bb1afd0', 'schema': 'amasi267_mezan_current_observation_v1', 'source_base_sha': '3de3df2dc2f4f524bcde1ec43cf44c2e3e712e10', 'source_sha': '83006c0f0c42970a0a31e8d796f6ecf871267358', 'source_unchanged': True, 'started_at': '2026-12-10T18:09:30.083608+00:00', 'untracked_inventory_sha256': '65a8ba147eee1bca8b18aae236c8d500cfac905c62e53fd41afe610b0a8dc17b'}, 'observation_sha256': '4e57008cc799d7e51bf4c60eaa9b9e5fd6ecfbce7df0a57af60cdb7daf3f01a2', 'observer_sha256': 'fc5dcc8d608532e681966fb5fe7222d887b8a108a2d1d9a2597361d719348193', 'origin': 'https://mezansalla.com', 'owner_capability_observed_at': '2026-12-10T18:25:42.378Z', 'owner_capability_response': {'sales_handoff_enabled': True}, 'owner_capability_verified': True, 'schema': 'amasi267_mezan_current_evidence_v1'}, 'publication_sha256': 'd60b7f9abca47ca560a8ed6698d24b997e939dc41093104cd19b5de2df132f73', 'publication_verified_at': '2026-12-10T18:24:00.800126+00:00', 'owner_capability_observed_at': '2026-12-10T18:25:42.378Z'}
SCHEMA = "amasi267_rubyopt_continuation_host_v1"
CONTRACT_SCHEMA = "amasi267_rubyopt_continuation_contract_v1"
BINDING_SCHEMA = "amasi267_rubyopt_activation_binding_v1"
SOURCE = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
IMAGE = "sha256:d727602b773a1e8836adbf749e71ea3bbc78e8a821de2f5c99749a9dd0b71d96"
PROFILE_SHA256 = "1ec5371a31adcc32b882a8fe50a6a44ed9be233ce4ae09c51a464a63d9d7c939"
CONTROLLER_SHA256 = "932c30759ac352563fdf3b579cabbdc6e2ef96c1d8225e894788971774648fd4"
PACKAGE_SHA256 = "ad6bf6bf7e4c8c359bb3798437bda98d0c50fc082e5a4115eeae9dcb84b19a24"
MANIFEST_SHA256 = "f8a9306b8c758a13d7fdf7bfd84bd2ba6fcba05fb58b0f6e6b10292742ec8499"
PREPARE_RESULT_SHA256 = "3da2b370e8a2e4923275cac8d4eb88d3aa5fb1d08bf2abc6bad88ac01588e5f0"
PARENT_PROFILE_SHA256 = "213a619d65029366f2bb051f248241d457dcd5c720727bffcec0c8756a67d7fd"
MEZAN_SOURCE = "83006c0f0c42970a0a31e8d796f6ecf871267358"
MEZAN_DEPLOYMENT = "9fa90163cf70d0a660d5280d4b7959b90fa66eeb"
MEZAN_RELEASE_ID = "rg5-e27b43a52a808f51bff58ced0882736ce95ddb1bebe1f4bdd5173530cfda4fb9"
NAMESPACE = Path("/root/amasi-ovh-setup/continuation-267-e478f145-rubyopt-v1")
OLD_PAIR = Path("/root/amasi-ovh-setup/continuation-267-e478f145-v1")
STAGE = Path("/root/amasi-ovh-setup/stage-267-e478f145-rubyopt-v1")
PROFILE = Path("/root/amasi-ovh-setup/profile-267-e478f145-rubyopt-v1")
TOOLS = Path("/usr/local/lib/amasi-chatwoot-v2-267-e478f145-rubyopt-v1")
PAIR_NAME = "pair267_rubyopt_live_host.py"
PUBLICATION_NAME = "mezan2340-publication-proof.json"
SEQUENCE = ("begin", "capture-prior-backup", "windows-bundle", "preflight", "pair", "activate", "mounted", "finalize")
OPERATIONS = SEQUENCE + ("safe-old",)
MAX_PUBLICATION_AGE = 6 * 3600
MAX_INPUT = 4 * 1024**2
MAX_REPORT = 512 * 1024
HEX = re.compile(r"[0-9a-f]{64}\Z")
BASE_SOURCES = {
    "AMASI-267-Activation-Package.zip": (130423, "f43430f8b96fe8c333dae7fc43d480715b0ce3d10e35bdf6feba44c2d20947bb"),
    "AMASI-267-Rubyopt-Revision.zip": (390169, PACKAGE_SHA256),
    "AMASI-267-Rubyopt-Revision-Build.json": (4419, MANIFEST_SHA256),
    "prepare267_rubyopt_host.py": (58462, "dfc60223e4b1c5815cbc71806621e1d69e9e8db36d13b829475dde31fbe75532"),
    "diagnose267_prepare_host.py": (18756, "924cf9c9f1fdd46ecc3491c0dd8dc57df8c42faf9ae3a1cd6d8d7c582bb86aae"),
    "diagnose267_preflight_host.py": (58155, "461e88a0b2e0915a5b5845965d6f73507e874837aecdc4d04ed3f982591ae9d4"),
    "inspect267_environment_host.py": (47894, "d7e21d94b5b368a8c3d9b42e4e312c9f720f1be2fc4c848bdf2f46622191985d"),
    "resume267_postpurpose_host.py": (25272, "918ea123e158cd6abc3667a83136eab06f201af292d27999ba49daf9bf88aea8"),
    "provision267_purpose_host.py": (25860, "038307e1b07aeb0ddf37c2314c62bacca11524a15c7d93545eb21211597666f3"),
}
CONTRACT_KEYS = frozenset({"schema", "source_sha", "revision", "profile_sha256", "controller_sha256",
    "revision_package_sha256", "revision_manifest_sha256", "prepare_result_sha256", "input_sources",
    "pair_module_name", "publication_name", "publication", "publication_sha256", "publication_verified_at",
    "owner_capability_observed_at"})
BINDING_KEYS = frozenset({"schema", "source_sha", "revision", "attempt_id", "profile_sha256",
    "controller_sha256", "revision_package_sha256", "publication_sha256", "prepare_begin_sha256",
    "prepare_result_sha256", "original_record_sha256", "failed_continuation_sha256", "recovery_record_sha256",
    "purpose_attempt_sha256"})
REPORT_KEYS = frozenset({"schema", "operation", "source_sha", "attempt_id", "binding_sha256", "profile_sha256",
    "publication_sha256", "ok", "reason_code", "controller_invoked", "controller_result", "controller_exit",
    "proof", "gate_completed", "activation_may_have_started", "activation_outcome_unknown",
    "safe_to_resume_old_task", "old_records_untouched", "journal_created", "partial_state_retained", "retry_permitted"})
REASONS = frozenset({"HOST_OPERATION_PASS", "CONTINUATION_CONTRACT_UNBOUND", "CONTINUATION_CONTRACT_REJECTED",
    "INPUT_SOURCES_REJECTED", "BINDING_REJECTED", "PAIR_MODULE_REJECTED", "PUBLICATION_REJECTED",
    "PUBLICATION_EXPIRED", "PREPARED_LINEAGE_REJECTED", "ORIGINAL_FRONTIER_CHANGED", "NEW_JOURNAL_EXISTS",
    "NEW_JOURNAL_REJECTED", "OPERATION_PHASE_REJECTED", "OPERATION_ALREADY_STARTED", "OLD_STATE_NOT_READY",
    "CONTROLLER_RESULT_REJECTED", "PAIR_RESULT_REJECTED", "MOUNTED_PROOF_REQUIRED", "ORIGINAL_RECORDS_CHANGED",
    "EXISTING_LOCK_BUSY", "EXISTING_LOCK_REJECTED", "EXISTING_LOCK_CHANGED", "HOST_OPERATION_REVIEW_REQUIRED",
    "ACTIVATION_OUTCOME_UNKNOWN", "OPERATION_RECEIPT_WRITE_REVIEW_REQUIRED", "OUTPUT_REJECTED"})


class ContinuationRejected(Exception):
    pass


def need(ok, code):
    if not ok:
        raise ContinuationRejected(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def parse(raw):
    def unique(rows):
        value = {}
        for key, item in rows:
            need(key not in value, "INPUT_SOURCES_REJECTED")
            value[key] = item
        return value
    try:
        return json.loads(raw, object_pairs_hook=unique,
            parse_constant=lambda _: (_ for _ in ()).throw(ContinuationRejected("INPUT_SOURCES_REJECTED")))
    except (ValueError, UnicodeError, TypeError):
        raise ContinuationRejected("INPUT_SOURCES_REJECTED") from None


def timestamp(value):
    need(type(value) is str and len(value) <= 40, "PUBLICATION_REJECTED")
    try:
        result = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        need(result.tzinfo is not None and result.utcoffset() == dt.timedelta(0), "PUBLICATION_REJECTED")
        return result.timestamp()
    except (ValueError, OverflowError):
        raise ContinuationRejected("PUBLICATION_REJECTED") from None


def contract():
    value = CONTINUATION_CONTRACT
    need(type(value) is dict and value, "CONTINUATION_CONTRACT_UNBOUND")
    expected = {"schema": CONTRACT_SCHEMA, "source_sha": SOURCE, "revision": "rubyopt-v1",
        "profile_sha256": PROFILE_SHA256, "controller_sha256": CONTROLLER_SHA256,
        "revision_package_sha256": PACKAGE_SHA256, "revision_manifest_sha256": MANIFEST_SHA256,
        "prepare_result_sha256": PREPARE_RESULT_SHA256, "pair_module_name": PAIR_NAME,
        "publication_name": PUBLICATION_NAME}
    need(set(value) == CONTRACT_KEYS and all(type(value[k]) is type(v) and value[k] == v for k, v in expected.items()),
         "CONTINUATION_CONTRACT_REJECTED")
    rows = value["input_sources"]
    need(type(rows) is dict and set(rows) == set(BASE_SOURCES) | {PAIR_NAME, PUBLICATION_NAME}, "CONTINUATION_CONTRACT_REJECTED")
    for name, row in rows.items():
        need(type(row) is dict and set(row) == {"bytes", "sha256"} and type(row["bytes"]) is int
             and 0 < row["bytes"] <= MAX_INPUT and type(row["sha256"]) is str and HEX.fullmatch(row["sha256"]),
             "CONTINUATION_CONTRACT_REJECTED")
        if name in BASE_SOURCES:
            need((row["bytes"], row["sha256"]) == BASE_SOURCES[name], "CONTINUATION_CONTRACT_REJECTED")
    need(type(value["publication"]) is dict
         and sha(canonical(value["publication"]) + b"\n") == value["publication_sha256"]
         == rows[PUBLICATION_NAME]["sha256"], "PUBLICATION_REJECTED")
    verified, capability = timestamp(value["publication_verified_at"]), timestamp(value["owner_capability_observed_at"])
    need(verified <= capability, "PUBLICATION_REJECTED")
    return value


def validate_binding(binding, value):
    need(type(binding) is dict and set(binding) == BINDING_KEYS and binding["schema"] == BINDING_SCHEMA
         and binding["source_sha"] == SOURCE and binding["revision"] == "rubyopt-v1"
         and type(binding["attempt_id"]) is str and re.fullmatch(r"[0-9a-f]{32}", binding["attempt_id"]), "BINDING_REJECTED")
    for name in BINDING_KEYS - {"schema", "source_sha", "revision", "attempt_id"}:
        need(type(binding[name]) is str and HEX.fullmatch(binding[name]), "BINDING_REJECTED")
    for name in ("profile_sha256", "controller_sha256", "revision_package_sha256", "publication_sha256", "prepare_result_sha256"):
        need(binding[name] == value[name], "BINDING_REJECTED")


def load_source(raw, name):
    module = types.ModuleType("rubyopt_continuation_" + name.replace(".", "_"))
    module.__file__ = name
    exec(compile(raw, name, "exec"), module.__dict__)
    return module


def authenticate_inputs(value, sources):
    need(type(sources) is dict and set(sources) == set(value["input_sources"]), "INPUT_SOURCES_REJECTED")
    for name, row in value["input_sources"].items():
        need(type(sources[name]) is bytes and len(sources[name]) == row["bytes"] and sha(sources[name]) == row["sha256"],
             "INPUT_SOURCES_REJECTED")
    with zipfile.ZipFile(io.BytesIO(sources["AMASI-267-Activation-Package.zip"])) as archive:
        need(len(archive.infolist()) == 20 and len(set(archive.namelist())) == 20, "INPUT_SOURCES_REJECTED")
        original_members = {name: sha(archive.read(name)) for name in archive.namelist()}
    receiver = load_source(sources["prepare267_rubyopt_host.py"], "prepare267_rubyopt_host.py")
    revision = parse(sources["AMASI-267-Rubyopt-Revision-Build.json"])
    need(type(revision) is dict and revision["paths"]["stage"] == str(STAGE)
         and revision["controller_sha256"] == CONTROLLER_SHA256, "INPUT_SOURCES_REJECTED")
    receiver.authenticate_package(sources["AMASI-267-Rubyopt-Revision.zip"], revision, original_members)
    environment, preflight, diagnostic, frames = receiver.dependencies({name: sources[name] for name in receiver.DEPENDENCIES})
    frontier = load_source(sources["resume267_postpurpose_host.py"], "resume267_postpurpose_host.py")
    pair = load_source(sources[PAIR_NAME], PAIR_NAME)
    need(pair.SOURCE == SOURCE and pair.JOURNAL == NAMESPACE / "pair" and pair.TOOLS == TOOLS
         and pair.RELEASE == Path("/srv/amasi/chatwoot/runtime/accepted-" + SOURCE)
         and pair.RUNTIME == Path("/etc/mezan-csa-agentbot/runtime.json") and pair.UNIT == "mezan-csa-agentbot.service"
         and pair.MEZAN_SOURCE == MEZAN_SOURCE and pair.MEZAN_DEPLOYMENT == MEZAN_DEPLOYMENT
         and pair.RELEASE_ID == MEZAN_RELEASE_ID and pair.MAX_PUBLICATION_AGE == MAX_PUBLICATION_AGE
         and pair.MAX_PAIR_AGE == 120 and pair.PAIR_SECONDS == 60 and pair.BODY == b"{}"
         and pair.PATHS == {"product-commercial": "/api/internal/whatsapp/product-commercial/read",
                            "sales-handoff": "/api/internal/whatsapp/sales-handoffs/record"}, "PAIR_MODULE_REJECTED")
    need(all(callable(getattr(pair, name, None)) for name in ("begin", "run_pairing", "activation_gate", "verify_mounted",
        "validate_publication", "publication_freshness", "Journal", "rebound", "canonical")), "PAIR_MODULE_REJECTED")
    publication = parse(sources[PUBLICATION_NAME])
    need(publication == value["publication"] and pair.canonical(publication) == sources[PUBLICATION_NAME], "PUBLICATION_REJECTED")
    return types.SimpleNamespace(value=value, sources=sources, original_members=original_members,
        receiver=receiver, revision=revision, diagnostic=diagnostic, preflight=preflight,
        frontier=frontier, pair=pair, publication=publication, environment=environment, frames=frames)


def fresh(context):
    value, pair = context.value, context.pair
    pair.validate_publication(context.publication, value["publication_sha256"])
    observed = pair.publication_freshness(context.publication)
    need(type(observed) in (tuple, list) and tuple(observed) == (value["publication_verified_at"], value["owner_capability_observed_at"]),
         "PUBLICATION_REJECTED")
    now = time.time()
    need(all(0 <= now - timestamp(item) <= MAX_PUBLICATION_AGE for item in observed), "PUBLICATION_EXPIRED")


def protected_json(context, path, *, limit=MAX_REPORT):
    raw = context.diagnostic.read_protected(path, limit=limit)
    value = parse(raw)
    need(raw == canonical(value), "NEW_JOURNAL_REJECTED")
    return value


def original_frontier(context):
    context.diagnostic.safe_dir(OLD_PAIR)
    paths = list(OLD_PAIR.iterdir())
    need(len(paths) == 3 and {p.name for p in paths} == {"lock", "begin.json", "begin-complete.json"}, "ORIGINAL_FRONTIER_CHANGED")
    result = {}
    for path in paths:
        info = path.lstat()
        need(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
             and stat.S_IMODE(info.st_mode) == 0o600, "ORIGINAL_FRONTIER_CHANGED")
        result[path.name] = sha(context.diagnostic.read_protected(path))
    return result


def lineage(context, binding):
    diagnostic, controller = context.diagnostic, context.controller
    controller.host_guard()
    controller.verify_prepared()
    need(sha(diagnostic.read_protected(PROFILE / "inactive-manifest.json")) == PROFILE_SHA256, "PREPARED_LINEAGE_REJECTED")
    need(sha(diagnostic.read_protected(context.original.PROFILE / "inactive-manifest.json")) == PARENT_PROFILE_SHA256,
         "PREPARED_LINEAGE_REJECTED")
    claim = protected_json(context, STAGE / "transition.json")
    expected = {"schema": "amasi267_rubyopt_transition_v1", "revision_contract_sha256": sha(canonical(context.revision)),
        "source_sha": SOURCE, "parent_profile_sha256": PARENT_PROFILE_SHA256, "package_sha256": PACKAGE_SHA256,
        "controller_sha256": CONTROLLER_SHA256, "activation_requested": False, "retry_permitted": False}
    need(type(claim) is dict and all(type(claim.get(k)) is type(v) and claim[k] == v for k, v in expected.items()),
         "PREPARED_LINEAGE_REJECTED")
    before = original_frontier(context)
    need(sha(canonical(before)) == claim.get("original_frontier_sha256"), "ORIGINAL_FRONTIER_CHANGED")
    expected_complete = {"schema": "amasi267_rubyopt_prepare_host_v1", "source_sha": SOURCE,
        "profile_sha256": PROFILE_SHA256, "prepare_passed": True, "preflight_passed": True,
        "activation_requested": False, "activation_performed": False, "retry_permitted": False}
    need(protected_json(context, STAGE / "complete.json") == expected_complete
         and protected_json(context, STAGE / "prepare-complete.json") == {"profile_sha256": PROFILE_SHA256},
         "PREPARED_LINEAGE_REJECTED")
    preflight = protected_json(context, STAGE / "preflight-complete.json")
    need(type(preflight) is dict and set(preflight) == {"profile_sha256", "private_proof_sha256"}
         and preflight["profile_sha256"] == PROFILE_SHA256 and type(preflight["private_proof_sha256"]) is str
         and HEX.fullmatch(preflight["private_proof_sha256"]), "PREPARED_LINEAGE_REJECTED")
    need(not os.path.lexists(STAGE / "failure.json"), "PREPARED_LINEAGE_REJECTED")
    old_begin = parse(diagnostic.read_protected(OLD_PAIR / "begin.json"))
    need(type(old_begin) is dict and old_begin.get("schema") == "amasi267_pair_private_journal_v1"
         and old_begin.get("source_sha") == SOURCE and old_begin.get("original_record_sha256") == binding["original_record_sha256"]
         and old_begin.get("retry_permitted") is False, "ORIGINAL_FRONTIER_CHANGED")
    snapshot = context.frontier.rebind_snapshot(old_begin["private_snapshot"], context.sources["provision267_purpose_host.py"])
    snapshot.assert_unchanged()
    return before, snapshot


def preserved(context, before, snapshot):
    snapshot.assert_unchanged()
    need(original_frontier(context) == before
         and sha(context.diagnostic.read_protected(context.original.PROFILE / "inactive-manifest.json")) == PARENT_PROFILE_SHA256,
         "ORIGINAL_RECORDS_CHANGED")


def wrapper_binding(context, binding):
    return {"schema": "amasi267_rubyopt_private_binding_v1", "contract_sha256": sha(canonical(context.value)),
            "binding": binding, "binding_sha256": sha(canonical(binding)), "retry_permitted": False}


def result(operation, binding):
    def digest(name):
        value = binding.get(name) if type(binding) is dict else None
        return value if type(value) is str and HEX.fullmatch(value) else ""
    attempt = binding.get("attempt_id") if type(binding) is dict else None
    attempt = attempt if type(attempt) is str and re.fullmatch(r"[0-9a-f]{32}", attempt) else ""
    return {"schema": SCHEMA, "operation": operation if operation in OPERATIONS else "",
        "source_sha": SOURCE, "attempt_id": attempt, "binding_sha256": "", "profile_sha256": PROFILE_SHA256,
        "publication_sha256": digest("publication_sha256"), "ok": False, "reason_code": "HOST_OPERATION_REVIEW_REQUIRED",
        "controller_invoked": False, "controller_result": None, "controller_exit": None, "proof": None,
        "gate_completed": False, "activation_may_have_started": False, "activation_outcome_unknown": False,
        "safe_to_resume_old_task": False, "old_records_untouched": False, "journal_created": False,
        "partial_state_retained": False, "retry_permitted": False}


def validate_receipt(value, operation, binding):
    need(type(value) is dict and set(value) == REPORT_KEYS and value["schema"] == SCHEMA
         and value["operation"] == operation and value["source_sha"] == SOURCE
         and value["binding_sha256"] == sha(canonical(binding)) and value["attempt_id"] == binding["attempt_id"]
         and value["profile_sha256"] == PROFILE_SHA256 and value["publication_sha256"] == binding["publication_sha256"]
         and value["ok"] is True and value["reason_code"] == "HOST_OPERATION_PASS"
         and value["retry_permitted"] is False and value["activation_outcome_unknown"] is False,
         "OPERATION_PHASE_REJECTED")


def pair_args(context, binding):
    return (context.publication, binding["publication_sha256"], binding["original_record_sha256"], binding["attempt_id"])


def namespace_ready(context, binding, operation):
    diagnostic = context.diagnostic
    diagnostic.safe_dir(NAMESPACE)
    need(stat.S_IMODE(NAMESPACE.lstat().st_mode) == 0o700, "NEW_JOURNAL_REJECTED")
    need(protected_json(context, NAMESPACE / "binding.json") == wrapper_binding(context, binding), "BINDING_REJECTED")
    previous = SEQUENCE[:SEQUENCE.index(operation)]
    expected = {"lock", "binding.json", "pair"}
    preceding = sha(canonical(wrapper_binding(context, binding)))
    for name in previous:
        expected.update({name + "-intent.json", name + "-result.json"})
        intent = protected_json(context, NAMESPACE / (name + "-intent.json"))
        need(type(intent) is dict and set(intent) == {"schema", "operation", "binding_sha256", "previous_sha256", "created_at_unix", "retry_permitted"}
             and intent["schema"] == "amasi267_rubyopt_operation_intent_v1" and intent["operation"] == name
             and intent["binding_sha256"] == sha(canonical(binding)) and intent["previous_sha256"] == preceding
             and type(intent["created_at_unix"]) is int and 0 < intent["created_at_unix"] <= time.time()
             and intent["retry_permitted"] is False, "OPERATION_PHASE_REJECTED")
        row = protected_json(context, NAMESPACE / (name + "-result.json"))
        validate_receipt(row, name, binding)
        preceding = sha(canonical(row))
    names = {p.name for p in NAMESPACE.iterdir()}
    need(not {operation + "-intent.json", operation + "-result.json"} & names, "OPERATION_ALREADY_STARTED")
    need(names == expected, "OPERATION_PHASE_REJECTED")
    for path in NAMESPACE.iterdir():
        info = path.lstat()
        if path.name == "pair":
            need(stat.S_ISDIR(info.st_mode), "NEW_JOURNAL_REJECTED")
        else:
            need(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1 and stat.S_IMODE(info.st_mode) == 0o600,
                 "NEW_JOURNAL_REJECTED")
    return preceding


def write_intent(context, binding, operation, previous):
    value = {"schema": "amasi267_rubyopt_operation_intent_v1", "operation": operation,
        "binding_sha256": sha(canonical(binding)), "previous_sha256": previous,
        "created_at_unix": int(time.time()), "retry_permitted": False}
    context.receiver.write_exclusive(NAMESPACE / (operation + "-intent.json"), canonical(value), context.diagnostic)


def dispatch_stage(context, operation, report):
    controller = context.controller
    report["controller_invoked"] = True
    if operation == "activate":
        report.update(activation_may_have_started=True, activation_outcome_unknown=True)
    try:
        value = controller.perform_stage(operation)
        code = 0
    except Exception as exc:
        public = str(exc)
        if public not in context.receiver.ERROR_CODES:
            public = "STAGE_REJECTED_REVIEW_PRIVATE_STATE"
        active = controller.path_present(controller.JOURNAL / "candidate_start_intent.json")
        safe = controller.safe_prior_task()
        reason = "PRESTART_ROLLBACK_VERIFIED" if safe and controller.JOURNAL.exists() else "NO_SWITCH_STARTED" if safe else public
        value = controller.result(operation, False, reason_code=reason, failure_reason_code=public,
            activation_performed=active, safe_to_resume_old_task=safe, partial_state_retained=active)
        code = 1
    need(type(value) is dict and value.get("schema") == "amasi-267-owner-stage-v1" and value.get("stage") == operation
         and value.get("source_sha") == SOURCE and value.get("image_id") == IMAGE
         and type(value.get("ok")) is bool and type(value.get("activation_performed")) is bool
         and type(value.get("safe_to_resume_old_task")) is bool and (code == 0) is value["ok"], "CONTROLLER_RESULT_REJECTED")
    report.update(controller_result=value, controller_exit=code, activation_outcome_unknown=False,
                  safe_to_resume_old_task=value["safe_to_resume_old_task"])
    return value["ok"]


def validate_pair_result(context, proof, operation, binding):
    need(type(proof) is dict and proof.get("schema") == context.pair.SCHEMA and proof.get("operation") == operation
         and proof.get("source_sha") == SOURCE and proof.get("attempt_id") == binding["attempt_id"]
         and proof.get("publication_sha256") == binding["publication_sha256"]
         and proof.get("original_record_sha256") == binding["original_record_sha256"]
         and type(proof.get("ok")) is bool and proof.get("retry_permitted") is False, "PAIR_RESULT_REJECTED")


def execute(operation, binding, input_sources):
    report = result(operation, binding)
    context = before = snapshot = None
    fds = []
    intent_written = intent_attempted = False
    prior_umask, prior_bytecode = os.umask(0o077), sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        value = contract()
        need(operation in OPERATIONS, "BINDING_REJECTED")
        validate_binding(binding, value)
        report["binding_sha256"] = sha(canonical(binding))
        context = authenticate_inputs(value, input_sources)
        with contextlib.redirect_stdout(context.diagnostic.Quiet()), contextlib.redirect_stderr(context.diagnostic.Quiet()):
            context.original = context.diagnostic.authenticate(context.original_members)
            context.original.host_guard()
            # Never acquire capture here: unchanged activate() releases it before
            # starting its backup service, which must be able to acquire it.
            for path in (context.original.LOCK, context.preflight.META_LOCK, OLD_PAIR / "lock"):
                fds.append(context.receiver.existing_exclusive_lock(path, context.diagnostic))
            context.controller = context.receiver.new_controller(context.revision, context.diagnostic)
            before, snapshot = lineage(context, binding)
            if operation == "safe-old":
                report["safe_to_resume_old_task"] = context.original.safe_prior_task() is True
                need(report["safe_to_resume_old_task"], "OLD_STATE_NOT_READY")
                preserved(context, before, snapshot)
                report.update(ok=True, reason_code="HOST_OPERATION_PASS", old_records_untouched=True)
                return report
            fresh(context)
            if operation in SEQUENCE[:SEQUENCE.index("mounted")]:
                need(not os.path.lexists(context.controller.JOURNAL) and context.original.safe_prior_task(), "OLD_STATE_NOT_READY")
            if operation == "begin":
                context.diagnostic.safe_dir(NAMESPACE.parent)
                need(not os.path.lexists(NAMESPACE), "NEW_JOURNAL_EXISTS")
                os.mkdir(NAMESPACE, 0o700)
                report["journal_created"] = report["partial_state_retained"] = True
                context.receiver.sync_dir(NAMESPACE.parent)
                context.receiver.write_exclusive(NAMESPACE / "lock", b"", context.diagnostic)
                fds.append(context.receiver.existing_exclusive_lock(NAMESPACE / "lock", context.diagnostic))
                bound = wrapper_binding(context, binding)
                context.receiver.write_exclusive(NAMESPACE / "binding.json", canonical(bound), context.diagnostic)
                previous = sha(canonical(bound))
            else:
                fds.append(context.receiver.existing_exclusive_lock(NAMESPACE / "lock", context.diagnostic))
                previous = namespace_ready(context, binding, operation)
            intent_attempted = True
            write_intent(context, binding, operation, previous)
            intent_written = True
            args = pair_args(context, binding)
            if operation == "begin":
                proof = context.pair.begin(snapshot, *args)
                validate_pair_result(context, proof, "begin", binding)
                report["proof"] = proof
                ok = proof["ok"]
            elif operation == "pair":
                proof = context.pair.run_pairing(context.frontier, context.sources["provision267_purpose_host.py"], *args)
                validate_pair_result(context, proof, "pair", binding)
                report["proof"] = proof
                ok = proof["ok"]
            elif operation == "activate":
                with context.pair.activation_gate(context.frontier, context.sources["provision267_purpose_host.py"],
                                                  context.controller, *args):
                    ok = dispatch_stage(context, operation, report)
                report["gate_completed"] = True
            elif operation == "mounted":
                proof = context.pair.verify_mounted(context.frontier, context.sources["provision267_purpose_host.py"],
                                                    context.controller, *args)
                validate_pair_result(context, proof, "mounted", binding)
                report["proof"] = proof
                ok = proof["ok"]
            elif operation == "finalize":
                expected = context.pair.ACTIVATION_FILES | {"mounted-intent.json", "mounted-result.json"}
                with context.pair.Journal(*args, expected) as journal:
                    mounted = context.pair.parse(context.pair.read_file(journal.fd, "mounted-result.json"))
                    journal.validate_receipt(mounted, "mounted", "MOUNTED_PAIRS_VERIFIED")
                    recorded = protected_json(context, NAMESPACE / "mounted-result.json")
                    need(recorded["proof"] == mounted and mounted["loaded_credentials_verified"] is True,
                         "MOUNTED_PROOF_REQUIRED")
                    current = context.pair.rebound(context.frontier, context.sources["provision267_purpose_host.py"], journal)
                    current.assert_unchanged()
                    journal.current()
                    ok = dispatch_stage(context, operation, report)
                    current.assert_unchanged()
                    journal.current()
                report["gate_completed"] = True
            else:
                with context.pair.Journal(*args, context.pair.BASE_FILES) as journal:
                    context.pair.rebound(context.frontier, context.sources["provision267_purpose_host.py"], journal).assert_unchanged()
                    ok = dispatch_stage(context, operation, report)
                    journal.current()
            preserved(context, before, snapshot)
            report.update(ok=ok, reason_code="HOST_OPERATION_PASS" if ok else "HOST_OPERATION_REVIEW_REQUIRED",
                          old_records_untouched=True, partial_state_retained=not ok)
            if operation not in ("activate", "mounted", "finalize"):
                report["safe_to_resume_old_task"] = context.original.safe_prior_task() is True
    except BaseException as exc:
        public = str(exc)
        report.update(ok=False, reason_code=public if public in REASONS else "HOST_OPERATION_REVIEW_REQUIRED",
                      partial_state_retained=report["journal_created"] or intent_attempted)
        if report["activation_outcome_unknown"]:
            report["reason_code"] = "ACTIVATION_OUTCOME_UNKNOWN"
    finally:
        if context is not None and before is not None and snapshot is not None:
            try:
                preserved(context, before, snapshot)
                report["old_records_untouched"] = True
            except BaseException:
                report.update(ok=False, old_records_untouched=False, partial_state_retained=True)
                if report["reason_code"] == "HOST_OPERATION_PASS":
                    report["reason_code"] = "ORIGINAL_RECORDS_CHANGED"
        if context is not None and intent_written:
            try:
                context.receiver.write_exclusive(NAMESPACE / (operation + "-result.json"), canonical(report), context.diagnostic)
            except BaseException:
                report.update(ok=False, reason_code="OPERATION_RECEIPT_WRITE_REVIEW_REQUIRED", partial_state_retained=True)
        for fd in reversed(fds):
            os.close(fd)
        sys.dont_write_bytecode = prior_bytecode
        os.umask(prior_umask)
    return report


def main(operation, binding, input_sources):
    try:
        report = execute(operation, binding, input_sources)
        need(type(report) is dict and set(report) == REPORT_KEYS, "OUTPUT_REJECTED")
        raw = canonical(report)
        need(len(raw) <= MAX_REPORT, "OUTPUT_REJECTED")
    except BaseException:
        print("AMASI267_RUBYOPT_CONTINUATION_OUTCOME_UNKNOWN")
        return 2
    print(raw.decode("ascii"))
    return 0 if report["ok"] else 1
