"""Read-only inspection of the exact stopped #267 backup and a 1 MiB sample.

No activation, capture, exporter invocation, acknowledgement, or file writes.
The original attempts and the encrypted archive remain untouched.
"""
import argparse
import datetime as dt
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import shlex
import stat
import struct
import subprocess
import sys
import threading
import time

SOURCE = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
PROFILE = "1ec5371a31adcc32b882a8fe50a6a44ed9be233ce4ae09c51a464a63d9d7c939"
SCHEMA = "amasi267_rubyopt_activation_owner_v1"
SAMPLE_BYTES = 1024 * 1024
MAX_JSON = 2 * 1024 * 1024
MAX_STDERR = 16384
HEX = re.compile(r"[0-9a-f]{64}\Z")
ID = re.compile(r"cw-v2open-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}\Z")

REMOTE_SOURCE = r'''
import datetime as dt
import hashlib,json,os,re,signal,stat,struct,sys,time
from pathlib import Path
HOST="90380c87951a938e344e3beb91e1dfba1ec8952e380ba282c97850deb9faa5bc"
HELPER=Path("/usr/local/lib/amasi-chatwoot-v2-open-51ddec9e/routine_backup_active.py")
HELPER_SHA="3c21be7da64c7182c08a2343a329e5695ef8dc841de28c4fc655bf17bc99f048"
SPOOL=Path("/var/lib/amasi-chatwoot-active-backup")
SOURCE="51ddec9ea34dfd6de98c1a4e4007ec9753b0029c"
IMAGE="sha256:76a79237a45f065d7e0cb6c686526b478fb7fe851310d9a404667534bd0d2fe5"
SCOPE="chatwoot-active-v2-open-owner-test"
SAMPLE=1024*1024
class Rejected(Exception):pass
def need(ok,code):
 if not ok:raise Rejected(code)
def sha(raw):return hashlib.sha256(raw).hexdigest()
def canonical(value):return json.dumps(value,sort_keys=True,separators=(",",":"),allow_nan=False).encode("ascii")
def parse(raw):
 def pairs(rows):
  value={}
  for k,v in rows:
   need(k not in value,"PROBE_DUPLICATE_JSON_KEY");value[k]=v
  return value
 value=json.loads(raw,object_pairs_hook=pairs,parse_constant=lambda _:(_ for _ in ()).throw(Rejected("PROBE_NONFINITE_JSON")))
 need(type(value) is dict,"PROBE_JSON_SHAPE_INVALID");return value
def identity(info):return (info.st_dev,info.st_ino,info.st_mode,info.st_nlink,info.st_uid,info.st_size,info.st_mtime_ns,info.st_ctime_ns)
def regular(path,limit,private=True):
 info=path.lstat()
 need(path.resolve(strict=True)==path and stat.S_ISREG(info.st_mode) and info.st_uid==0 and info.st_nlink==1
      and not info.st_mode&(0o077 if private else 0o022) and 0<info.st_size<=limit,"PROBE_PROTECTED_FILE_INVALID")
 return info
def read_json(path):
 before=regular(path,131072);raw=path.read_bytes()
 need(len(raw)==before.st_size and identity(regular(path,131072))==identity(before),"PROBE_RECORD_CHANGED")
 return parse(raw)
def validate_request(request):
 need(set(request)=={"operation","snapshot_id","cipher_bytes","cipher_sha256","nonce","identity_token"},"PROBE_REQUEST_INVALID")
 need(request["operation"] in ("inspect","sample") and type(request["snapshot_id"]) is str
      and re.fullmatch(r"cw-v2open-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}",request["snapshot_id"])
      and type(request["cipher_bytes"]) is int and 0<request["cipher_bytes"]<=3*1024**3
      and type(request["cipher_sha256"]) is str and re.fullmatch("[0-9a-f]{64}",request["cipher_sha256"])
      and type(request["nonce"]) is str and re.fullmatch("[0-9a-f]{32}",request["nonce"]),"PROBE_REQUEST_INVALID")
 need(request["identity_token"] is None if request["operation"]=="inspect" else
      type(request["identity_token"]) is str and re.fullmatch("[0-9a-f]{64}",request["identity_token"]),"PROBE_REQUEST_INVALID")
def observe(request):
 validate_request(request)
 need(os.geteuid()==0 and sha(Path("/etc/machine-id").read_bytes().strip())==HOST,"PROBE_HOST_IDENTITY_REJECTED")
 regular(HELPER,131072,False)
 need(sha(HELPER.read_bytes())==HELPER_SHA,"PROBE_HELPER_PIN_REJECTED")
 for parent in (HELPER.parent,HELPER.parent.parent,SPOOL):
  info=parent.lstat()
  need(parent.resolve(strict=True)==parent and stat.S_ISDIR(info.st_mode) and info.st_uid==0 and not info.st_mode&0o022,"PROBE_DIRECTORY_REJECTED")
 metadata=read_json(SPOOL/(request["snapshot_id"]+".json"))
 expected={"schema":1,"scope":SCOPE,"source_sha":SOURCE,"image_id":IMAGE,"machine_id_sha256":HOST,
           "snapshot_id":request["snapshot_id"],"cipher_bytes":request["cipher_bytes"],"cipher_sha256":request["cipher_sha256"]}
 need(all(type(metadata.get(k)) is type(v) and metadata[k]==v for k,v in expected.items()),"PROBE_CAPTURE_METADATA_MISMATCH")
 path=SPOOL/(request["snapshot_id"]+".tar.age");before=regular(path,3*1024**3)
 need(before.st_size==request["cipher_bytes"],"PROBE_CAPTURE_SIZE_MISMATCH")
 token=sha(canonical(identity(before)))
 if request["operation"]=="sample":need(token==request["identity_token"],"PROBE_CAPTURE_CHANGED_SINCE_INSPECT")
 started=time.monotonic();digest=hashlib.sha256();sample=b"";total=0
 with path.open("rb") as stream:
  need(identity(os.fstat(stream.fileno()))==identity(before),"PROBE_ARCHIVE_CHANGED")
  if request["operation"]=="inspect":
   for block in iter(lambda:stream.read(SAMPLE),b""):
    total+=len(block);need(total<=request["cipher_bytes"],"PROBE_ARCHIVE_CHANGED")
    if not sample:sample=block
    digest.update(block)
  else:sample=stream.read(min(SAMPLE,request["cipher_bytes"]))
  need(identity(os.fstat(stream.fileno()))==identity(before),"PROBE_ARCHIVE_CHANGED")
 need(identity(regular(path,3*1024**3))==identity(before),"PROBE_ARCHIVE_CHANGED")
 elapsed=round(time.monotonic()-started,4)
 need(len(sample)==min(SAMPLE,request["cipher_bytes"]),"PROBE_SAMPLE_SIZE_INVALID")
 base={"schema":"amasi267_backup_transport_host_v1","operation":request["operation"],"nonce":request["nonce"],
       "identity_token":token,"sample_bytes":len(sample),"sample_sha256":sha(sample)}
 if request["operation"]=="inspect":
  need(total==request["cipher_bytes"] and digest.hexdigest()==request["cipher_sha256"],"PROBE_CAPTURE_HASH_MISMATCH")
  completed=metadata.get("completed_at")
  need(type(completed) is str and len(completed)<=40,"PROBE_CAPTURE_TIME_INVALID")
  stamp=dt.datetime.fromisoformat(completed)
  need(stamp.tzinfo is not None and stamp.utcoffset() is not None,"PROBE_CAPTURE_TIME_INVALID")
  age=(dt.datetime.now(dt.timezone.utc)-stamp).total_seconds()
  latest=read_json(SPOOL/"metadata.latest.json")
  base.update(cipher_bytes=total,cipher_hash_matches=True,hash_read_seconds=elapsed,
      snapshot_completed_at_utc=stamp.astimezone(dt.timezone.utc).isoformat(),snapshot_age_seconds=age,
      within_controller_two_hour_age=(0<=age<=7200),matches_current_latest=(latest.get("snapshot_id")==request["snapshot_id"]
       and latest.get("cipher_sha256")==request["cipher_sha256"] and latest.get("cipher_bytes")==request["cipher_bytes"]))
  sys.stdout.buffer.write(canonical(base)+b"\n")
 else:
  header=canonical(base);need(len(header)<=4096,"PROBE_HEADER_LIMIT")
  sys.stdout.buffer.write(struct.pack("!I",len(header))+header+sample)
 sys.stdout.buffer.flush()
def main():
 signal.signal(signal.SIGALRM,lambda *_:(_ for _ in ()).throw(Rejected("PROBE_REMOTE_DEADLINE")))
 signal.alarm(25)
 try:
  raw=sys.stdin.buffer.read(4097);need(0<len(raw)<=4096,"PROBE_REQUEST_LIMIT")
  observe(parse(raw));return 0
 except Rejected as error:
  print("AMASI267_PROBE_ERROR:"+str(error),file=sys.stderr);return 2
 except Exception:
  print("AMASI267_PROBE_ERROR:PROBE_REMOTE_READ_FAILED",file=sys.stderr);return 2
 finally:signal.alarm(0)
if __name__=="__main__":raise SystemExit(main())
'''


class Blocked(Exception):
    pass


def need(ok, code):
    if not ok:
        raise Blocked(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def parse(raw):
    def pairs(rows):
        result = {}
        for key, value in rows:
            need(key not in result, "PROBE_DUPLICATE_JSON_KEY")
            result[key] = value
        return result
    value = json.loads(raw, object_pairs_hook=pairs,
        parse_constant=lambda _: (_ for _ in ()).throw(Blocked("PROBE_NONFINITE_JSON")))
    need(type(value) is dict, "PROBE_JSON_SHAPE_INVALID")
    return value


def identity(info, with_ctime=True):
    common = (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_nlink,
              info.st_mtime_ns, getattr(info, "st_file_attributes", 0))
    return common + (info.st_ctime_ns,) if with_ctime else common


def plain(path, directory=False):
    info = path.lstat()
    need(path.resolve(strict=True) == path and not getattr(info, "st_file_attributes", 0) & 1024
         and (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1),
         "PROBE_LOCAL_PATH_REJECTED")
    return info


def read_record(path):
    before = plain(path)
    need(0 < before.st_size <= MAX_JSON, "PROBE_LOCAL_RECORD_LIMIT")
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        raw = stream.read(MAX_JSON + 1)
        closed = os.fstat(stream.fileno())
    after = plain(path)
    need(len(raw) == before.st_size and identity(before) == identity(after)
         and identity(opened) == identity(closed) and identity(before, False) == identity(opened, False),
         "PROBE_LOCAL_RECORD_CHANGED")
    return raw


def executable(path):
    info = path.lstat()
    # Windows servicing can hardlink a legitimate installed system executable.
    need(path.resolve(strict=True) == path and stat.S_ISREG(info.st_mode) and info.st_nlink >= 1
         and not getattr(info, "st_file_attributes", 0) & 1024, "PROBE_SSH_EXECUTABLE_REJECTED")
    return path


def admit(directory):
    for parent in (directory, *directory.parents):
        plain(parent, True)
    raw = {name: read_record(directory / (name + ".json")) for name in ("begin", "state", "result")}
    rows = {name: parse(value) for name, value in raw.items()}
    begin, state, result = (rows[name] for name in ("begin", "state", "result"))
    need(all(row.get("schema") == SCHEMA and row.get("source_sha") == SOURCE for row in rows.values()),
         "PROBE_OWNER_IDENTITY_REJECTED")
    need(result.get("ok") is False and result.get("reason_code") == "OFFHOST_BACKUP_EXPORT_REVIEW_REQUIRED"
         and result.get("profile_sha256") == PROFILE and result.get("original_local_records_untouched") is True
         and state.get("phase") == "prior_offhost_export_requested" and "prior_offhost_export" not in state,
         "PROBE_STOPPED_FRONTIER_REJECTED")
    need(all(row.get(key) is False for row in (state, result) for key in
             ("activation_requested", "activation_performed", "activation_outcome_unknown", "retry_permitted")),
         "PROBE_OWNER_FLAGS_REJECTED")
    binding = begin.get("binding")
    need(type(binding) is dict and state.get("binding") == binding and type(binding.get("attempt_id")) is str
         and re.fullmatch(r"[0-9a-f]{32}", binding["attempt_id"])
         and begin.get("binding_sha256") == sha(canonical(binding)), "PROBE_BINDING_REJECTED")
    capture = state.get("capture-prior-backup")
    need(type(capture) is dict and capture.get("schema") == "amasi267_rubyopt_continuation_host_v1"
         and capture.get("operation") == "capture-prior-backup" and capture.get("source_sha") == SOURCE
         and capture.get("profile_sha256") == PROFILE and capture.get("attempt_id") == binding["attempt_id"]
         and capture.get("binding_sha256") == begin["binding_sha256"] and capture.get("ok") is True,
         "PROBE_CAPTURE_BINDING_REJECTED")
    record = capture.get("controller_result")
    need(type(record) is dict and record.get("backup_capture_verified") is True
         and type(record.get("snapshot_id")) is str and ID.fullmatch(record["snapshot_id"])
         and type(record.get("cipher_bytes")) is int and 0 < record["cipher_bytes"] <= 3 * 1024**3
         and type(record.get("cipher_sha256")) is str and HEX.fullmatch(record["cipher_sha256"]),
         "PROBE_CAPTURE_METADATA_REJECTED")
    return {key: record[key] for key in ("snapshot_id", "cipher_bytes", "cipher_sha256")}, raw


def stderr_category(raw):
    match = re.search(rb"AMASI267_PROBE_ERROR:([A-Z][A-Z0-9_]{1,100})(?:\r?\n|$)", raw)
    if match:
        return match.group(1).decode("ascii")
    lower = raw.lower()
    for token, code in ((b"permission denied", "SSH_AUTH_REJECTED"), (b"host key verification failed", "SSH_HOST_KEY_REJECTED"),
                        (b"connection timed out", "SSH_CONNECTION_TIMEOUT"), (b"connection reset", "SSH_CONNECTION_RESET"),
                        (b"broken pipe", "SSH_BROKEN_PIPE"), (b"could not resolve hostname", "SSH_NAME_RESOLUTION_FAILED"),
                        (b"connection refused", "SSH_CONNECTION_REFUSED")):
        if token in lower:
            return code
    return "STDERR_PRESENT_NOT_DISPLAYED" if raw else "NO_STDERR"


def exchange(argv, payload, limit, timeout=40, progress=None):
    """Bound both streams and wall time; terminate only this probe's child."""
    started = time.monotonic()
    process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
    shared = {"stdout": bytearray(), "stderr": bytearray(), "overflow": False, "read_error": False}
    complete = threading.Event()
    def read_pipe(key, bound):
        stream = getattr(process, key)
        try:
            while True:
                block = stream.read(min(65536, bound + 1 - len(shared[key])))
                if not block:
                    break
                shared[key].extend(block)
                if len(shared[key]) > bound:
                    shared["overflow"] = True
                    return
        except (OSError, ValueError):
            shared["read_error"] = True
        finally:
            try:
                stream.close()
            except OSError:
                shared["read_error"] = True
    def write_input():
        try:
            offset = 0
            while offset < len(payload):
                count = process.stdin.write(payload[offset:])
                if not count:
                    raise OSError("probe input pipe closed")
                offset += count
        except (OSError, ValueError):
            shared["read_error"] = True
        finally:
            try:
                process.stdin.close()
            except OSError:
                shared["read_error"] = True
    readers = [threading.Thread(target=read_pipe, args=("stdout", limit), daemon=True),
               threading.Thread(target=read_pipe, args=("stderr", MAX_STDERR), daemon=True),
               threading.Thread(target=write_input, daemon=True)]
    for thread in readers:
        thread.start()
    timed_out = False
    last_progress = started
    try:
        while process.poll() is None or any(thread.is_alive() for thread in readers):
            current = time.monotonic()
            if shared["overflow"]:
                break
            if current - started >= timeout:
                timed_out = True
                break
            if progress is not None and current - last_progress >= 10:
                progress(round(current - started, 1), len(shared["stdout"]))
                last_progress = current
            complete.wait(0.05)
    finally:
        if process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass
        for thread in readers:
            thread.join(timeout=1)
        # Each worker owns its pipe. Do not cross-thread close a Windows pipe
        # whose reader is still blocked by an inherited handle.
    incomplete_cleanup = process.poll() is None or any(thread.is_alive() for thread in readers)
    return {"stdout": bytes(shared["stdout"]), "stderr": bytes(shared["stderr"]), "exit_code": process.returncode,
            "timed_out": timed_out, "output_limit_exceeded": shared["overflow"], "read_error": shared["read_error"],
            "incomplete_cleanup": incomplete_cleanup,
            "seconds": round(time.monotonic() - started, 3)}


def public_exchange(value):
    return {"seconds": value["seconds"], "received_bytes": len(value["stdout"]), "ssh_exit_code": value["exit_code"],
            "local_deadline_reached": value["timed_out"], "output_limit_exceeded": value["output_limit_exceeded"],
            "pipe_error": value["read_error"], "incomplete_cleanup": value["incomplete_cleanup"],
            "stderr_category": stderr_category(value["stderr"])}


def exchange_ok(value):
    return value["exit_code"] == 0 and not any(value[key] for key in
        ("timed_out", "output_limit_exceeded", "read_error", "incomplete_cleanup"))


def validate_header(header, request):
    need(header.get("schema") == "amasi267_backup_transport_host_v1" and header.get("operation") == request["operation"]
         and header.get("nonce") == request["nonce"] and type(header.get("identity_token")) is str
         and HEX.fullmatch(header["identity_token"]) and type(header.get("sample_bytes")) is int
         and header["sample_bytes"] == min(SAMPLE_BYTES, request["cipher_bytes"])
         and type(header.get("sample_sha256")) is str and HEX.fullmatch(header["sample_sha256"]),
         "PROBE_HOST_REPLY_REJECTED")


def validate_inspection(value, request):
    validate_header(value, request)
    expected = {"schema", "operation", "nonce", "identity_token", "sample_bytes", "sample_sha256",
                "cipher_bytes", "cipher_hash_matches", "hash_read_seconds", "snapshot_completed_at_utc",
                "snapshot_age_seconds", "within_controller_two_hour_age", "matches_current_latest"}
    need(set(value) == expected and type(value["cipher_bytes"]) is int and value["cipher_bytes"] == request["cipher_bytes"]
         and value["cipher_hash_matches"] is True, "PROBE_HOST_REPLY_REJECTED")
    seconds, age = value["hash_read_seconds"], value["snapshot_age_seconds"]
    need(type(seconds) in (int, float) and math.isfinite(seconds) and 0 <= seconds <= 40
         and type(age) in (int, float) and math.isfinite(age) and -300 <= age <= 366 * 86400
         and type(value["matches_current_latest"]) is bool
         and value["within_controller_two_hour_age"] is (0 <= age <= 7200), "PROBE_HOST_REPLY_REJECTED")
    stamp = value["snapshot_completed_at_utc"]
    need(type(stamp) is str and len(stamp) <= 40
         and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?\+00:00", stamp),
         "PROBE_HOST_REPLY_REJECTED")
    try:
        need(dt.datetime.fromisoformat(stamp).utcoffset() == dt.timedelta(0), "PROBE_HOST_REPLY_REJECTED")
    except ValueError:
        raise Blocked("PROBE_HOST_REPLY_REJECTED") from None


def verify_sample(raw, request, inspected):
    need(len(raw) >= 4, "PROBE_SAMPLE_REPLY_REJECTED")
    size = struct.unpack("!I", raw[:4])[0]
    need(0 < size <= 4096 and len(raw) == 4 + size + inspected["sample_bytes"], "PROBE_SAMPLE_REPLY_REJECTED")
    header = parse(raw[4:4 + size])
    validate_header(header, request)
    need(header["identity_token"] == inspected["identity_token"] and header["sample_sha256"] == inspected["sample_sha256"]
         and sha(raw[4 + size:]) == inspected["sample_sha256"], "PROBE_SAMPLE_HASH_MISMATCH")
    return inspected["sample_bytes"]


def run_probe(directory, ssh, report):
    capture, originals = admit(directory)
    report["expected_cipher_bytes"] = capture["cipher_bytes"]
    command = [str(ssh), "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10",
               "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=2", "amasi-ovh",
               "sudo -n /usr/bin/python3 -I -B -c " + shlex.quote(REMOTE_SOURCE)]
    request = dict(capture, operation="inspect", nonce=secrets.token_hex(16), identity_token=None)
    def progress(seconds, count):
        print(json.dumps({"probe_wait_seconds": seconds, "received_bytes": count}), flush=True)
    print("AMASI267_BACKUP_REMOTE_HASH_CHECK_RUNNING", flush=True)
    first = exchange(command, canonical(request), 32768, progress=progress)
    report["remote_check_transport"] = public_exchange(first)
    need(exchange_ok(first), "PROBE_REMOTE_CHECK_NOT_COMPLETED")
    inspected = parse(first["stdout"])
    validate_inspection(inspected, request)
    fields = ("cipher_bytes", "cipher_hash_matches", "hash_read_seconds", "snapshot_completed_at_utc",
              "snapshot_age_seconds", "within_controller_two_hour_age", "matches_current_latest")
    report["remote_archive"] = {key: inspected[key] for key in fields}
    request.update(operation="sample", nonce=secrets.token_hex(16), identity_token=inspected["identity_token"])
    print("AMASI267_BACKUP_ONE_MIB_SAMPLE_RUNNING", flush=True)
    second = exchange(command, canonical(request), SAMPLE_BYTES + 4100, progress=progress)
    report["sample_transport"] = public_exchange(second)
    need(exchange_ok(second), "PROBE_SAMPLE_TRANSFER_NOT_COMPLETED")
    count = verify_sample(second["stdout"], request, inspected)
    report["sample_verified_bytes"] = count
    report["sample_hash_matches"] = True
    for name, original in originals.items():
        need(read_record(directory / (name + ".json")) == original, "PROBE_OWNER_RECORD_CHANGED")
    report["original_owner_records_unchanged"] = True
    report["ok"] = True
    report["reason_code"] = "BOUNDED_ARCHIVE_AND_SAMPLE_CHECK_PASSED"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inspect-backup-transport", action="store_true", required=True)
    parser.parse_args(argv)
    sys.dont_write_bytecode = True
    report = {"schema": "amasi267_backup_transport_observation_v1", "read_only": True, "ok": False,
              "activation_requested": False, "activation_performed": False, "exporter_invoked": False,
              "full_archive_transferred": False, "acknowledgement_written": False, "local_file_written": False,
              "sample_limit_bytes": SAMPLE_BYTES, "remote_deadline_seconds_each": 25, "local_wait_budget_seconds_each": 40,
              "original_owner_records_unchanged": None}
    try:
        need(os.name == "nt", "WINDOWS_OWNER_REQUIRED")
        directory = Path(os.environ["LOCALAPPDATA"]) / "AMASI/OVH-Setup/chatwoot-migration/rubyopt-267-e478f145-activate-v1"
        ssh = Path(os.environ["SystemRoot"]) / "System32/OpenSSH/ssh.exe"
        executable(ssh)
        run_probe(directory, ssh, report)
    except Blocked as error:
        report["reason_code"] = str(error)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        report["reason_code"] = "PROBE_LOCAL_OR_TRANSPORT_READ_FAILED"
    except KeyboardInterrupt:
        report["reason_code"] = "PROBE_INTERRUPTED"
    print(json.dumps(report, sort_keys=True), flush=True)
    return 0 if report["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
