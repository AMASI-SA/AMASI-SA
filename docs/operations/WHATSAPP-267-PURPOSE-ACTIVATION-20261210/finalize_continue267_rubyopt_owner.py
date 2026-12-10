#!/usr/bin/env python3
"""Bind a final owner only from actual CURRENT and later capability evidence.

This root-side generator does not collect evidence, retime it, or execute any
operational function. It authenticates the accepted builder and templates,
replaces only the pair's CURRENT_CONTRACT, and calls that unchanged builder.
No delivery is written unless both actual canonical input files are supplied.
"""
import argparse
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import stat
import time
import types


ROOT = Path(__file__).resolve().parent
SCHEMA = "amasi267_rubyopt_continuation_finalization_v1"
ORIGIN = "https://mezansalla.com"
CAPABILITY_PATH = "/api/orders-v2/assisted-salla/manual-draft/handoffs/capability"
BUILDER_NAME = "build_continue267_rubyopt_owner.py"
BUILDER_PIN = {"bytes": 17624, "sha256": "8b66ee6fe4b242b35f58396b995bf036a35eaac73ffc492ade1bfd735d53995c"}
OBSERVER_NAME = "observe2340_mezan_current.py"
OBSERVER_PIN = {"bytes": 27204, "sha256": "fc5dcc8d608532e681966fb5fe7222d887b8a108a2d1d9a2597361d719348193"}
PAIR_NAME = "pair267_rubyopt_live_host.py"
PAIR_TEMPLATE_PIN = {"bytes": 42700, "sha256": "b41c496ff95803fe0208950f321bc318c41d77e26bd97573602454ae555249ff"}
OBSERVATION_NAME = "mezan2340-current-observation.json"
CAPABILITY_NAME = "mezan2340-owner-capability.json"
FINALIZATION_NAME = "AMASI-267-Rubyopt-Continuation-Finalization.json"
MAX_EVIDENCE = 64 * 1024
MAX_AGE = 6 * 3600
HEX = re.compile(r"[0-9a-f]{64}\Z")
CAPABILITY_FIELDS = frozenset({"schema", "origin", "path", "observed_at", "response",
                              "read_only", "observation_method"})


class FinalizationRejected(ValueError):
    pass


def need(value, code):
    if not value:
        raise FinalizationRejected(code)


def metadata(raw):
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def load_builder(directory):
    path = Path(directory) / BUILDER_NAME
    before = path.lstat()
    need(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and not path.is_symlink()
         and not getattr(before, "st_file_attributes", 0) & 0x400
         and before.st_size == BUILDER_PIN["bytes"], "REVIEWED_BUILDER_REQUIRED")
    raw = path.read_bytes()
    identity = lambda info: (info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
                            info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    need(identity(before) == identity(path.lstat()) and metadata(raw) == BUILDER_PIN,
         "REVIEWED_BUILDER_CHANGED")
    module = types.ModuleType("reviewed267_final_continuation_builder")
    module.__file__ = str(path)
    exec(compile(raw, str(path), "exec"), module.__dict__)
    return module


def timestamp(value):
    need(type(value) is str and len(value) <= 40, "ACTUAL_CAPABILITY_TIME_REJECTED")
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        need(parsed.tzinfo is not None and parsed.utcoffset() == dt.timedelta(0),
             "ACTUAL_CAPABILITY_TIME_REJECTED")
        return parsed.timestamp()
    except (ValueError, OverflowError):
        raise FinalizationRejected("ACTUAL_CAPABILITY_TIME_REJECTED") from None


def checked_evidence(builder, raw, pin):
    need(type(raw) is bytes and 0 < len(raw) <= MAX_EVIDENCE
         and type(pin) is str and HEX.fullmatch(pin) and builder.sha(raw) == pin,
         "ACTUAL_EVIDENCE_BYTES_REQUIRED")
    value = builder.parse(raw)
    need(type(value) is dict and builder.encoded(value) == raw, "ACTUAL_CANONICAL_EVIDENCE_REQUIRED")
    return value


def checked_capability(value, observation):
    expected = {"schema": "amasi267_mezan_owner_capability_observation_v1", "origin": ORIGIN,
        "path": CAPABILITY_PATH, "read_only": True,
        "observation_method": "authenticated_browser_navigation"}
    need(type(value) is dict and set(value) == CAPABILITY_FIELDS
         and all(type(value[name]) is type(wanted) and value[name] == wanted
                 for name, wanted in expected.items()), "ACTUAL_BROWSER_CAPABILITY_REQUIRED")
    response = value["response"]
    need(type(response) is dict and set(response) == {"sales_handoff_enabled"}
         and response["sales_handoff_enabled"] is True, "ACTUAL_CAPABILITY_NOT_ENABLED")
    need(type(observation) is dict and "completed_at" in observation,
         "COMPLETED_CURRENT_OBSERVATION_REQUIRED")
    completed, observed = timestamp(observation["completed_at"]), timestamp(value["observed_at"])
    now = time.time()
    need(0 < completed <= observed and 0 <= now - completed <= MAX_AGE
         and 0 <= now - observed <= MAX_AGE, "POST_COMPLETION_CAPABILITY_REQUIRED")


def finalize_delivery(observation_raw, capability_raw, *, observation_sha256, capability_sha256, directory=ROOT):
    """Return deterministic review files in memory; never collect or dispatch."""
    directory = Path(directory)
    builder = load_builder(directory)
    observer = builder.read_plain(directory / OBSERVER_NAME)
    pair_template = builder.read_plain(directory / PAIR_NAME)
    need(builder.metadata(observer) == OBSERVER_PIN, "REVIEWED_OBSERVER_CHANGED")
    need(builder.metadata(pair_template) == PAIR_TEMPLATE_PIN, "REVIEWED_PAIR_TEMPLATE_CHANGED")
    observation = checked_evidence(builder, observation_raw, observation_sha256)
    capability = checked_evidence(builder, capability_raw, capability_sha256)
    checked_capability(capability, observation)
    current = {"schema": "amasi267_mezan_current_pair_contract_v1",
        "observer_sha256": OBSERVER_PIN["sha256"], "observation_sha256": observation_sha256}
    pair = builder.bind_literals(pair_template, {"CURRENT_CONTRACT": current}, {"CURRENT_CONTRACT": {}})
    publication = {"schema": "amasi267_mezan_current_evidence_v1", "origin": ORIGIN,
        "observer_sha256": OBSERVER_PIN["sha256"], "observation": observation,
        "observation_sha256": observation_sha256, "owner_capability_verified": True,
        "owner_capability_response": capability["response"],
        "owner_capability_observed_at": capability["observed_at"]}
    proof_raw = builder.encoded(publication)
    # The authentic successor pair performs strict complete-report validation;
    # the accepted builder authenticates all remaining original source closure.
    files = builder.build_delivery(builder.read_plain(directory / builder.OWNER_NAME),
        builder.read_plain(directory / builder.HOST_NAME), builder.base_inputs(directory), pair, proof_raw,
        pair_sha256=builder.sha(pair), publication_sha256=builder.sha(proof_raw))
    files[OBSERVATION_NAME] = observation_raw
    files[CAPABILITY_NAME] = capability_raw
    manifest = {"schema": SCHEMA, "source_sha": builder.SOURCE,
        "builder": dict(BUILDER_PIN), "observer": dict(OBSERVER_PIN), "pair_template": dict(PAIR_TEMPLATE_PIN),
        "actual_observation": metadata(observation_raw), "actual_capability": metadata(capability_raw),
        "observation_completed_at": observation["completed_at"],
        "owner_capability_observed_at": capability["observed_at"],
        "capability_observation_method": capability["observation_method"],
        "pair_replaced_literals": ["CURRENT_CONTRACT"],
        "files": {name: metadata(raw) for name, raw in sorted(files.items())},
        "evidence_collected_by_this_process": False, "publication_performed": False,
        "activation_performed": False, "host_operations_performed": False}
    files[FINALIZATION_NAME] = builder.encoded(manifest)
    return files


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, default=ROOT)
    parser.add_argument("--observation", type=Path, required=True)
    parser.add_argument("--observation-sha256", required=True)
    parser.add_argument("--capability", type=Path, required=True)
    parser.add_argument("--capability-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    builder = load_builder(args.inputs)
    files = finalize_delivery(builder.read_plain(args.observation, MAX_EVIDENCE),
        builder.read_plain(args.capability, MAX_EVIDENCE), observation_sha256=args.observation_sha256,
        capability_sha256=args.capability_sha256, directory=args.inputs)
    builder.write_delivery(args.output, files)
    print(json.dumps({"schema": SCHEMA, "ok": True, "activation_performed": False,
        "files": {name: metadata(raw) for name, raw in sorted(files.items())}}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
