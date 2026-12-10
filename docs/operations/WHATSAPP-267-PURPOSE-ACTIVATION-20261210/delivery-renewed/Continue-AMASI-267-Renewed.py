#!/usr/bin/env python3
"""Continue the reviewed #267 prepare failure once, using retained exact inputs.

The final distributor must pin the supplementary review package and publication
receipt before this file can run. The original failure record is never edited.
No release download, transfer, key generation or automatic retry is exposed.
"""
import argparse
import base64
import contextlib
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
import types
import uuid
import zipfile


SOURCE = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
SCHEMA = "amasi267_owner_continuation_v1"
CONTROL_SCHEMA = "amasi267_continuation_host_control_v1"
OWNER_NAME = "Activate-AMASI-267.py"
OWNER_SHA256 = "586f1d8d906fd8c9228d6961950407c0ba0be7360e2a604c6dd62e3bf5b2717c"
OWNER_BYTES = 46836
ORIGINAL_NAME = "activation-267-e478f145-owner-state.json"
PURPOSE_ATTEMPT_NAME = "purpose-267-e478f145-owner-attempt.json"
ATTEMPT_NAME = "activation-267-e478f145-continuation-v1.json"
TRANSFER_NAME = "AMASI-267-Purpose-Transfer.json"
TRANSFER_SHA256 = "17a0a78fc7feb2a19e5ece25640535506ea713a6b886f73e2d1a8ed4c507f640"
REQUEST_SHA256 = "ffb0377ef8420227a13f95ab0838313bb595b9e3dcb4ec65a768dbd145bec665"
PACKAGE_NAME = "AMASI-267-Continuation-Renewed.zip"
PACKAGE_SHA256 = '3b0e0eeacad6973b24b7d83567ec3117df6a835e0ad7cc35087760985c93aee4'
PACKAGE_BYTES = 140099
PACKAGE_MEMBERS = {'AMASI-267-Purpose-Public-Request.json': '5832ecef611115451b67f6dea8d47d51492a4ab810a1bdca6f6f68c6bbff4aed', 'diagnose267_prepare_host.py': '924cf9c9f1fdd46ecc3491c0dd8dc57df8c42faf9ae3a1cd6d8d7c582bb86aae', 'mezan-publication-proof.json': '6677af5091d663ea10f3d32e5b3c9cc5ce89ce5e75c1e235fbe9124ad3e003f1', 'pair267_live_host.py': 'f2611c23fa7b44cc2a02d3cc94517d549da7db35fe537299616c1acfc5601cb8', 'provision267_purpose_host.py': '038307e1b07aeb0ddf37c2314c62bacca11524a15c7d93545eb21211597666f3', 'resume267_frontier_host.py': '8315f3974a19eae394269994b58354892ed774510d80278a9e3d08349fad4291', 'resume267_postpurpose_host.py': '918ea123e158cd6abc3667a83136eab06f201af292d27999ba49daf9bf88aea8'}
PUBLICATION_SHA256 = '6677af5091d663ea10f3d32e5b3c9cc5ce89ce5e75c1e235fbe9124ad3e003f1'
PUBLICATION_NAME = "mezan-publication-proof.json"
REQUEST_NAME = "AMASI-267-Purpose-Public-Request.json"
NEW_FRONTIER_NAME = "resume267_postpurpose_host.py"
PAIR_NAME = "pair267_live_host.py"
FROZEN_SOURCES = {
    "resume267_postpurpose_host.py": "918ea123e158cd6abc3667a83136eab06f201af292d27999ba49daf9bf88aea8",
    "diagnose267_prepare_host.py": "924cf9c9f1fdd46ecc3491c0dd8dc57df8c42faf9ae3a1cd6d8d7c582bb86aae",
    "resume267_frontier_host.py": "8315f3974a19eae394269994b58354892ed774510d80278a9e3d08349fad4291",
    "provision267_purpose_host.py": "038307e1b07aeb0ddf37c2314c62bacca11524a15c7d93545eb21211597666f3",
}
EXPECTED_MEMBERS = set(FROZEN_SOURCES) | {NEW_FRONTIER_NAME, PAIR_NAME, PUBLICATION_NAME, REQUEST_NAME}
MAX_FILE = 2 * 1024 * 1024
MAX_PACKAGE = 4 * 1024 * 1024
MAX_CONTROL = 65536
MAX_PUBLICATION_AGE = 6 * 3600
PUBLICATION_SCHEMA = "amasi267_mezan_purpose_publication_v1"
ORIGIN = "https://mezansalla.com"
MEZAN_SOURCE = "63fc1ab62ca7dbb553ef0c822673f09e178fcfb1"
MEZAN_DEPLOYMENT = "3de3df2dc2f4f524bcde1ec43cf44c2e3e712e10"
RELEASE_ID = "rg5-d48095bcf406ac7f11d6238ab163295e9307a637ffd5a5aacc5c99a74f20768f"
PUBLICATION_FIELDS = frozenset({
    "schema", "origin", "mezan_source_sha", "mezan_deployment_sha", "release_id",
    "prepared_at", "verified_at", "boot_started_at_observations", "official_verified",
    "official_checks", "guard_inactive", "platform_version", "platform_deployment_id",
    "owner_capability_verified", "owner_capability_observed_at",
})
RENEWED_PUBLICATION_SCHEMA = "amasi267_mezan_purpose_publication_v2"
ORIGINAL_PUBLICATION_SHA256 = "974e16352ee2d81fb95625889e6303a35a9c00e45dd40384d5497e6094944a65"
ORIGINAL_OFFICIAL_STDOUT_SHA256 = "95d48d3e55a7406281e39c6df6de2278a5508791bc5f118f7359430ca59af484"
REVALIDATION_SCHEMA = "amasi267_mezan_readonly_revalidation_v1"
GUARD_SOURCE_SHA256 = "4e56f1f60f5f79931658b8f95a0aeb2269471025ca84f7e5b651cd284806349a"
FRONTEND_ARTIFACT_TREE_SHA256 = "da4a2a3bcd09b40776461ffde38987db711fe9ad679dc7978bd4dd8c4a90b652"
RENEWED_PUBLICATION_FIELDS = frozenset({
    "schema", "origin", "publication", "publication_sha256", "official_stdout_sha256",
    "revalidation", "owner_capability_verified", "owner_capability_observed_at",
})
REVALIDATION_FIELDS = frozenset({
    "schema", "original_publication_sha256", "original_official_stdout_sha256",
    "source_sha", "deployment_sha", "release_id", "prepared_at", "started_at",
    "completed_at", "boot_started_at_observations", "frontend_artifact_tree_sha256",
    "frontend_checked_requests_per_round", "guard_inactive_before", "guard_inactive_after",
    "guard_source_sha256", "read_only", "configuration_changed", "publication_performed",
    "activation_performed", "ok",
})
HEX = re.compile(r"[0-9a-f]{64}\Z")
CHECK_STAGES = (
    "program_authentication", "host_guard", "journal_absent", "existing_shared_locks",
    "accepted_worker", "accepted_runtime_import", "planner_import", "prior_config",
    "bank_input", "plan", "candidate_config", "updater_import", "credential_metadata",
    "credential_validation",
)
CREDENTIAL_NAMES = tuple("mezan." + purpose + suffix
    for purpose in ("stage", "commercial", "offer-economics", "product-commercial", "sales-handoff")
    for suffix in (".key", ".key-id"))
METADATA_FLAGS = {"mode_ok", "no_symlink", "present", "regular", "root_owner", "single_link"}


class Blocked(Exception):
    pass


def need(ok, code):
    if not ok:
        raise Blocked(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def parse(raw):
    def unique(rows):
        value = {}
        for key, item in rows:
            need(key not in value, "DUPLICATE_JSON_KEY")
            value[key] = item
        return value
    return json.loads(raw, object_pairs_hook=unique,
        parse_constant=lambda _: (_ for _ in ()).throw(Blocked("NONFINITE_JSON")))


def identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns, info.st_nlink,
            getattr(info, "st_file_attributes", 0))


def read_plain(path, *, limit=MAX_FILE):
    path = Path(path)
    before = path.lstat()
    need(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and not path.is_symlink()
         and not getattr(before, "st_file_attributes", 0) & 0x400
         and 0 < before.st_size <= limit, "LOCAL_INPUT_METADATA_REJECTED")
    raw = path.read_bytes()
    need(identity(before) == identity(path.lstat()) and len(raw) == before.st_size,
         "LOCAL_INPUT_CHANGED_DURING_READ")
    return raw


def absent(path):
    try:
        Path(path).lstat()
    except FileNotFoundError:
        return True
    return False


def require_present(path, code):
    need(not absent(path), code)


def module_from(raw, name, path):
    module = types.ModuleType(name)
    module.__file__ = str(path)
    exec(compile(raw, str(path), "exec"), module.__dict__)
    return module


def package_contract():
    need(type(PACKAGE_SHA256) is str and HEX.fullmatch(PACKAGE_SHA256)
         and type(PACKAGE_BYTES) is int and 0 < PACKAGE_BYTES <= MAX_PACKAGE
         and type(PUBLICATION_SHA256) is str and HEX.fullmatch(PUBLICATION_SHA256),
         "FINAL_REVIEWED_CONTINUATION_BUILD_REQUIRED")
    need(type(PACKAGE_MEMBERS) is dict and set(PACKAGE_MEMBERS) == EXPECTED_MEMBERS
         and all(type(v) is str and HEX.fullmatch(v) for v in PACKAGE_MEMBERS.values())
         and all(PACKAGE_MEMBERS[k] == v for k, v in FROZEN_SOURCES.items()),
         "CONTINUATION_SOURCE_INVENTORY_INVALID")


def load_package(path):
    package_contract()
    raw = read_plain(path, limit=MAX_PACKAGE)
    need(len(raw) == PACKAGE_BYTES and sha(raw) == PACKAGE_SHA256,
         "CONTINUATION_PACKAGE_HASH_MISMATCH")
    result = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        rows = archive.infolist()
        need(len(rows) == len(EXPECTED_MEMBERS) and {r.filename for r in rows} == EXPECTED_MEMBERS,
             "CONTINUATION_PACKAGE_INVENTORY_CHANGED")
        need(sum(r.file_size for r in rows) <= MAX_PACKAGE, "CONTINUATION_PACKAGE_EXPANSION_LIMIT")
        for row in rows:
            need(not row.is_dir() and not row.flag_bits & 1
                 and not stat.S_ISLNK(row.external_attr >> 16) and 0 < row.file_size <= MAX_FILE,
                 "CONTINUATION_PACKAGE_MEMBER_INVALID")
            data = archive.read(row)
            need(sha(data) == PACKAGE_MEMBERS[row.filename], "CONTINUATION_MEMBER_HASH_MISMATCH")
            if row.filename.endswith(".py"):
                compile(data, row.filename, "exec")
            result[row.filename] = data
    request = parse(result[REQUEST_NAME])
    need(sha(canonical(request)) == REQUEST_SHA256, "PURPOSE_REQUEST_BINDING_CHANGED")
    publication = parse(result[PUBLICATION_NAME])
    need(sha(canonical(publication) + b"\n") == PUBLICATION_SHA256, "PUBLICATION_PROOF_HASH_MISMATCH")
    return result, request, publication, raw


def utc_timestamp(value):
    need(type(value) is str and len(value) <= 40, "PUBLICATION_REJECTED")
    try:
        result = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        need(result.tzinfo is not None and result.utcoffset() == dt.timedelta(0),
             "PUBLICATION_REJECTED")
        return result.timestamp()
    except (ValueError, OverflowError):
        raise Blocked("PUBLICATION_REJECTED") from None


def validate_renewed_publication(value, *, expired_code="PUBLICATION_EXPIRED"):
    """Bind a fresh read-only observation to the unchanged original attestation."""
    need(type(value) is dict and set(value) == RENEWED_PUBLICATION_FIELDS
         and value["schema"] == RENEWED_PUBLICATION_SCHEMA and value["origin"] == ORIGIN
         and value["publication_sha256"] == ORIGINAL_PUBLICATION_SHA256
         and value["official_stdout_sha256"] == ORIGINAL_OFFICIAL_STDOUT_SHA256
         and value["owner_capability_verified"] is True, "PUBLICATION_REJECTED")
    original = value["publication"]
    need(type(original) is dict and set(original) == PUBLICATION_FIELDS,
         "PUBLICATION_REJECTED")
    original_raw = (json.dumps(original, sort_keys=True, separators=(",", ":"),
                              ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")
    need(sha(original_raw) == ORIGINAL_PUBLICATION_SHA256, "PUBLICATION_REJECTED")
    observed = value["revalidation"]
    need(type(observed) is dict and set(observed) == REVALIDATION_FIELDS,
         "PUBLICATION_REJECTED")
    expected = {"schema": REVALIDATION_SCHEMA,
        "original_publication_sha256": ORIGINAL_PUBLICATION_SHA256,
        "original_official_stdout_sha256": ORIGINAL_OFFICIAL_STDOUT_SHA256,
        "source_sha": MEZAN_SOURCE, "deployment_sha": MEZAN_DEPLOYMENT,
        "release_id": RELEASE_ID, "prepared_at": original["prepared_at"],
        "frontend_artifact_tree_sha256": FRONTEND_ARTIFACT_TREE_SHA256,
        "guard_source_sha256": GUARD_SOURCE_SHA256,
        "guard_inactive_before": True, "guard_inactive_after": True, "read_only": True,
        "configuration_changed": False, "publication_performed": False,
        "activation_performed": False, "ok": True}
    need(all(type(observed[k]) is type(v) and observed[k] == v for k, v in expected.items()),
         "PUBLICATION_REJECTED")
    counts = observed["frontend_checked_requests_per_round"]
    need(type(counts) is list and len(counts) == 3
         and all(type(count) is int and count == 772 for count in counts),
         "PUBLICATION_REJECTED")
    prepared = utc_timestamp(original["prepared_at"])
    old_verified = utc_timestamp(original["verified_at"])
    started = utc_timestamp(observed["started_at"])
    completed = utc_timestamp(observed["completed_at"])
    owner = utc_timestamp(value["owner_capability_observed_at"])
    need(prepared <= old_verified <= started <= completed <= owner
         and completed - started <= MAX_PUBLICATION_AGE, "PUBLICATION_REJECTED")
    boots = observed["boot_started_at_observations"]
    need(type(boots) is list and 1 <= len(boots) <= 3
         and all(type(boot) is str for boot in boots) and boots == sorted(set(boots))
         and all(prepared - 300 <= utc_timestamp(boot) <= completed + 300 for boot in boots),
         "PUBLICATION_REJECTED")
    now = time.time()
    need(0 <= now - completed <= MAX_PUBLICATION_AGE
         and 0 <= now - owner <= MAX_PUBLICATION_AGE, expired_code)
    return prepared


def validate_publication_freshness(value):
    """Reject an expired reviewed proof locally before consuming the one attempt."""
    need(type(value) is dict, "REVIEWED_PUBLICATION_TIME_INVALID")
    if value.get("schema") == RENEWED_PUBLICATION_SCHEMA:
        validate_renewed_publication(value, expired_code="REVIEWED_PUBLICATION_EXPIRED_OR_FUTURE")
        return
    need("schema" not in value or value["schema"] == PUBLICATION_SCHEMA,
         "REVIEWED_PUBLICATION_TIME_INVALID")
    timestamps = []
    for key in ("verified_at", "owner_capability_observed_at"):
        text = value.get(key)
        need(type(text) is str and len(text) <= 40, "REVIEWED_PUBLICATION_TIME_INVALID")
        try:
            stamp = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
            need(stamp.tzinfo is not None and stamp.utcoffset() == dt.timedelta(0),
                 "REVIEWED_PUBLICATION_TIME_INVALID")
            timestamps.append(stamp.timestamp())
        except (ValueError, OverflowError):
            raise Blocked("REVIEWED_PUBLICATION_TIME_INVALID") from None
    now = time.time()
    need(timestamps[0] <= timestamps[1]
         and all(0 <= now - stamp <= MAX_PUBLICATION_AGE for stamp in timestamps),
         "REVIEWED_PUBLICATION_EXPIRED_OR_FUTURE")


def validate_completed_purpose(raw, original_raw, transfer_raw, request):
    value = parse(raw)
    fields = {"schema", "source_sha", "original_record_sha256", "request_sha256", "phase",
              "started_at_unix", "activation_performed", "retry_permitted", "host_result", "fresh_diagnostic"}
    need(type(value) is dict and set(value) == fields
         and value["schema"] == "amasi267_purpose_owner_v1" and value["source_sha"] == SOURCE
         and value["original_record_sha256"] == sha(original_raw)
         and value["request_sha256"] == REQUEST_SHA256 and value["phase"] == "complete"
         and type(value["started_at_unix"]) is int
         and request["created_at_unix"] <= value["started_at_unix"]
             <= request["created_at_unix"] + request["expires_after_seconds"]
         and value["activation_performed"] is False and value["retry_permitted"] is False,
         "PURPOSE_ATTEMPT_NOT_EXACT_COMPLETE")
    need(sha(transfer_raw) == TRANSFER_SHA256, "PURPOSE_TRANSFER_HASH_MISMATCH")
    transfer = parse(transfer_raw)
    expected = {"schema": "amasi267_purpose_encrypted_transfer_v1", "source_sha": SOURCE,
                "request_sha256": REQUEST_SHA256, "recipient_sha256": request["recipient_sha256"],
                "nonce_hex": request["nonce_hex"], "ciphertext_base64": None}
    need(type(transfer) is dict and set(transfer) == set(expected)
         and all(transfer[k] == v for k, v in expected.items() if k != "ciphertext_base64"),
         "PURPOSE_TRANSFER_BINDING_CHANGED")
    cipher = transfer["ciphertext_base64"]
    need(type(cipher) is str and len(base64.b64decode(cipher, validate=True)) == 512,
         "PURPOSE_TRANSFER_CIPHERTEXT_INVALID")
    host = value["host_result"]
    wanted = {"schema": "amasi267_purpose_provisioning_v1", "source_sha": SOURCE, "ok": True,
        "activation_performed": False, "provider_called": False, "record_untouched": True,
        "old_credentials_preserved": True, "new_file_count": 4,
        "scope_names": ["product-commercial", "sales-handoff"], "provisioning_may_have_started": True,
        "retry_permitted": False, "reason_code": "PROVISIONED_TRANSFER_READY",
        "recipient_sha256": request["recipient_sha256"], "nonce_hex": request["nonce_hex"],
        "request_sha256": REQUEST_SHA256, "ciphertext_base64": cipher}
    need(type(host) is dict and set(host) == set(wanted)
         and all(type(host[k]) is type(v) and host[k] == v for k, v in wanted.items()),
         "PURPOSE_COMPLETION_HOST_PROOF_REJECTED")
    check = value["fresh_diagnostic"]
    need(type(check) is dict and set(check) == {"schema", "source_sha", "ok", "read_only",
         "activation_performed", "provider_called", "record_untouched", "checks", "credential_metadata"}
         and check["schema"] == "amasi267_prepare_diagnostic_v1" and check["source_sha"] == SOURCE
         and all(check[k] is True for k in ("ok", "read_only", "record_untouched"))
         and check["activation_performed"] is False and check["provider_called"] is False,
         "PURPOSE_DIAGNOSTIC_INCOMPLETE")
    rows = check["checks"]
    need(type(rows) is list and len(rows) == 14
         and {x.get("stage") for x in rows if type(x) is dict} == set(CHECK_STAGES)
         and all(type(x) is dict and set(x) == {"stage", "ok", "error_code", "exception_class"}
                 and x["ok"] is True and x["error_code"] is None and x["exception_class"] is None for x in rows),
         "PURPOSE_DIAGNOSTIC_INCOMPLETE")
    rows = check["credential_metadata"]
    need(type(rows) is list and len(rows) == 10
         and {x.get("name") for x in rows if type(x) is dict} == set(CREDENTIAL_NAMES)
         and all(type(x) is dict and set(x) == METADATA_FLAGS | {"name"}
                 and all(x[k] is True for k in METADATA_FLAGS) for x in rows),
         "PURPOSE_DIAGNOSTIC_INCOMPLETE")
    return value


class ImmutableInputs:
    """Owner records and small authenticated inputs are never rewritten."""
    def __init__(self, rows):
        self.rows = [(Path(path), raw) for path, raw in rows]

    def unchanged(self):
        for path, raw in self.rows:
            need(read_plain(path, limit=max(MAX_FILE, len(raw))) == raw,
                 "ORIGINAL_OR_REVIEWED_INPUT_CHANGED")


def load_inputs(folder):
    package_contract()
    require_present(folder / OWNER_NAME, "ORIGINAL_REVIEWED_OWNER_FILE_MISSING")
    owner_raw = read_plain(folder / OWNER_NAME)
    need(len(owner_raw) == OWNER_BYTES and sha(owner_raw) == OWNER_SHA256,
         "ORIGINAL_REVIEWED_OWNER_REQUIRED")
    owner = module_from(owner_raw, "original267_owner_continuation", folder / OWNER_NAME)
    need(owner.SOURCE == SOURCE, "ORIGINAL_OWNER_SOURCE_CHANGED")
    owner.program_contract()
    require_present(owner.WINDOWS_PARENT, "ORIGINAL_WINDOWS_SETUP_DIRECTORY_MISSING")
    owner.plain(owner.WINDOWS_PARENT, True)
    need(str(owner.WINDOWS_PARENT).replace("\\", "/").casefold() ==
         (os.environ.get("LOCALAPPDATA", "") + "/AMASI/OVH-Setup/chatwoot-migration").replace("\\", "/").casefold(),
         "APPROVED_WINDOWS_OWNER_REQUIRED")
    attempt_path = owner.WINDOWS_PARENT / ATTEMPT_NAME
    need(absent(attempt_path), "CONTINUATION_ATTEMPT_EXISTS_NO_RETRY")
    original_path = owner.WINDOWS_PARENT / ORIGINAL_NAME
    require_present(original_path, "ORIGINAL_FAILURE_RECORD_MISSING")
    original_raw = read_plain(original_path)
    require_present(folder / PACKAGE_NAME, "REVIEWED_CONTINUATION_PACKAGE_MISSING")
    sources, request, publication, package_raw = load_package(folder / PACKAGE_NAME)
    validate_publication_freshness(publication)
    frontier = module_from(sources["resume267_frontier_host.py"], "original267_frontier_validation",
                           "<resume267_frontier_host.py>")
    frontier.validate_owner_failure(original_raw)
    original_record = owner.parse(original_raw)
    purpose_path = owner.WINDOWS_PARENT / PURPOSE_ATTEMPT_NAME
    require_present(purpose_path, "COMPLETED_PURPOSE_ATTEMPT_MISSING")
    purpose_raw = read_plain(purpose_path)
    require_present(folder / TRANSFER_NAME, "EXISTING_ENCRYPTED_PURPOSE_TRANSFER_MISSING")
    transfer_raw = read_plain(folder / TRANSFER_NAME, limit=8192)
    validate_completed_purpose(purpose_raw, original_raw, transfer_raw, request)
    require_present(folder / owner.PACKAGE_NAME, "ORIGINAL_REVIEWED_PROGRAM_PACKAGE_MISSING")
    owner.inspect_program(folder / owner.PACKAGE_NAME)
    for name, digest in owner.PARENT_PINS.items():
        require_present(owner.WINDOWS_PARENT / name, "ORIGINAL_PARENT_HELPER_MISSING")
        owner.pinned_file(owner.WINDOWS_PARENT / name, digest)
    for name, digest in owner.WINDOWS_PINS.items():
        require_present(owner.OLD_WINDOWS / name, "ORIGINAL_WINDOWS_HELPER_MISSING")
        owner.pinned_file(owner.OLD_WINDOWS / name, digest)
    need(absent(owner.NEW_WINDOWS), "SUCCESSOR_WINDOWS_HELPERS_ALREADY_PRESENT")
    input_dir = folder / "AMASI-267-Verified-Inputs"
    require_present(input_dir, "VERIFIED_RELEASE_CACHE_MISSING")
    owner.plain(input_dir, True)
    manifest = input_dir / owner.MANIFEST_NAME
    require_present(manifest, "VERIFIED_RELEASE_MANIFEST_MISSING")
    owner.pinned_file(manifest, owner.MANIFEST_SHA256, owner.MANIFEST_BYTES)
    manifest_raw = read_plain(manifest)
    owner.validate_manifest(manifest_raw)
    require_present(input_dir / owner.BUNDLE_NAME, "VERIFIED_RELEASE_BUNDLE_MISSING")
    owner.inspect_release_zip(input_dir / owner.BUNDLE_NAME)
    powershell, ssh = owner.executable("powershell.exe"), owner.executable("ssh.exe")
    original_task = original_record["original_task"]
    current = owner.task_operation(powershell, "inspect")
    need(current == original_task and current["state"] == "Ready" and owner.task_enabled(current),
         "ORIGINAL_BACKUP_TASK_CHANGED_OR_BUSY")
    owner.exporter_action(current, owner.OLD_WINDOWS)
    immutable = ImmutableInputs([(original_path, original_raw), (purpose_path, purpose_raw),
        (folder / TRANSFER_NAME, transfer_raw), (folder / OWNER_NAME, owner_raw),
        (folder / PACKAGE_NAME, package_raw), (manifest, manifest_raw)])
    immutable.unchanged()
    return types.SimpleNamespace(owner=owner, powershell=powershell, ssh=ssh, folder=folder,
        original_raw=original_raw, original_task=original_task, original_record=original_record,
        purpose_raw=purpose_raw, transfer_raw=transfer_raw, sources=sources, request=request,
        publication=publication, immutable=immutable, attempt_path=attempt_path)


def checkpoint(context, record, *, initial=False):
    context.immutable.unchanged()
    context.owner.write_record(context.attempt_path, record, initial=initial)
    context.immutable.unchanged()


def progress(name):
    print("AMASI267_CONTINUE_" + name, flush=True)


HOST_CONTROL = r'''
import base64,contextlib,hashlib,io,json,os,sys,types
from pathlib import Path
sys.dont_write_bytecode=True
class Quiet:
 def write(self,value):return len(value)
 def flush(self):pass
def need(value):
 if not value:raise RuntimeError('CONTROL_AUTHENTICATION_REJECTED')
def load(name,raw):
 m=types.ModuleType('continuation267_'+name);m.__file__='<'+name+'>'
 exec(compile(raw,m.__file__,'exec'),m.__dict__);return m
out={'schema':'amasi267_continuation_host_control_v1','operation':OPERATION,
 'source_sha':SOURCE,'attempt_id':ATTEMPT_ID,'publication_sha256':PUBLICATION_SHA,
 'original_record_sha256':ORIGINAL_SHA,'ok':False,'reason_code':'HOST_CONTROL_REVIEW_REQUIRED',
 'proof':None,'admission':None,'controller_invoked':False,'controller_result':None,
 'controller_exit':None,'gate_completed':False,'activation_may_have_started':False}
try:
 with contextlib.redirect_stdout(Quiet()),contextlib.redirect_stderr(Quiet()):
  need(os.geteuid()==0 and hashlib.sha256(Path('/etc/machine-id').read_bytes().strip()).hexdigest()==HOST_PIN)
  sources={name:base64.b64decode(value,validate=True) for name,value in SOURCE_B64.items()}
  need(set(sources)==set(SOURCE_PINS))
  for name,raw in sources.items():need(hashlib.sha256(raw).hexdigest()==SOURCE_PINS[name])
  frontier=load('resume267_postpurpose_host.py',sources['resume267_postpurpose_host.py'])
  pair=load('pair267_live_host.py',sources['pair267_live_host.py'])
  diag=load('diagnose267_prepare_host.py',sources['diagnose267_prepare_host.py'])
  publication=json.loads(sources['mezan-publication-proof.json'])
  request=json.loads(sources['AMASI-267-Purpose-Public-Request.json'])
  provision=sources['provision267_purpose_host.py']
  if OPERATION=='begin':
   original=base64.b64decode(ORIGINAL_B64,validate=True)
   transfer=base64.b64decode(TRANSFER_B64,validate=True)
   need(hashlib.sha256(original).hexdigest()==ORIGINAL_SHA)
   admission,snapshot=frontier.admit(MEMBERS,sources['diagnose267_prepare_host.py'],
       sources['resume267_frontier_host.py'],provision,request,original,transfer)
   out['admission']=admission
   need(admission['ok'] is True and snapshot is not None)
   out['proof']=pair.begin(snapshot,publication,PUBLICATION_SHA,ORIGINAL_SHA,ATTEMPT_ID)
  elif OPERATION=='pair':
   out['proof']=pair.run_pairing(frontier,provision,publication,PUBLICATION_SHA,ORIGINAL_SHA,ATTEMPT_ID)
  elif OPERATION=='mounted':
   controller=diag.authenticate(MEMBERS)
   out['proof']=pair.verify_mounted(frontier,provision,controller,publication,PUBLICATION_SHA,ORIGINAL_SHA,ATTEMPT_ID)
  elif OPERATION=='activate':
   controller=diag.authenticate(MEMBERS)
   with pair.activation_gate(frontier,provision,controller,publication,PUBLICATION_SHA,ORIGINAL_SHA,ATTEMPT_ID):
    stream=io.StringIO();out['controller_invoked']=True;out['activation_may_have_started']=True
    with contextlib.redirect_stdout(stream):
     code=controller.main(['--stage','activate'])
    raw=stream.getvalue();need(0<len(raw)<=32768 and code in (0,1))
    value=json.loads(raw);need(type(value) is dict)
    out['controller_result']=value;out['controller_exit']=code
   out['gate_completed']=True
   out['ok']=out['controller_result'].get('ok') is True and out['controller_exit']==0
  else:need(False)
  if OPERATION!='activate':out['ok']=out['proof']['ok'] is True
  out['reason_code']='CONTROL_COMPLETE' if out['ok'] else 'HOST_OPERATION_REJECTED'
except BaseException:
 out['ok']=False
 if OPERATION=='activate':
  out['reason_code']='ACTIVATION_POST_GATE_REJECTED' if out['controller_invoked'] else 'ACTIVATION_GATE_REJECTED_BEFORE_CONTROLLER'
raw=json.dumps(out,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False)
if len(raw)>65536:
 out.update(ok=False,reason_code='CONTROL_OUTPUT_REJECTED',proof=None,admission=None,controller_result=None)
 raw=json.dumps(out,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False)
print(raw)
raise SystemExit(0 if out['ok'] else 1)
'''


def host_bootstrap(context, operation, attempt_id):
    need(operation in {"begin", "pair", "activate", "mounted"}
         and re.fullmatch(r"[0-9a-f]{32}", attempt_id), "CONTROL_OPERATION_INVALID")
    data = {"OPERATION": operation, "ATTEMPT_ID": attempt_id, "SOURCE": SOURCE,
        "PUBLICATION_SHA": PUBLICATION_SHA256, "ORIGINAL_SHA": sha(context.original_raw),
        "HOST_PIN": context.owner.HOST_PIN, "MEMBERS": context.owner.PACKAGE_MEMBERS,
        "SOURCE_PINS": PACKAGE_MEMBERS,
        "SOURCE_B64": {k: base64.b64encode(v).decode("ascii") for k, v in context.sources.items()},
        "ORIGINAL_B64": base64.b64encode(context.original_raw).decode("ascii") if operation == "begin" else "",
        "TRANSFER_B64": base64.b64encode(context.transfer_raw).decode("ascii") if operation == "begin" else ""}
    raw = ("\n".join(k + "=" + repr(v) for k, v in data.items()) + "\n" + HOST_CONTROL).encode("ascii")
    need(len(raw) <= 4 * MAX_PACKAGE, "CONTROL_BOOTSTRAP_TOO_LARGE")
    compile(raw, "<continuation267_control>", "exec")
    return raw


def validate_pair_receipt(value, operation, attempt_id, original_sha):
    fields = {"schema", "operation", "source_sha", "attempt_id", "publication_sha256",
        "original_record_sha256", "ok", "reason_code", "private_journal_bound", "journal_created",
        "mezan_network_called", "http_requests_attempted", "checks_passed", "purpose_pairing_verified",
        "purpose_credentials_unchanged", "loaded_credentials_verified", "business_writes_performed",
        "security_bookkeeping_may_have_occurred", "retry_permitted", "started_at_unix", "completed_at_unix"}
    need(type(value) is dict and set(value) == fields
         and value["schema"] == "amasi267_live_pair_operation_v1" and value["operation"] == operation
         and value["source_sha"] == SOURCE and value["attempt_id"] == attempt_id
         and value["publication_sha256"] == PUBLICATION_SHA256
         and value["original_record_sha256"] == original_sha, "PAIR_OPERATION_RECEIPT_INVALID")
    booleans = {"ok", "private_journal_bound", "journal_created", "mezan_network_called",
        "purpose_pairing_verified", "purpose_credentials_unchanged", "loaded_credentials_verified",
        "business_writes_performed", "security_bookkeeping_may_have_occurred", "retry_permitted"}
    need(all(type(value[k]) is bool for k in booleans)
         and value["business_writes_performed"] is False and value["retry_permitted"] is False
         and type(value["http_requests_attempted"]) is int and 0 <= value["http_requests_attempted"] <= 5
         and type(value["checks_passed"]) is int and 0 <= value["checks_passed"] <= 20
         and type(value["started_at_unix"]) is int and type(value["completed_at_unix"]) is int
         and 0 < value["started_at_unix"] <= value["completed_at_unix"]
         and type(value["reason_code"]) is str and re.fullmatch(r"[A-Z][A-Z0-9_]{1,100}", value["reason_code"]),
         "PAIR_OPERATION_RECEIPT_INVALID")
    if value["ok"]:
        reasons = {"begin": "JOURNAL_STARTED", "pair": "LIVE_PAIRS_VERIFIED", "mounted": "MOUNTED_PAIRS_VERIFIED"}
        need(value["reason_code"] == reasons[operation] and value["private_journal_bound"] is True
             and value["purpose_credentials_unchanged"] is True, "PAIR_SUCCESS_INCOMPLETE")
        if operation == "begin":
            need(value["journal_created"] is True and value["mezan_network_called"] is False
                 and value["http_requests_attempted"] == 0 and value["purpose_pairing_verified"] is False
                 and value["loaded_credentials_verified"] is False and value["checks_passed"] == 0
                 and value["security_bookkeeping_may_have_occurred"] is False, "PAIR_BEGIN_CONTRADICTION")
        elif operation == "pair":
            need(value["purpose_pairing_verified"] is True and value["mezan_network_called"] is True
                 and value["http_requests_attempted"] == 5 and value["checks_passed"] == 5
                 and value["journal_created"] is False and value["loaded_credentials_verified"] is False
                 and value["security_bookkeeping_may_have_occurred"] is True,
                 "PAIR_LIVE_PROOF_INCOMPLETE")
        else:
            need(value["purpose_pairing_verified"] is True and value["loaded_credentials_verified"] is True
                 and value["mezan_network_called"] is False and value["http_requests_attempted"] == 0
                 and value["checks_passed"] == 1 and value["journal_created"] is False
                 and value["security_bookkeeping_may_have_occurred"] is False,
                 "PAIR_MOUNTED_PROOF_INCOMPLETE")
    return value


def validate_admission(value, original_sha):
    fields = {"schema", "source_sha", "ok", "read_only", "activation_performed", "provider_called",
        "transfer_performed", "live_pair_verified", "original_record_untouched", "windows_record_checked",
        "credential_readiness_checked", "checks", "summary"}
    need(type(value) is dict and set(value) == fields
         and value["schema"] == "amasi267_postpurpose_admission_v1" and value["source_sha"] == SOURCE
         and value["read_only"] is True and value["original_record_untouched"] is True
         and all(value[k] is False for k in ("activation_performed", "provider_called", "transfer_performed", "live_pair_verified"))
         and all(type(value[k]) is bool for k in ("ok", "windows_record_checked", "credential_readiness_checked")),
         "HOST_ADMISSION_RECEIPT_INVALID")
    stages = ("frozen_dependencies", "original_owner_failure", "transfer_packet", "program_authentication",
        "existing_shared_locks", "expected_frontier_before", "completed_purpose_journal", "prior_runtime_before",
        "cached_artifacts", "accepted_worker_101", "accepted_prepare_diagnostic", "expected_frontier_after",
        "prior_runtime_after", "private_snapshot_unchanged", "stable_observation")
    rows = value["checks"]
    need(type(rows) is list and 1 <= len(rows) <= 16
         and all(type(row) is dict and set(row) == {"stage", "ok", "error_code"}
             and row["stage"] in (*stages, "admission_guard") and type(row["ok"]) is bool
             and ((row["ok"] is True and row["error_code"] is None) or
                  (row["ok"] is False and type(row["error_code"]) is str
                   and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{1,100}", row["error_code"]))) for row in rows),
         "HOST_ADMISSION_RECEIPT_INVALID")
    if value["ok"]:
        summary = value["summary"]
        expected = {"program_files_verified": 20, "worker_files_verified": 101,
            "prior_worker_files_verified": 90, "prior_source_sha": "51ddec9ea34dfd6de98c1a4e4007ec9753b0029c",
            "prior_runtime_sha256": "53ced3811f6d4f7132679783bd2acd69bef8a84bd0ffa60f57a8d7a1761ffef0",
            "original_owner_record_sha256": original_sha, "transfer_sha256": TRANSFER_SHA256,
            "stage_entries_verified": 6, "purpose_journal_files_verified": 4, "purpose_files_verified": 10,
            "prior_credentials_preserved": True, "completed_purpose_journal_verified": True,
            "accepted_diagnostic_checks": 14, "prior_services_stable": True, "prior_loaded_runtime_verified": True,
            "later_paths_absent": True, "cached_assets_verified": True, "activation_stages_called": False}
        need(value["windows_record_checked"] is True and value["credential_readiness_checked"] is True
             and tuple(row["stage"] for row in rows) == stages and all(row["ok"] for row in rows)
             and type(summary) is dict and set(summary) == set(expected) | {"local_read_commands"}
             and all(type(summary[k]) is type(v) and summary[k] == v for k, v in expected.items())
             and type(summary["local_read_commands"]) is int and 0 < summary["local_read_commands"] <= 600,
             "HOST_ADMISSION_SUCCESS_INCOMPLETE")
    else:
        need(value["summary"] is None and any(not row["ok"] for row in rows),
             "HOST_ADMISSION_FAILURE_CONTRADICTION")
    return value


def validate_control(context, value, operation, attempt_id):
    fields = {"schema", "operation", "source_sha", "attempt_id", "publication_sha256",
        "original_record_sha256", "ok", "reason_code", "proof", "admission", "controller_invoked",
        "controller_result", "controller_exit", "gate_completed", "activation_may_have_started"}
    need(type(value) is dict and set(value) == fields and value["schema"] == CONTROL_SCHEMA
         and value["operation"] == operation and value["source_sha"] == SOURCE
         and value["attempt_id"] == attempt_id and value["publication_sha256"] == PUBLICATION_SHA256
         and value["original_record_sha256"] == sha(context.original_raw)
         and all(type(value[k]) is bool for k in ("ok", "controller_invoked", "gate_completed", "activation_may_have_started"))
         and value["reason_code"] in {"HOST_CONTROL_REVIEW_REQUIRED", "CONTROL_COMPLETE", "HOST_OPERATION_REJECTED",
             "ACTIVATION_POST_GATE_REJECTED", "ACTIVATION_GATE_REJECTED_BEFORE_CONTROLLER", "CONTROL_OUTPUT_REJECTED"},
         "HOST_CONTROL_RECEIPT_INVALID")
    if operation == "activate":
        need(value["proof"] is None and value["admission"] is None
             and value["activation_may_have_started"] is value["controller_invoked"],
             "ACTIVATION_CONTROL_CONTRADICTION")
        if value["controller_result"] is not None:
            context.owner.validate_stage(value["controller_result"], "activate")
            need(value["controller_invoked"] is True and type(value["controller_exit"]) is int
                 and value["controller_exit"] in (0, 1)
                 and (value["controller_exit"] == 0) is value["controller_result"]["ok"],
                 "ACTIVATION_CONTROLLER_EXIT_MISMATCH")
        else:
            need(value["controller_exit"] is None and value["gate_completed"] is False and value["ok"] is False,
                 "ACTIVATION_CONTROL_CONTRADICTION")
        if value["ok"]:
            need(value["gate_completed"] is True and value["controller_result"]["ok"] is True,
                 "ACTIVATION_GATE_NOT_COMPLETED")
    else:
        need(value["controller_invoked"] is False and value["activation_may_have_started"] is False
             and value["controller_result"] is None and value["controller_exit"] is None
             and value["gate_completed"] is False, "NONACTIVATING_CONTROL_CONTRADICTION")
        if value["proof"] is not None:
            validate_pair_receipt(value["proof"], operation, attempt_id, sha(context.original_raw))
        if operation == "begin" and value["admission"] is not None:
            validate_admission(value["admission"], sha(context.original_raw))
        else:
            need(value["admission"] is None, "UNEXPECTED_ADMISSION_RECEIPT")
        if value["ok"]:
            need(value["proof"] is not None and value["proof"]["ok"] is True
                 and (operation != "begin" or value["admission"] is not None and value["admission"]["ok"] is True),
                 "HOST_CONTROL_SUCCESS_INCOMPLETE")
    need((value["reason_code"] == "CONTROL_COMPLETE") is value["ok"], "HOST_CONTROL_REASON_CONTRADICTION")
    return value


def remote_control(context, operation, attempt_id):
    context.immutable.unchanged()
    source = host_bootstrap(context, operation, attempt_id)
    try:
        response = subprocess.run(context.owner.ssh_args(context.ssh) + ["sudo -n /usr/bin/python3 -I -B -"],
            input=source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=3900 if operation == "activate" else 240, check=False)
    except (OSError, subprocess.SubprocessError):
        raise Blocked("HOST_CONTROL_CONNECTION_UNKNOWN_NO_RETRY") from None
    need(response.returncode in (0, 1) and 0 < len(response.stdout) <= MAX_CONTROL,
         "HOST_CONTROL_CONNECTION_UNKNOWN_NO_RETRY")
    value = validate_control(context, parse(response.stdout), operation, attempt_id)
    need((response.returncode == 0) is value["ok"], "HOST_CONTROL_EXIT_PROOF_MISMATCH")
    context.immutable.unchanged()
    return value


def execute_continuation(context):
    owner = context.owner
    record = None
    record_owned = False
    disabled = None
    allow_old_resume = False
    activation_requested = False
    activation_unknown = False
    attempt_id = uuid.uuid4().hex
    try:
        context.immutable.unchanged()
        need(absent(context.attempt_path), "CONTINUATION_ATTEMPT_EXISTS_NO_RETRY")
        validate_publication_freshness(context.publication)
        record = {"schema": SCHEMA, "source_sha": SOURCE,
            "supplement_package_sha256": PACKAGE_SHA256, "publication_sha256": PUBLICATION_SHA256,
            "original_record_sha256": sha(context.original_raw), "purpose_attempt_sha256": sha(context.purpose_raw),
            "transfer_sha256": TRANSFER_SHA256, "attempt_id": attempt_id,
            "started_at_unix": int(time.time()), "phase": "host_begin_requested",
            "activation_requested": False, "activation_performed": False, "retry_permitted": False}
        checkpoint(context, record, initial=True)
        record_owned = True
        progress("CACHED_RELEASE_VERIFIED")
        begin = remote_control(context, "begin", attempt_id)
        record["host_begin"] = begin
        checkpoint(context, record)
        need(begin["ok"], "HOST_ADMISSION_OR_JOURNAL_REJECTED")
        progress("HOST_FRONTIER_VERIFIED")
        for stage in ("prepare", "capture-prior-backup"):
            record["phase"] = stage + "_requested"
            checkpoint(context, record)
            progress(stage.upper().replace("-", "_") + "_RUNNING")
            result = owner.host_stage(context.ssh, stage)
            record[stage] = result
            checkpoint(context, record)
            need(result["ok"] and not result["activation_performed"], result["reason_code"])
            progress(stage.upper().replace("-", "_") + "_PASS")
        record["phase"] = "prior_offhost_export_requested"
        checkpoint(context, record)
        progress("PRIOR_BACKUP_EXPORT_RUNNING")
        record["prior_offhost_export"] = owner.export_backup(context.original_task["execute"],
            owner.OLD_WINDOWS, owner.WINDOWS_PINS, "chatwoot-active-v2-open-owner-test")
        checkpoint(context, record)
        progress("PRIOR_OFFHOST_BACKUP_VERIFIED")
        record["phase"] = "windows_bundle_requested"
        checkpoint(context, record)
        windows = owner.host_stage(context.ssh, "windows-bundle")
        record["windows_bundle"] = windows
        checkpoint(context, record)
        sources = owner.validate_windows_bundle(windows)
        record["phase"] = "preflight_requested"
        checkpoint(context, record)
        preflight = owner.host_stage(context.ssh, "preflight")
        record["preflight"] = preflight
        checkpoint(context, record)
        need(preflight["ok"] and not preflight["activation_performed"], preflight["reason_code"])
        need(owner.task_operation(context.powershell, "inspect") == context.original_task,
             "WINDOWS_TASK_CHANGED_DURING_PREFLIGHT")
        record["phase"] = "live_pairing_requested"
        checkpoint(context, record)
        progress("LIVE_PAIRING_RUNNING")
        pairing = remote_control(context, "pair", attempt_id)
        record["live_pairing"] = pairing
        checkpoint(context, record)
        need(pairing["ok"], "LIVE_PAIRED_PURPOSE_PROOF_REJECTED")
        need(owner.task_operation(context.powershell, "inspect") == context.original_task,
             "WINDOWS_TASK_CHANGED_DURING_PAIRING")
        progress("LIVE_PAIRING_VERIFIED")
        record["phase"] = "disable_windows_backup_requested"
        checkpoint(context, record)
        disabled = owner.task_operation(context.powershell, "disable", context.original_task)
        owner.task_equivalent(context.original_task, disabled)
        need(not owner.task_enabled(disabled) and disabled["state"] == "Disabled",
             "WINDOWS_BACKUP_TASK_NOT_DISABLED")
        allow_old_resume = True
        record["disabled_task"] = disabled
        record["phase"] = "activation_requested"
        record["activation_requested"] = True
        checkpoint(context, record)
        activation_requested = True
        allow_old_resume = False
        activation_unknown = True
        progress("AUTHORIZED_ACTIVATION_RUNNING")
        control = remote_control(context, "activate", attempt_id)
        record["activation_control"] = control
        if control["controller_invoked"] is False:
            activation_unknown = False
        checkpoint(context, record)
        activated = control.get("controller_result")
        if activated is not None:
            owner.validate_stage(activated, "activate")
            record["activate"] = activated
            record["activation_performed"] = activated["activation_performed"]
            activation_unknown = False
            allow_old_resume = control["gate_completed"] and activated["safe_to_resume_old_task"]
            checkpoint(context, record)
        need(control["ok"] and activated is not None,
             "ACTIVATION_GATE_OR_OUTCOME_REVIEW_REQUIRED")
        need(activated["ok"] and activated["activation_performed"]
             and activated.get("backup_capture_verified") is True,
             activated["reason_code"] if not activated["ok"] else "ACTIVE_NEW_BACKUP_REVIEW_REQUIRED")
        allow_old_resume = False
        record["phase"] = "mounted_pair_proof_requested"
        checkpoint(context, record)
        mounted = remote_control(context, "mounted", attempt_id)
        record["mounted_pair_proof"] = mounted
        checkpoint(context, record)
        need(mounted["ok"], "MOUNTED_PAIR_PROOF_REVIEW_REQUIRED")
        progress("LOADED_PURPOSE_PAIRS_VERIFIED")
        record["phase"] = "windows_helpers_install_requested"
        checkpoint(context, record)
        owner.install_windows_sources(sources, windows["windows_pins"])
        need(owner.task_operation(context.powershell, "inspect") == disabled,
             "WINDOWS_TASK_CHANGED_DURING_ACTIVATION")
        record["phase"] = "windows_task_switch_requested"
        checkpoint(context, record)
        changed = owner.task_operation(context.powershell, "switch", disabled)
        owner.task_equivalent(context.original_task, changed, actions=False)
        owner.exporter_action(changed, owner.NEW_WINDOWS)
        need(not owner.task_enabled(changed) and changed["state"] == "Disabled",
             "NEW_TASK_ENABLED_BEFORE_VERIFICATION")
        record["new_disabled_task"] = changed
        record["phase"] = "new_offhost_export_requested"
        checkpoint(context, record)
        need(activated.get("backup_scope") == "chatwoot-active-v2-267-owner-test",
             "NEW_BACKUP_SCOPE_CHANGED")
        progress("NEW_BACKUP_EXPORT_RUNNING")
        record["new_offhost_export"] = owner.export_backup(context.original_task["execute"],
            owner.NEW_WINDOWS, windows["windows_pins"], activated["backup_scope"])
        checkpoint(context, record)
        record["phase"] = "finalize_requested"
        checkpoint(context, record)
        finalized = owner.host_stage(context.ssh, "finalize")
        record["finalize"] = finalized
        checkpoint(context, record)
        proof = owner.final_proof(finalized)
        record["phase"] = "enable_new_windows_backup_requested"
        checkpoint(context, record)
        resumed = owner.task_operation(context.powershell, "enable", changed)
        owner.task_equivalent(context.original_task, resumed, actions=False)
        owner.exporter_action(resumed, owner.NEW_WINDOWS)
        need(owner.task_enabled(resumed) and resumed["state"] in {"Ready", "Running"},
             "NEW_WINDOWS_TASK_NOT_RESUMED")
        record["new_task"] = resumed
        record["phase"] = "complete"
        checkpoint(context, record)
        progress("ACTIVATION_AND_BACKUP_VERIFIED")
        return {"schema": SCHEMA, "source_sha": SOURCE, "ok": True,
            "activation_requested": True, "activation_performed": True,
            "original_record_untouched": True, "purpose_attempt_untouched": True,
            "mezan_live_pair_verified": True, "loaded_pairs_verified": True,
            "offhost_export_verified": True, "windows_backup_task_preserved": True,
            "retry_permitted": False, "handset_verified": False, **proof}
    except Exception as error:
        resumed_old = False
        if disabled is not None and allow_old_resume:
            try:
                context.immutable.unchanged()
                need(owner.task_operation(context.powershell, "inspect") == disabled,
                     "WINDOWS_TASK_CHANGED_DURING_FAILURE")
                resumed = owner.task_operation(context.powershell, "enable", disabled)
                owner.task_equivalent(context.original_task, resumed)
                owner.exporter_action(resumed, owner.OLD_WINDOWS)
                need(owner.task_enabled(resumed), "PRIOR_TASK_RESUME_FAILED")
                resumed_old = True
            except Exception:
                pass
        code = str(error)
        if type(error) not in (Blocked, owner.Blocked) or not re.fullmatch(r"[A-Z][A-Z0-9_]{1,120}", code):
            code = "CONTINUATION_REVIEW_REQUIRED"
        if record_owned:
            record.update(reason_code=code, prior_windows_task_resumed=resumed_old,
                          activation_outcome_unknown=activation_unknown)
            try:
                checkpoint(context, record)
            except Exception:
                pass
        return {"schema": SCHEMA, "source_sha": SOURCE, "ok": False,
            "activation_requested": activation_requested,
            "activation_performed": bool(record and record.get("activation_performed")),
            "activation_outcome_unknown": activation_unknown,
            "prior_windows_task_resumed": resumed_old, "retry_permitted": False,
            "reason_code": code}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--continue-reviewed-release", required=True, action="store_true")
    parser.parse_args(argv)
    try:
        need(os.name == "nt", "OWNER_WINDOWS_REQUIRED")
        sys.dont_write_bytecode = True
        context = load_inputs(Path(__file__).resolve().parent)
        report = execute_continuation(context)
    except Exception as error:
        code = str(error) if type(error) is Blocked and re.fullmatch(r"[A-Z][A-Z0-9_]{1,120}", str(error)) else "CONTINUATION_ADMISSION_REVIEW_REQUIRED"
        report = {"schema": SCHEMA, "source_sha": SOURCE, "ok": False,
            "activation_requested": False, "activation_performed": False,
            "retry_permitted": False, "reason_code": code}
    print(json.dumps(report, sort_keys=True))
    return 0 if report["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
