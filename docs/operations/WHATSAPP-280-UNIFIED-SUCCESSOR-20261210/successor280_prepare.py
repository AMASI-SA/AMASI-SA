"""Private, non-activating preparation using the accepted #280 profile API.

No default release, predecessor, cutover, bank or approval exists. Release-only
verification is separate in successor280_contract. prepare() needs already
reviewed closure/offhost records and a fresh actual predecessor observation.
It does not produce a runnable host publisher or execute the old #267 owner.
"""
import base64
import copy
from dataclasses import dataclass
import json
from pathlib import Path
import subprocess
import sys

from successor280_contract import (Rejected, ReleaseInputs, canonical, digest, need,
    parse, verify_closed_frontier, verify_h0, verify_release_inputs)


SCHEMA = "amasi_ovh_unified_prepared_profile_v1"

# Only this fixed program runs. -I -B excludes the caller's cwd/PYTHONPATH and
# bytecode writes. All project imports must resolve inside the receipt's worker
# inventory. The top-level accepted updater is not used as a host CLI.
PROFILE_PROGRAM = r'''
import base64, hashlib, json, pathlib, sys
try:
    value=json.loads(sys.stdin.buffer.read(2*1024*1024))
    worker=pathlib.Path(value['worker']).resolve(strict=True)
    sys.path.insert(0,str(worker))
    from deploy.persistent import unified_release_profile as profile
    from ai.agentbot_runtime import Config
    args=value['args']
    prior=base64.b64decode(value['prior'],validate=True)
    if value['operation']=='plan':
        raw,proof=profile.plan(prior,**args)
    elif value['operation']=='verify':
        raw=base64.b64decode(value['runtime'],validate=True)
        proof=value['proof']
        profile.verify(prior,raw,proof,**args)
    else:
        raise ValueError('operation')
    config=Config.parse(raw)
    choices={key:getattr(config,flag) for key,flag in (
        ('cards','v2_next_cards_enabled'),('csat','v2_next_csat_enabled'),
        ('meta_cards','v2_native_cards_enabled'),('native_cart','v2_native_cart_enabled'))}
    for name,module in list(sys.modules.items()):
        if name=='ai' or name.startswith(('ai.','intelligence_lab','deploy.persistent')):
            filename=getattr(module,'__file__',None)
            if filename is None:
                continue
            path=pathlib.Path(filename).resolve(strict=True)
            relative=path.relative_to(worker).as_posix()
            if hashlib.sha256(path.read_bytes()).hexdigest()!=value['runtime_files'][relative]:
                raise ValueError('source')
    print(json.dumps({'ok':True,'runtime':base64.b64encode(raw).decode('ascii'),
        'proof':proof,'choices':choices},ensure_ascii=False,allow_nan=False))
except BaseException:
    print('{"ok":false}')
    sys.exit(3)
'''


def _encode(raw):
    return base64.b64encode(raw).decode("ascii")


def _decode(value):
    try:
        need(type(value) is str and len(value) <= 2 * 1024 * 1024, "private_record_invalid")
        return base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        raise Rejected("private_record_invalid") from None


def _refresh(release):
    need(type(release) is ReleaseInputs, "verified_release_inputs_required")
    current = verify_release_inputs(release.bundle, **release.identity)
    need(canonical(current.receipt) == canonical(release.receipt), "accepted_release_changed")
    return current


def _profile(release, operation, prior, args, *, runtime=None, proof=None):
    value = {"worker": str(release.bundle / "worker"), "runtime_files": release.receipt["runtime_files"],
        "operation": operation, "prior": _encode(prior), "args": args}
    if operation == "verify":
        value.update(runtime=_encode(runtime), proof=proof)
    raw = canonical(value)
    need(len(raw) < 2 * 1024 * 1024, "profile_input_too_large")
    try:
        result = subprocess.run([sys.executable, "-I", "-B", "-c", PROFILE_PROGRAM],
            input=raw, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=45, check=False)
        need(result.returncode == 0 and 0 < len(result.stdout) <= 2 * 1024 * 1024,
             "accepted_profile_rejected")
        value = json.loads(result.stdout)
        need(type(value) is dict and set(value) == {"ok", "runtime", "proof", "choices"}
             and value["ok"] is True and type(value["proof"]) is dict
             and type(value["choices"]) is dict and set(value["choices"]) ==
                 {"cards", "csat", "meta_cards", "native_cart"}
             and all(v is True for v in value["choices"].values()), "complete_native_selection_required")
        return _decode(value["runtime"]), value["proof"], value["choices"]
    except Rejected:
        raise
    except Exception:
        raise Rejected("accepted_profile_rejected") from None


@dataclass(frozen=True)
class PreparedSuccessor:
    private_raw: bytes

    @property
    def private_sha256(self):
        return digest(self.private_raw)

    @property
    def record(self):
        return parse(self.private_raw, self.private_sha256, limit=2 * 1024 * 1024)

    @property
    def candidate(self):
        return self.record["candidate"]

    @property
    def runtime(self):
        return _decode(self.record["runtime"])

    @property
    def prior_runtime(self):
        return _decode(self.record["prior_runtime"])

    @property
    def native_choices(self):
        return self.record["native_choices"]

    def public(self):
        value = self.record
        return {"schema": "amasi_ovh_unified_preparation_summary_v1",
            "state": "OFFLINE_PROFILE_PREPARED_ONLY", **value["candidate"],
            "prior_runtime_sha256": value["predecessor"]["runtime_sha256"],
            "private_plan_sha256": self.private_sha256, "h0_sha256": value["records"]["h0"]["sha256"],
            "frontier_review_sha256": value["records"]["review"]["sha256"],
            "admitted_at": value["admitted_at"], "cutover_epoch": value["cutover_epoch"],
            "native_plan_prepared": False, "host_hooks_bound": False,
            "ready_for_activation": False, "activation_performed": False}


def _time(clock):
    try:
        value = clock()
    except Exception:
        raise Rejected("current_clock_required") from None
    need(type(value) is int and value > 0, "current_clock_required")
    return value


def _record(raw, expected):
    parse(raw, expected)
    return {"raw": _encode(raw), "sha256": expected}


def _unpack(records, name):
    row = records[name]
    need(type(row) is dict and set(row) == {"raw", "sha256"}, "private_record_invalid")
    raw = _decode(row["raw"])
    parse(raw, row["sha256"])
    return raw


def prepare(release, *, prior_runtime, h0_raw, expected_h0_sha256,
            predecessor_raw, expected_predecessor_sha256,
            review_raw, expected_review_sha256, owner_result_raw, failure_readout_raw,
            current_operation_raw, metadata_raw, ack_raw, selection, customer_media_policy,
            expected_bank_sha256, cutover_epoch, clock, bank_payload=None):
    """Prepare one supplied future T; never infer, renew or retime an old T.

    clock must return the current integer Unix time of the eventual controller.
    Synthetic clocks/records belong only in tests, not publication packets.
    """
    release = _refresh(release)
    now = _time(clock)
    need(type(cutover_epoch) is int and 0 < cutover_epoch - now <= 600,
         "one_current_prospective_cutover_required")
    h0 = verify_h0(h0_raw, expected_h0_sha256, predecessor_raw=predecessor_raw,
        expected_predecessor_sha256=expected_predecessor_sha256, prior_runtime=prior_runtime,
        api=release.api, now_epoch=now)
    need(h0["source_sha"] != release.identity["source_sha"], "distinct_successor_required")
    review = verify_closed_frontier(review_raw=review_raw, expected_review_sha256=expected_review_sha256,
        owner_result_raw=owner_result_raw, failure_readout_raw=failure_readout_raw,
        current_operation_raw=current_operation_raw,
        predecessor_sha256=expected_predecessor_sha256, metadata_raw=metadata_raw, ack_raw=ack_raw,
        predecessor=h0, now_epoch=now)
    args = {"expected_prior_sha256": h0["runtime_sha256"], "previous_source_sha": h0["source_sha"],
        "candidate_source_sha": release.identity["source_sha"], "receipt_sha256": release.identity["receipt_sha256"],
        "image_id": release.identity["image_id"], "selection": copy.deepcopy(selection),
        "customer_media_policy": copy.deepcopy(customer_media_policy),
        "expected_bank_sha256": expected_bank_sha256, "bank_payload": copy.deepcopy(bank_payload)}
    runtime, proof, choices = _profile(release, "plan", prior_runtime,
        dict(args, now_epoch=now, cutover_epoch=cutover_epoch))
    after = _time(clock)
    need(now <= after < cutover_epoch and after - h0["observed_at"] <= 120,
         "preparation_expired_without_retry")
    _profile(release, "verify", prior_runtime, dict(args, now_epoch=after), runtime=runtime, proof=proof)
    records = {"h0": _record(h0_raw, expected_h0_sha256),
        "predecessor": _record(predecessor_raw, expected_predecessor_sha256),
        "review": _record(review_raw, expected_review_sha256),
        "owner": _record(owner_result_raw, review["owner_result_sha256"]),
        "failure": _record(failure_readout_raw, review["failure_readout_sha256"]),
        "operation": _record(current_operation_raw, review["current_operation_sha256"]),
        "metadata": _record(metadata_raw, review["offhost_metadata_sha256"]),
        "ack": _record(ack_raw, review["offhost_ack_sha256"])}
    candidate = {key: release.identity[key] for key in ("source_sha", "receipt_sha256", "image_id")}
    candidate["runtime_sha256"] = digest(runtime)
    value = {"schema": SCHEMA, "release_identity": copy.deepcopy(release.identity),
        "candidate": candidate, "predecessor": {key: h0[key] for key in (
            "source_sha", "receipt_sha256", "image_id", "runtime_sha256")},
        "prior_runtime": _encode(prior_runtime), "runtime": _encode(runtime), "profile_proof": proof,
        "profile_args": args, "records": records, "native_choices": choices,
        "admitted_at": now, "cutover_epoch": cutover_epoch, "activation_performed": False}
    return PreparedSuccessor(canonical(value))


def verify_for_forward(prepared, *, expected_private_sha256, release,
                       current_h0_raw, expected_current_h0_sha256, clock):
    """A read-only gate, not an apply command or a resume/retry authorization."""
    need(type(prepared) is PreparedSuccessor, "private_preparation_required")
    value = parse(prepared.private_raw, expected_private_sha256, limit=2 * 1024 * 1024)
    need(value.get("schema") == SCHEMA and value.get("activation_performed") is False,
         "private_preparation_invalid")
    release = _refresh(release)
    need(value["release_identity"] == release.identity, "prepared_release_changed")
    now = _time(clock)
    need(type(value.get("admitted_at")) is int and type(value.get("cutover_epoch")) is int
         and 0 < value["admitted_at"] <= now < value["cutover_epoch"], "prepared_cutover_expired")
    records = value["records"]
    original_h0 = parse(_unpack(records, "h0"), records["h0"]["sha256"])
    h0 = verify_h0(current_h0_raw, expected_current_h0_sha256,
        predecessor_raw=_unpack(records, "predecessor"),
        expected_predecessor_sha256=records["predecessor"]["sha256"],
        prior_runtime=_decode(value["prior_runtime"]), api=release.api, now_epoch=now)
    need({k: v for k, v in h0.items() if k != "observed_at"} ==
         {k: v for k, v in original_h0.items() if k != "observed_at"}, "predecessor_changed_since_preparation")
    verify_closed_frontier(review_raw=_unpack(records, "review"), expected_review_sha256=records["review"]["sha256"],
        owner_result_raw=_unpack(records, "owner"), failure_readout_raw=_unpack(records, "failure"),
        current_operation_raw=_unpack(records, "operation"),
        predecessor_sha256=records["predecessor"]["sha256"], metadata_raw=_unpack(records, "metadata"),
        ack_raw=_unpack(records, "ack"), predecessor=h0, now_epoch=now)
    runtime, proof, choices = _profile(release, "verify", _decode(value["prior_runtime"]),
        dict(value["profile_args"], now_epoch=now), runtime=_decode(value["runtime"]), proof=value["profile_proof"])
    need(value["candidate"] == {"source_sha": release.identity["source_sha"],
        "receipt_sha256": release.identity["receipt_sha256"], "image_id": release.identity["image_id"],
        "runtime_sha256": digest(runtime)} and choices == value["native_choices"]
        and proof["active_since"] == value["cutover_epoch"] and proof["reviewed_at"] == value["admitted_at"],
        "private_preparation_binding_changed")
    need(now <= _time(clock) < value["cutover_epoch"], "prepared_cutover_expired")
    return prepared.public()


def prepare_native_for_profile(prepared, *, expected_private_sha256, release,
                               current_h0_raw, expected_current_h0_sha256,
                               probe_binding, catalog_id, clock):
    """Join the checked profile and native adapters without a live publisher.

    probe_binding is an explicit trusted read callback. In the eventual OVH
    controller it must run the receipt-bound compiled Reader.binding. This
    function provides no default callback and cannot probe a host by itself.
    """
    from successor280_native import prepare_native
    verify_for_forward(prepared, expected_private_sha256=expected_private_sha256,
        release=release, current_h0_raw=current_h0_raw,
        expected_current_h0_sha256=expected_current_h0_sha256, clock=clock)
    release = _refresh(release)
    value = prepared.record
    records = value["records"]
    h0 = parse(current_h0_raw, expected_current_h0_sha256)

    def predecessor(observed):
        need(canonical(observed) == canonical(h0), "native_predecessor_changed")
        checked = verify_h0(current_h0_raw, expected_current_h0_sha256,
            predecessor_raw=_unpack(records, "predecessor"),
            expected_predecessor_sha256=records["predecessor"]["sha256"],
            prior_runtime=prepared.prior_runtime, api=release.api, now_epoch=_time(clock))
        return {key: checked[key] for key in ("source_sha", "receipt_sha256", "image_id", "runtime_sha256")}

    result = prepare_native(prepared.candidate, prepared.native_choices, release.api,
        h0=h0, h0_raw=current_h0_raw, expected_h0_sha256=expected_current_h0_sha256,
        verify_predecessor=predecessor, probe_binding=probe_binding, clock=clock,
        updater_sha256=release.identity["updater_sha256"],
        reader_sha256=release.receipt["image_files"]["lib/mezan_meta_catalog_reader.rb"],
        catalog_id=catalog_id)
    # A slow actual compiled read never refreshes the reviewed cutover or the
    # stopped-operation record. Native's own TTL check is an additional gate.
    verify_for_forward(prepared, expected_private_sha256=expected_private_sha256,
        release=release, current_h0_raw=current_h0_raw,
        expected_current_h0_sha256=expected_current_h0_sha256, clock=clock)
    return result
