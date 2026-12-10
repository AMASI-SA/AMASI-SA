#!/usr/bin/env python3
"""One reviewed recovery of the observed #267 pre-switch retention failure.

Preserves the failed continuation and original files, admits the prepared host
frontier, runs bounded archival, then uses the original activation sequence.
The final builder must bind the two-module archival package before execution.
"""
import argparse
import base64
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
import zipfile

SOURCE = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
SCHEMA = "amasi267_retention_recovery_owner_v1"
CONTROL_SCHEMA = "amasi267_retention_host_control_v1"
RENEWED_NAME = "Continue-AMASI-267-Renewed.py"
RENEWED_SHA256 = "2c84600154339fdc60496650b9a8d77be363abfdaef034d0c98107a7e6679d28"
RENEWED_BYTES = 49809
FAILED_SHA256 = "cdf5b8ab969fca4d680909861f58cc0124ba75998b08d05d735a021e3067d916"
PREPARED_SHA256 = "213a619d65029366f2bb051f248241d457dcd5c720727bffcec0c8756a67d7fd"
PUBLICATION_SHA256 = "6677af5091d663ea10f3d32e5b3c9cc5ce89ce5e75c1e235fbe9124ad3e003f1"
RECORD_NAME = "activation-267-e478f145-retention-recovery-v1.json"
PACKAGE_NAME = "AMASI-267-Retention-Recovery.zip"
PACKAGE_SHA256 = '3a4c33d18ca917ebe8ec97e78a895a6b8c6601816e9d70482e1fe9ca51a2bd1b'
PACKAGE_BYTES = 14241
PACKAGE_MEMBERS = {'retention267_archive_host.py': '928864e93fb5cf1cbdd91a7c690ece73cdddb1a37846e47dc369d68c88555fd2', 'retention267_archive_windows.py': '9026509c4bcf505bb975c57c72d4f9bc8b7868c5585e4fcb977755d0aaf0c185'}
WINDOWS_MODULE = "retention267_archive_windows.py"
HOST_MODULE = "retention267_archive_host.py"
MAX_PACKAGE = 4 * 1024**2
MAX_FILE = 2 * 1024**2
MAX_CONTROL = 256 * 1024
FAILED_FIELDS = frozenset({
    "schema", "source_sha", "supplement_package_sha256", "publication_sha256",
    "original_record_sha256", "purpose_attempt_sha256", "transfer_sha256",
    "attempt_id", "started_at_unix", "phase", "activation_requested",
    "activation_performed", "retry_permitted", "host_begin", "prepare",
    "capture-prior-backup", "reason_code", "prior_windows_task_resumed",
    "activation_outcome_unknown",
})


class Blocked(Exception):
    pass


def need(value, code):
    if not value:
        raise Blocked(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def read_plain(path, limit=MAX_FILE):
    path = Path(path)
    before = path.lstat()
    need(not path.is_symlink() and stat.S_ISREG(before.st_mode) and before.st_nlink == 1
         and not getattr(before, "st_file_attributes", 0) & 1024
         and 0 < before.st_size <= limit, "RECOVERY_INPUT_METADATA_REJECTED")
    raw = path.read_bytes()
    after = path.lstat()
    need((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
         == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
         and len(raw) == before.st_size, "RECOVERY_INPUT_CHANGED")
    return raw


def module_from(raw, name, path):
    value = types.ModuleType(name)
    value.__file__ = str(path)
    exec(compile(raw, str(path), "exec"), value.__dict__)
    return value


def absent(path):
    try:
        Path(path).lstat()
    except FileNotFoundError:
        return True
    return False


def package_contract():
    need(type(PACKAGE_SHA256) is str and re.fullmatch(r"[0-9a-f]{64}", PACKAGE_SHA256)
         and type(PACKAGE_BYTES) is int and 0 < PACKAGE_BYTES <= MAX_PACKAGE
         and type(PACKAGE_MEMBERS) is dict and set(PACKAGE_MEMBERS) == {WINDOWS_MODULE, HOST_MODULE}
         and all(type(pin) is str and re.fullmatch(r"[0-9a-f]{64}", pin)
                 for pin in PACKAGE_MEMBERS.values()), "REVIEWED_RETENTION_BUILD_REQUIRED")


def load_recovery_package(path):
    package_contract()
    raw = read_plain(path, MAX_PACKAGE)
    need(len(raw) == PACKAGE_BYTES and sha(raw) == PACKAGE_SHA256,
         "RECOVERY_PACKAGE_HASH_MISMATCH")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        rows = archive.infolist()
        need(len(rows) == 2 and {row.filename for row in rows} == set(PACKAGE_MEMBERS),
             "RECOVERY_PACKAGE_INVENTORY_REJECTED")
        sources = {}
        for row in rows:
            need(not row.is_dir() and not row.flag_bits & 1
                 and not stat.S_ISLNK(row.external_attr >> 16)
                 and 0 < row.file_size <= MAX_FILE, "RECOVERY_PACKAGE_MEMBER_REJECTED")
            data = archive.read(row)
            need(sha(data) == PACKAGE_MEMBERS[row.filename], "RECOVERY_PACKAGE_MEMBER_CHANGED")
            sources[row.filename] = data
    return sources, raw


def validate_failed_record(context, raw):
    r, owner = context.continuation, context.owner
    need(sha(raw) == FAILED_SHA256, "OBSERVED_STOPPED_RECORD_CHANGED")
    value = r.parse(raw)
    need(type(value) is dict and set(value) == FAILED_FIELDS, "STOPPED_RECORD_SHAPE_REJECTED")
    expected = {"schema": r.SCHEMA, "source_sha": SOURCE,
        "supplement_package_sha256": r.PACKAGE_SHA256,
        "publication_sha256": PUBLICATION_SHA256,
        "original_record_sha256": sha(context.original_raw),
        "purpose_attempt_sha256": sha(context.purpose_raw),
        "transfer_sha256": r.TRANSFER_SHA256,
        "phase": "capture-prior-backup_requested", "reason_code": "NO_SWITCH_STARTED"}
    need(all(type(value[k]) is type(v) and value[k] == v for k, v in expected.items())
         and all(value[k] is False for k in ("activation_requested", "activation_performed",
             "retry_permitted", "prior_windows_task_resumed", "activation_outcome_unknown")),
         "STOPPED_RECORD_FRONTIER_REJECTED")
    need(type(value["attempt_id"]) is str and re.fullmatch(r"[0-9a-f]{32}", value["attempt_id"])
         and type(value["started_at_unix"]) is int
         and 0 < value["started_at_unix"] <= time.time(), "STOPPED_RECORD_TIME_REJECTED")
    begin = r.validate_control(context, value["host_begin"], "begin", value["attempt_id"])
    need(begin["ok"] is True, "STOPPED_BEGIN_NOT_VERIFIED")
    prepare = owner.validate_stage(value["prepare"], "prepare")
    capture = owner.validate_stage(value["capture-prior-backup"], "capture-prior-backup")
    need(set(prepare) == {"schema", "stage", "ok", "source_sha", "image_id",
             "activation_performed", "safe_to_resume_old_task", "reason_code", "profile_sha256"}
         and prepare["ok"] is True and prepare["reason_code"] == "PREPARE_PASS"
         and prepare["image_id"] == owner.IMAGE and prepare["profile_sha256"] == PREPARED_SHA256
         and prepare["activation_performed"] is False and prepare["safe_to_resume_old_task"] is True,
         "STOPPED_PREPARE_RECEIPT_REJECTED")
    need(set(capture) == {"schema", "stage", "ok", "source_sha", "image_id",
             "activation_performed", "safe_to_resume_old_task", "reason_code", "failure_reason_code",
             "partial_state_retained"}
         and capture["ok"] is False and capture["reason_code"] == "NO_SWITCH_STARTED"
         and capture["image_id"] == owner.IMAGE
         and capture["failure_reason_code"] == "BACKUP_RETENTION_CAP_REACHED"
         and capture["activation_performed"] is False and capture["safe_to_resume_old_task"] is True
         and capture["partial_state_retained"] is False, "STOPPED_CAPTURE_RECEIPT_REJECTED")
    return value


def load_inputs(folder):
    package_contract()
    renewed_raw = read_plain(folder / RENEWED_NAME)
    need(len(renewed_raw) == RENEWED_BYTES and sha(renewed_raw) == RENEWED_SHA256,
         "EXACT_RENEWED_OWNER_REQUIRED")
    r = module_from(renewed_raw, "frozen267_renewed_owner", folder / RENEWED_NAME)
    r.package_contract()
    need(r.SOURCE == SOURCE and r.PUBLICATION_SHA256 == PUBLICATION_SHA256,
         "RENEWED_OWNER_BINDING_CHANGED")
    owner_raw = r.read_plain(folder / r.OWNER_NAME)
    need(len(owner_raw) == r.OWNER_BYTES and sha(owner_raw) == r.OWNER_SHA256,
         "ORIGINAL_REVIEWED_OWNER_REQUIRED")
    owner = r.module_from(owner_raw, "original267_recovery_owner", folder / r.OWNER_NAME)
    owner.program_contract()
    owner.plain(owner.WINDOWS_PARENT, True)
    need(str(owner.WINDOWS_PARENT).replace("\\", "/").casefold() ==
         (os.environ.get("LOCALAPPDATA", "") + "/AMASI/OVH-Setup/chatwoot-migration").replace("\\", "/").casefold(),
         "APPROVED_WINDOWS_OWNER_REQUIRED")
    attempt_path = owner.WINDOWS_PARENT / RECORD_NAME
    need(absent(attempt_path), "RECOVERY_ATTEMPT_EXISTS_NO_RETRY")
    failed_path = owner.WINDOWS_PARENT / r.ATTEMPT_NAME
    failed_raw = r.read_plain(failed_path)
    need(sha(failed_raw) == FAILED_SHA256, "OBSERVED_STOPPED_RECORD_CHANGED")
    original_path = owner.WINDOWS_PARENT / r.ORIGINAL_NAME
    original_raw = r.read_plain(original_path)
    sources, request, publication, package_raw = r.load_package(folder / r.PACKAGE_NAME)
    r.validate_publication_freshness(publication)
    frontier = r.module_from(sources["resume267_frontier_host.py"], "frozen267_recovery_frontier",
                             "<resume267_frontier_host.py>")
    frontier.validate_owner_failure(original_raw)
    original_record = owner.parse(original_raw)
    purpose_path = owner.WINDOWS_PARENT / r.PURPOSE_ATTEMPT_NAME
    purpose_raw = r.read_plain(purpose_path)
    transfer_raw = r.read_plain(folder / r.TRANSFER_NAME, limit=8192)
    r.validate_completed_purpose(purpose_raw, original_raw, transfer_raw, request)
    owner.inspect_program(folder / owner.PACKAGE_NAME)
    for name, digest in owner.PARENT_PINS.items():
        owner.pinned_file(owner.WINDOWS_PARENT / name, digest)
    for name, digest in owner.WINDOWS_PINS.items():
        owner.pinned_file(owner.OLD_WINDOWS / name, digest)
    need(absent(owner.NEW_WINDOWS), "SUCCESSOR_WINDOWS_HELPERS_ALREADY_PRESENT")
    input_dir = folder / "AMASI-267-Verified-Inputs"
    owner.plain(input_dir, True)
    manifest = input_dir / owner.MANIFEST_NAME
    owner.pinned_file(manifest, owner.MANIFEST_SHA256, owner.MANIFEST_BYTES)
    manifest_raw = r.read_plain(manifest)
    owner.validate_manifest(manifest_raw)
    owner.inspect_release_zip(input_dir / owner.BUNDLE_NAME)
    recovery_sources, recovery_package_raw = load_recovery_package(folder / PACKAGE_NAME)
    archival = module_from(recovery_sources[WINDOWS_MODULE], "reviewed267_retention_windows", "<" + WINDOWS_MODULE + ">")
    need(callable(getattr(archival, "archive_for_recovery", None)), "ARCHIVAL_ENTRYPOINT_REJECTED")
    powershell, ssh = owner.executable("powershell.exe"), owner.executable("ssh.exe")
    original_task = original_record["original_task"]
    current = owner.task_operation(powershell, "inspect")
    need(current == original_task and current["state"] == "Ready" and owner.task_enabled(current),
         "ORIGINAL_BACKUP_TASK_CHANGED_OR_BUSY")
    owner.exporter_action(current, owner.OLD_WINDOWS)
    immutable = r.ImmutableInputs([(original_path, original_raw), (purpose_path, purpose_raw),
        (failed_path, failed_raw), (folder / r.TRANSFER_NAME, transfer_raw),
        (folder / RENEWED_NAME, renewed_raw), (folder / r.OWNER_NAME, owner_raw),
        (folder / r.PACKAGE_NAME, package_raw), (folder / PACKAGE_NAME, recovery_package_raw),
        (manifest, manifest_raw)])
    immutable.unchanged()
    context = types.SimpleNamespace(owner=owner, continuation=r, archival=archival, recovery_blocked=Blocked,
        powershell=powershell, ssh=ssh, folder=folder, original_raw=original_raw,
        original_task=original_task, original_record=original_record, purpose_raw=purpose_raw,
        transfer_raw=transfer_raw, sources=sources, request=request, publication=publication,
        immutable=immutable, attempt_path=attempt_path, failed_raw=failed_raw,
        recovery_sources=recovery_sources)
    context.failed_record = validate_failed_record(context, failed_raw)
    context.binding = {"schema": "amasi267_retention_binding_v1", "source_sha": SOURCE,
        "failed_record_sha256": FAILED_SHA256, "prepared_profile_sha256": PREPARED_SHA256}
    context.remote_retention = lambda operation, payload: remote_retention(context, operation, payload)
    return context


HOST_CONTROL = r'''
import ast,base64,contextlib,fcntl,hashlib,json,os,re,stat,sys,types
from pathlib import Path
sys.dont_write_bytecode=True
class Quiet:
 def write(self,value):return len(value)
 def flush(self):pass
def need(value,code='RECOVERY_HOST_AUTHENTICATION_REJECTED'):
 if not value:raise RuntimeError(code)
def load(name,raw):
 value=types.ModuleType('retention267_'+name);value.__file__='<'+name+'>'
 exec(compile(raw,value.__file__,'exec'),value.__dict__);return value
def existing_lock(path):
 before=path.lstat();need(path.resolve(strict=True)==path and stat.S_ISREG(before.st_mode)
  and before.st_uid==0 and before.st_nlink==1 and stat.S_IMODE(before.st_mode)==0o600,
  'RECOVERY_SHARED_LOCK_REJECTED')
 fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
 try:
  after=os.fstat(fd);need((before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns)==
   (after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns),'RECOVERY_SHARED_LOCK_CHANGED')
  fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB);return fd
 except BaseException:os.close(fd);raise
out={'schema':'amasi267_retention_host_control_v1','operation':OPERATION,'source_sha':SOURCE,
 'binding':BINDING,'attempt_id':ATTEMPT_ID,'publication_sha256':PUBLICATION_SHA,
 'original_record_sha256':ORIGINAL_SHA,'ok':False,'reason_code':'RECOVERY_HOST_REVIEW_REQUIRED',
 'activation_performed':False,'activation_requested':False,'retry_permitted':False,'result':None}
fds=[];allowed={'RECOVERY_HOST_AUTHENTICATION_REJECTED','RECOVERY_SHARED_LOCK_REJECTED',
 'RECOVERY_SHARED_LOCK_CHANGED','PREPARED_PROFILE_CHANGED','EXISTING_SWITCH_INTENT_REVIEW_REQUIRED',
 'RECOVERY_OLD_SERVICES_NOT_READY','RECOVERY_HOST_RESULT_REJECTED'}
try:
 with contextlib.redirect_stdout(Quiet()),contextlib.redirect_stderr(Quiet()):
  need(os.geteuid()==0 and hashlib.sha256(Path('/etc/machine-id').read_bytes().strip()).hexdigest()==HOST_PIN)
  sources={name:base64.b64decode(value,validate=True) for name,value in SOURCE_B64.items()}
  need(set(sources)==set(SOURCE_PINS))
  for name,raw in sources.items():need(hashlib.sha256(raw).hexdigest()==SOURCE_PINS[name])
  archive_raw=base64.b64decode(ARCHIVE_B64,validate=True)
  need(hashlib.sha256(archive_raw).hexdigest()==ARCHIVE_SHA)
  for raw in [*sources.values(),archive_raw]:
   try:
    allowed.update(n.value for n in ast.walk(ast.parse(raw)) if isinstance(n,ast.Constant)
     and type(n.value) is str and re.fullmatch('[A-Z][A-Z0-9_]{1,100}',n.value))
   except SyntaxError:pass
  diag=load('diagnose267_prepare_host.py',sources['diagnose267_prepare_host.py'])
  controller=diag.authenticate(MEMBERS);controller.host_guard()
  for path in [controller.LOCK,Path('/run/lock/amasi-meta-catalog-267.lock')]:fds.append(existing_lock(path))
  need(not controller.path_present(controller.JOURNAL),'EXISTING_SWITCH_INTENT_REVIEW_REQUIRED')
  controller.old_profile();controller.verify_prepared()
  need(controller.sha(controller.read(controller.PROFILE/'inactive-manifest.json'))==BINDING['prepared_profile_sha256'],
   'PREPARED_PROFILE_CHANGED')
  need(controller.running(controller.INGRESS) and controller.running(controller.TIMER)
   and not controller.running(controller.BACKUP_UNIT),'RECOVERY_OLD_SERVICES_NOT_READY')
  frontier=load('resume267_postpurpose_host.py',sources['resume267_postpurpose_host.py'])
  pair=load('pair267_live_host.py',sources['pair267_live_host.py'])
  publication=json.loads(sources['mezan-publication-proof.json'])
  with pair.Journal(publication,PUBLICATION_SHA,ORIGINAL_SHA,ATTEMPT_ID,pair.BASE_FILES) as journal:
   snapshot=pair.rebound(frontier,sources['provision267_purpose_host.py'],journal)
   if OPERATION=='admit':
    need(PAYLOAD is None)
    result={'schema':'amasi267_prepared_retention_admission_v1','ok':True,
     'prepared_profile_verified':True,'old_profile_verified':True,'existing_pair_journal_verified':True,
     'source_credentials_unchanged':True,'activation_switch_absent':True,'activation_performed':False}
   else:
    archive=load('retention267_archive_host.py',archive_raw)
    if OPERATION=='plan':result=archive.plan(PAYLOAD,BINDING)
    elif OPERATION=='apply':result=archive.apply(PAYLOAD,BINDING)
    else:need(False)
   need(type(result) is dict and result.get('ok') is True,'RECOVERY_HOST_RESULT_REJECTED')
   snapshot.assert_unchanged();journal.current()
   out['result']=result;out['ok']=True;out['reason_code']='RECOVERY_HOST_COMPLETE'
except BaseException as error:
 code=str(error)
 out['reason_code']=code if code in allowed else 'RECOVERY_HOST_REVIEW_REQUIRED'
finally:
 for fd in reversed(fds):os.close(fd)
raw=json.dumps(out,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False)
if len(raw)>262144:
 out.update(ok=False,reason_code='RECOVERY_HOST_OUTPUT_REJECTED',result=None)
 raw=json.dumps(out,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False)
print(raw)
raise SystemExit(0 if out['ok'] else 1)
'''


def host_bootstrap(context, operation, payload):
    need(operation in {"admit", "plan", "apply"}, "RETENTION_OPERATION_REJECTED")
    r = context.continuation
    data = {"OPERATION": operation, "PAYLOAD": payload, "SOURCE": SOURCE,
        "BINDING": context.binding, "ATTEMPT_ID": context.failed_record["attempt_id"],
        "PUBLICATION_SHA": PUBLICATION_SHA256, "ORIGINAL_SHA": sha(context.original_raw),
        "HOST_PIN": context.owner.HOST_PIN, "MEMBERS": context.owner.PACKAGE_MEMBERS,
        "SOURCE_PINS": r.PACKAGE_MEMBERS,
        "SOURCE_B64": {k: base64.b64encode(v).decode("ascii") for k, v in context.sources.items()},
        "ARCHIVE_SHA": PACKAGE_MEMBERS[HOST_MODULE],
        "ARCHIVE_B64": base64.b64encode(context.recovery_sources[HOST_MODULE]).decode("ascii")}
    raw = ("\n".join(key + "=" + repr(value) for key, value in data.items()) + "\n" + HOST_CONTROL).encode("ascii")
    need(len(raw) <= 8 * MAX_PACKAGE, "RECOVERY_HOST_BOOTSTRAP_LIMIT")
    compile(raw, "<reviewed267_retention_control>", "exec")
    return raw


def validate_host_control(context, value, operation):
    fields = {"schema", "operation", "source_sha", "binding", "attempt_id", "publication_sha256",
        "original_record_sha256", "ok", "reason_code", "activation_performed", "activation_requested",
        "retry_permitted", "result"}
    need(type(value) is dict and set(value) == fields and value["schema"] == CONTROL_SCHEMA
         and value["operation"] == operation and value["source_sha"] == SOURCE
         and value["binding"] == context.binding and value["attempt_id"] == context.failed_record["attempt_id"]
         and value["publication_sha256"] == PUBLICATION_SHA256
         and value["original_record_sha256"] == sha(context.original_raw)
         and type(value["ok"]) is bool and value["activation_performed"] is False
         and value["activation_requested"] is False and value["retry_permitted"] is False
         and type(value["reason_code"]) is str and re.fullmatch(r"[A-Z][A-Z0-9_]{1,100}", value["reason_code"])
         and (value["reason_code"] == "RECOVERY_HOST_COMPLETE") is value["ok"],
         "RECOVERY_HOST_RECEIPT_REJECTED")
    if value["ok"]:
        need(type(value["result"]) is dict, "RECOVERY_HOST_RESULT_REJECTED")
        if operation == "admit":
            expected = {"schema": "amasi267_prepared_retention_admission_v1", "ok": True,
                "prepared_profile_verified": True, "old_profile_verified": True,
                "existing_pair_journal_verified": True, "source_credentials_unchanged": True,
                "activation_switch_absent": True, "activation_performed": False}
            need(value["result"] == expected and all(type(value["result"][k]) is type(v) for k, v in expected.items()),
                 "RECOVERY_ADMISSION_INCOMPLETE")
    else:
        need(value["result"] is None, "RECOVERY_FAILURE_RESULT_REJECTED")
    return value


def remote_retention(context, operation, payload):
    context.immutable.unchanged()
    context.continuation.validate_publication_freshness(context.publication)
    source = host_bootstrap(context, operation, payload)
    try:
        response = subprocess.run(context.owner.ssh_args(context.ssh) + ["sudo -n /usr/bin/python3 -I -B -"],
            input=source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=1800, check=False)
    except (OSError, subprocess.SubprocessError):
        raise Blocked("RETENTION_TRANSPORT_UNKNOWN_NO_RETRY") from None
    need(response.returncode in (0, 1) and 0 < len(response.stdout) <= MAX_CONTROL,
         "RETENTION_TRANSPORT_UNKNOWN_NO_RETRY")
    value = validate_host_control(context, context.continuation.parse(response.stdout), operation)
    need((response.returncode == 0) is value["ok"], "RETENTION_HOST_EXIT_MISMATCH")
    context.immutable.unchanged()
    need(value["ok"], value["reason_code"])
    return value["result"]


def checkpoint(context, record, *, initial=False):
    context.immutable.unchanged()
    context.owner.write_record(context.attempt_path, record, initial=initial)
    context.immutable.unchanged()


def progress(name):
    print("AMASI267_RECOVERY_" + name, flush=True)


def execute_recovery(context):
    owner, r = context.owner, context.continuation
    record = None
    record_owned = False
    disabled = None
    allow_old_resume = False
    activation_requested = False
    activation_unknown = False
    attempt_id = context.failed_record["attempt_id"]
    try:
        context.immutable.unchanged()
        need(absent(context.attempt_path), "RECOVERY_ATTEMPT_EXISTS_NO_RETRY")
        r.validate_publication_freshness(context.publication)
        validate_failed_record(context, context.failed_raw)
        record = {"schema": SCHEMA, "source_sha": SOURCE,
            "recovery_package_sha256": PACKAGE_SHA256,
            "publication_sha256": PUBLICATION_SHA256,
            "original_record_sha256": sha(context.original_raw),
            "failed_record_sha256": sha(context.failed_raw),
            "purpose_attempt_sha256": sha(context.purpose_raw),
            "transfer_sha256": r.TRANSFER_SHA256, "attempt_id": attempt_id,
            "started_at_unix": int(time.time()), "phase": "prepared_frontier_admission_requested",
            "activation_requested": False, "activation_performed": False,
            "activation_outcome_unknown": False, "retry_permitted": False}
        checkpoint(context, record, initial=True)
        record_owned = True
        progress("PREPARED_FRONTIER_READING")
        admitted = context.remote_retention("admit", None)
        record["prepared_frontier_admission"] = admitted
        checkpoint(context, record)
        need(admitted.get("ok") is True, "PREPARED_FRONTIER_ADMISSION_REJECTED")
        progress("PREPARED_FRONTIER_VERIFIED")
        record["phase"] = "retention_archival_requested"
        checkpoint(context, record)
        archived = context.archival.archive_for_recovery(context, record,
            lambda current: checkpoint(context, current))
        record["retention_receipt"] = archived
        checkpoint(context, record)
        need(type(archived) is dict and archived.get("schema") == "amasi267_retention_windows_receipt_v1"
             and archived.get("ok") is True and archived.get("retention_completed") is True
             and archived.get("original_task_restored") is True
             and archived.get("activation_performed") is False
             and archived.get("host_archive_outcome_unknown") is False
             and archived.get("local_archive_outcome_unknown") is False
             and archived.get("retry_permitted") is False, "RETENTION_COMPLETION_REJECTED")
        context.immutable.unchanged()
        r.validate_publication_freshness(context.publication)
        current = owner.task_operation(context.powershell, "inspect")
        need(current == context.original_task and current["state"] == "Ready"
             and owner.task_enabled(current), "ORIGINAL_TASK_NOT_RESTORED_AFTER_ARCHIVAL")
        owner.exporter_action(current, owner.OLD_WINDOWS)
        progress("RETENTION_AND_ORIGINAL_TASK_VERIFIED")
        record["phase"] = "capture-prior-backup_requested"
        checkpoint(context, record)
        progress("CAPTURE_PRIOR_BACKUP_RUNNING")
        capture = owner.host_stage(context.ssh, "capture-prior-backup")
        record["capture-prior-backup"] = capture
        checkpoint(context, record)
        need(capture["ok"] and not capture["activation_performed"], capture["reason_code"])
        progress("CAPTURE_PRIOR_BACKUP_PASS")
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
        pairing = r.remote_control(context, "pair", attempt_id)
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
        control = r.remote_control(context, "activate", attempt_id)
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
        mounted = r.remote_control(context, "mounted", attempt_id)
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
            "original_record_untouched": True, "purpose_attempt_untouched": True, "stopped_continuation_untouched": True,
            "retention_completed": True, "original_task_restored": True,
            "host_archive_outcome_unknown": False, "local_archive_outcome_unknown": False,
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
        if type(error) not in (Blocked, owner.Blocked, r.Blocked, getattr(context.archival, "Blocked", None), getattr(context.archival, "ArchiveRejected", None)) or not re.fullmatch(r"[A-Z][A-Z0-9_]{1,120}", code):
            code = "RECOVERY_REVIEW_REQUIRED"
        if record_owned:
            record.update(reason_code=code, prior_windows_task_resumed=resumed_old,
                          activation_outcome_unknown=activation_unknown)
            try:
                checkpoint(context, record)
            except Exception:
                pass
        retention = record.get("retention_receipt", {}) if type(record) is dict else {}
        if type(retention) is not dict:
            retention = {}
        return {"schema": SCHEMA, "source_sha": SOURCE, "ok": False,
            "activation_requested": activation_requested,
            "activation_performed": bool(record and record.get("activation_performed")),
            "activation_outcome_unknown": activation_unknown,
            "retention_completed": retention.get("retention_completed") is True,
            "original_task_restored": retention.get("original_task_restored") is True,
            "host_archive_outcome_unknown": retention.get("host_archive_outcome_unknown") is True
                or bool(record and record.get("host_archive_outcome_unknown") is True),
            "local_archive_outcome_unknown": retention.get("local_archive_outcome_unknown") is True
                or bool(record and record.get("local_archive_outcome_unknown") is True),
            "prior_windows_task_resumed": resumed_old, "retry_permitted": False,
            "reason_code": code}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recover-reviewed-release", required=True, action="store_true")
    parser.parse_args(argv)
    try:
        need(os.name == "nt", "OWNER_WINDOWS_REQUIRED")
        sys.dont_write_bytecode = True
        context = load_inputs(Path(__file__).resolve().parent)
        report = execute_recovery(context)
    except Exception as error:
        code = str(error) if type(error) is Blocked and re.fullmatch(r"[A-Z][A-Z0-9_]{1,120}", str(error)) else "RECOVERY_ADMISSION_REVIEW_REQUIRED"
        report = {"schema": SCHEMA, "source_sha": SOURCE, "ok": False,
            "activation_requested": False, "activation_performed": False,
            "activation_outcome_unknown": False, "retention_completed": False,
            "original_task_restored": False, "host_archive_outcome_unknown": False,
            "local_archive_outcome_unknown": False, "retry_permitted": False, "reason_code": code}
    print(json.dumps(report, sort_keys=True))
    return 0 if report["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
