"""Offline native-control adapter for a separately reviewed OVH successor.

No shell, network, publisher, service start, credential read or default host
adapter exists here. The caller supplies the receipt-verified *top-level*
bundle/agentbot_update.py module and trusted host callbacks. Callback results
must be actual independent observations; hashes and JSON claims alone are not
proof that a host, image, Graph read or predecessor was verified.

The controller owns image switching, backup/frontier admission and the complete
H0 recheck. This layer derives the exact native delta, preserves literal Docker
environment entries, and provides a guarded bot-CAS callable. It never invokes
the historical updater CLI or relaxes that CLI's host/layout checks.

The caller/trusted write_bot adapter MUST durably record its attempt before
invoking Ruby and keep NativeOutcomeUnknown terminal until independent
reconciliation. This module has no persistent attempt journal: if a timed-out
write made no visible change, a later invocation could still match the before
snapshot. The callback facade alone is not an at-most-once switch controller.
"""
from dataclasses import dataclass
import copy
import hashlib
import json
from pathlib import Path
import re
from types import ModuleType

SCHEMA = "amasi_ovh_native_transition_v2"
FULL = {"cards": True, "csat": True, "meta_cards": True, "native_cart": True}
SERVICE_FIRST = {"cards": False, "csat": True, "meta_cards": False, "native_cart": False}
PROBE_SCHEMA = "amasi_ovh_compiled_catalog_probe_v1"
RUNTIME_SCHEMA = "amasi_ovh_native_runtime_identity_v1"
IDENTITY = frozenset(("source_sha", "receipt_sha256", "image_id", "runtime_sha256"))
SHA = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
SOURCE = re.compile(r"[0-9a-f]{40}\Z", re.ASCII)
IMAGE = re.compile(r"sha256:[0-9a-f]{64}\Z", re.ASCII)
NATIVE_ID = re.compile(r"[1-9][0-9]{0,31}\Z", re.ASCII)
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z", re.ASCII)
REVIEWED_RUBYOPT = "-r/amasi-infra/ruby_proxy_route.rb"
CHOICES = frozenset(("cards", "csat", "meta_cards", "native_cart"))
ENV_KEYS = frozenset(("MEZAN_NEXT_MENU_SEND", "MEZAN_NEXT_MENU_INTAKE", "MEZAN_NEXT_CSAT",
    "MEZAN_META_CATALOG_READ", "MEZAN_META_CATALOG_SEND", "MEZAN_NATIVE_CART_INTAKE",
    "MEZAN_NATIVE_CART_CATALOG_ID"))
ENV_STATE = frozenset(("native_environment", "native_environment_literals"))
PAYLOAD_FIELDS = frozenset(("schema", "candidate", "updater_sha256", "reader_sha256", "catalog_id",
    "admitted_at", "h0_sha256", "h0", "h0_raw_utf8", "catalog_probe", "plan", "after_environment_literals"))


class NativeBlocked(ValueError):
    """A constant diagnostic only; never append snapshots or exception bodies."""


class NativeOutcomeUnknown(NativeBlocked):
    """An attempted write needs independent reconciliation; do not retry it."""


def need(value, reason):
    if not value:
        raise NativeBlocked(reason)


def canonical(value):
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"),
            ensure_ascii=True, allow_nan=False).encode("ascii")
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise NativeBlocked("invalid_native_json") from None


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def _sha(value):
    return type(value) is str and SHA.fullmatch(value) is not None


def _identity(value):
    need(type(value) is dict and set(value) == IDENTITY
        and type(value["source_sha"]) is str and SOURCE.fullmatch(value["source_sha"])
        and _sha(value["receipt_sha256"]) and _sha(value["runtime_sha256"])
        and type(value["image_id"]) is str and IMAGE.fullmatch(value["image_id"]),
        "invalid_runtime_identity")
    return value


def _h0_bytes(raw, value, expected_sha256):
    """Bind exact controller bytes; do not normalize its Unicode encoding."""
    need(type(raw) is bytes and 0 < len(raw) <= 2097152 and _sha(expected_sha256)
        and hashlib.sha256(raw).hexdigest() == expected_sha256, "native_h0_digest_mismatch")
    def unique(pairs):
        result = {}
        for key, item in pairs:
            need(key not in result, "duplicate_native_h0_key")
            result[key] = item
        return result
    try:
        decoded = raw.decode("utf-8", "strict")
        parsed = json.loads(decoded, object_pairs_hook=unique,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except NativeBlocked:
        raise
    except (ValueError, UnicodeError, RecursionError):
        raise NativeBlocked("invalid_native_h0_bytes") from None
    need(type(parsed) is dict and canonical(parsed) == canonical(value), "native_h0_content_mismatch")
    return decoded


def _clock(clock):
    need(callable(clock), "trusted_clock_required")
    value = _call(clock, reason="native_clock_unavailable")
    need(type(value) is int and value > 0, "invalid_native_clock")
    return value


def _call(callback, *args, reason):
    need(callable(callback), "trusted_native_callbacks_required")
    try:
        return callback(*args)
    except Exception:
        raise NativeBlocked(reason) from None


def _api(api, expected_sha256):
    # The loader independently verifies the accepted receipt and full bundle.
    # Repeat this specific file binding so a changed module cannot be selected
    # merely by importing a similarly named checkout or old controller.
    need(type(api) is ModuleType and _sha(expected_sha256), "accepted_updater_required")
    try:
        path = Path(api.__file__)
        need(path.name == "agentbot_update.py" and not path.is_symlink(), "accepted_updater_required")
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
    except (OSError, TypeError, AttributeError):
        raise NativeBlocked("accepted_updater_unavailable") from None
    need(actual == expected_sha256, "accepted_updater_changed")
    need(getattr(api, "UNIFIED_NATIVE_PLAN_SCHEMA", None) == "amasi_unified_native_controls_v1"
        and all(callable(getattr(api, name, None)) for name in
            ("native_snapshot", "native_control_plan", "verify_native_control_plan", "catalog_binding")),
        "accepted_native_contract_required")
    return api


def _environment(maps, literals):
    need(type(maps) is dict and type(literals) is dict
        and set(maps) == set(literals) == {"rails", "sidekiq"}, "invalid_native_environment")
    for name in ("rails", "sidekiq"):
        need(type(maps[name]) is dict and type(literals[name]) is list
            and all(type(k) is str and type(v) is str for k, v in maps[name].items()),
            "invalid_native_environment")
        seen = {}
        normalized = {}
        for item in literals[name]:
            need(type(item) is str and "=" in item and "\x00" not in item,
                "invalid_native_environment_literal")
            key, value = item.split("=", 1)
            need(ENV_NAME.fullmatch(key) is not None, "invalid_native_environment_literal")
            if key in seen:
                need(key == "RUBYOPT" and value == REVIEWED_RUBYOPT and seen[key] == [value],
                    "ambiguous_native_environment_duplicate")
            seen.setdefault(key, []).append(value)
            normalized[key] = value
        need(normalized == maps[name], "native_environment_literal_mismatch")
    need(len(canonical({"maps": maps, "literals": literals})) <= 786432,
        "native_environment_too_large")


def _uses_meta(choices):
    need(type(choices) is dict and set(choices) == CHOICES
         and all(type(v) is bool for v in choices.values())
         and choices in (FULL, SERVICE_FIRST), "explicit_unified_native_selection_required")
    return choices == FULL


def _updated_literals(literals, after):
    result = copy.deepcopy(literals)
    for name in ("rails", "sidekiq"):
        found = set()
        for index, item in enumerate(result[name]):
            key = item.split("=", 1)[0]
            if key in ENV_KEYS and key in after[name]:
                result[name][index] = key + "=" + after[name][key]
                found.add(key)
        # The accepted service-first updater retains an existing catalog ID
        # without inventing one when it was absent.
        result[name].extend(key + "=" + after[name][key]
            for key in sorted((ENV_KEYS & set(after[name])) - found))
    _environment(after, result)
    return result


def _runtime(value, candidate, updater_sha256, reader_sha256):
    fields = {"schema", "source_sha", "receipt_sha256", "image_id", "updater_sha256",
              "reader_sha256", "rails_container_id", "account", "inbox"}
    need(type(value) is dict and set(value) == fields and value["schema"] == RUNTIME_SCHEMA
        and all(value[key] == candidate[key] for key in ("source_sha", "receipt_sha256", "image_id"))
        and value["updater_sha256"] == updater_sha256 and value["reader_sha256"] == reader_sha256
        and type(value["rails_container_id"]) is str and SHA.fullmatch(value["rails_container_id"])
        and type(value["account"]) is int and type(value["inbox"]) is int
        and (value["account"], value["inbox"]) == (1, 2), "accepted_native_runtime_mismatch")
    return value


def _probe(value, candidate, updater_sha256, reader_sha256, catalog_id):
    need(type(value) is dict and set(value) == {"schema", "runtime", "channel", "catalog_id", "binding"}
        and value["schema"] == PROBE_SCHEMA and value["catalog_id"] == catalog_id,
        "compiled_catalog_probe_required")
    _runtime(value["runtime"], candidate, updater_sha256, reader_sha256)
    channel = value["channel"]
    binding = value["binding"]
    need(type(channel) is dict and set(channel) == {"account", "inbox", "waba_id", "phone_id"}
        and type(channel["account"]) is int and type(channel["inbox"]) is int
        and (channel["account"], channel["inbox"]) == (1, 2)
        and all(type(channel[key]) is str and NATIVE_ID.fullmatch(channel[key]) for key in ("waba_id", "phone_id"))
        and type(binding) is dict and binding.get("catalog_id") == catalog_id
        and all(binding.get(key) == channel[key] for key in ("waba_id", "phone_id")),
        "compiled_catalog_scope_mismatch")
    return binding


@dataclass(frozen=True)
class NativeTransition:
    """Complete private journal bytes. Never serialize these into a public log."""
    private_bytes: bytes

    @property
    def private_sha256(self):
        return hashlib.sha256(self.private_bytes).hexdigest()


def prepare_native(candidate, choices, api, *, h0, h0_raw, expected_h0_sha256,
                   verify_predecessor, probe_binding, clock, updater_sha256,
                   reader_sha256, catalog_id):
    """Derive a native plan from an independently admitted, fresh private H0.

    verify_predecessor(h0) returns the independently verified four-field prior
    identity, never a truthy/known flag. For the full selection, probe_binding(candidate)
    must execute Reader.binding in a receipt-verified accepted image using the real clock.
    The exact service-first selection requires None for both probe_binding and catalog_id.
    It must not construct a binding from configured IDs or a public packet.
    Backup/frontier closure and eventual full-H0 CAS belong to the controller.
    """
    _identity(candidate)
    api = _api(api, updater_sha256)
    use_meta = _uses_meta(choices)
    need(_sha(reader_sha256), "accepted_reader_source_required")
    need(callable(verify_predecessor), "trusted_native_readers_required")
    if use_meta:
        need(type(catalog_id) is str and NATIVE_ID.fullmatch(catalog_id)
             and callable(probe_binding), "accepted_catalog_identity_required")
    else:
        need(catalog_id is None and probe_binding is None, "service_first_no_catalog_probe_allowed")
    started = _clock(clock)
    need(type(h0) is dict, "invalid_native_h0")
    h0_raw_utf8 = _h0_bytes(h0_raw, h0, expected_h0_sha256)
    h0 = copy.deepcopy(h0)
    prior = _identity({key: h0.get(key) for key in IDENTITY})
    need(_identity(_call(verify_predecessor, copy.deepcopy(h0), reason="native_predecessor_unrecognized")) == prior,
        "native_predecessor_unrecognized")
    need(h0.get("loaded_source_sha") == prior["source_sha"]
        and h0.get("loaded_runtime_sha256") == prior["runtime_sha256"], "native_loaded_predecessor_mismatch")
    need(type(h0.get("observed_at")) is int and 0 <= started - h0["observed_at"] <= 120,
        "fresh_native_h0_required")
    try:
        api.native_snapshot(h0["native_snapshot"])
        _environment(h0["native_environment"], h0["native_environment_literals"])
        probe = copy.deepcopy(probe_binding(copy.deepcopy(candidate))) if use_meta else None
        admitted_at = _clock(clock)
        need(started <= admitted_at and 0 <= admitted_at - h0["observed_at"] <= 120,
            "fresh_native_h0_required")
        binding = _probe(probe, candidate, updater_sha256, reader_sha256, catalog_id) if use_meta else None
        plan = api.native_control_plan(h0["native_snapshot"], h0["native_environment"], choices,
            **candidate, verified_catalog_binding=binding,
            catalog_binding_sha256=digest(binding) if use_meta else None,
            now_epoch=admitted_at)
        after_literals = _updated_literals(h0["native_environment_literals"], plan["after"]["environment"])
    except NativeBlocked:
        raise
    except Exception:
        raise NativeBlocked("native_preparation_rejected") from None
    payload = {"schema": SCHEMA, "candidate": copy.deepcopy(candidate), "updater_sha256": updater_sha256,
        "reader_sha256": reader_sha256, "catalog_id": catalog_id, "admitted_at": admitted_at,
        "h0_sha256": expected_h0_sha256, "h0": h0, "h0_raw_utf8": h0_raw_utf8,
        "catalog_probe": probe, "plan": plan,
        "after_environment_literals": after_literals}
    return NativeTransition(canonical(payload))


def _transition(transition, expected_private_sha256, api):
    need(type(transition) is NativeTransition and type(transition.private_bytes) is bytes
        and _sha(expected_private_sha256) and transition.private_sha256 == expected_private_sha256,
        "independent_native_journal_digest_required")
    try:
        value = json.loads(transition.private_bytes)
        need(type(value) is dict and set(value) == PAYLOAD_FIELDS and value["schema"] == SCHEMA
            and canonical(value) == transition.private_bytes, "invalid_native_journal")
        _api(api, value["updater_sha256"])
        _identity(value["candidate"])
        need(type(value["admitted_at"]) is int and value["admitted_at"] > 0
            and type(value["h0_raw_utf8"]) is str, "invalid_native_journal")
        _h0_bytes(value["h0_raw_utf8"].encode("utf-8"), value["h0"], value["h0_sha256"])
        use_meta = _uses_meta(value["plan"]["choices"])
        if use_meta:
            binding = _probe(value["catalog_probe"], value["candidate"], value["updater_sha256"],
                             value["reader_sha256"], value["catalog_id"])
        else:
            need(value["catalog_probe"] is None and value["catalog_id"] is None
                 and value["plan"]["catalog_binding"] is None
                 and value["plan"]["catalog_binding_sha256"] is None,
                 "service_first_no_catalog_probe_allowed")
            binding = None
        # Historical integrity only. This original admission time is NEVER a
        # substitute for the separate live-clock forward check in apply_bot.
        api.verify_native_control_plan(value["plan"], **value["candidate"],
            choices=value["plan"]["choices"], verified_catalog_binding=binding,
            catalog_binding_sha256=digest(binding) if use_meta else None, now_epoch=value["admitted_at"])
        need(value["plan"]["before"] == {"bot": value["h0"]["native_snapshot"],
            "environment": value["h0"]["native_environment"]}, "native_journal_predecessor_changed")
        need(_updated_literals(value["h0"]["native_environment_literals"], value["plan"]["after"]["environment"])
            == value["after_environment_literals"], "native_journal_literals_changed")
    except NativeBlocked:
        raise
    except Exception:
        raise NativeBlocked("native_journal_rejected") from None
    return value


def environment_target(transition, api, *, expected_private_sha256, current, restore=False):
    """Pure full-map/literal CAS; caller owns its reviewed container update."""
    value = _transition(transition, expected_private_sha256, api)
    need(type(restore) is bool and type(current) is dict and set(current) == ENV_STATE,
        "invalid_native_environment_state")
    _environment(current["native_environment"], current["native_environment_literals"])
    before = {"native_environment": value["plan"]["before"]["environment"],
              "native_environment_literals": value["h0"]["native_environment_literals"]}
    after = {"native_environment": value["plan"]["after"]["environment"],
             "native_environment_literals": value["after_environment_literals"]}
    need(current == (after if restore else before), "native_environment_changed")
    return copy.deepcopy(before if restore else after)


def _stopped(unit_state):
    state = _call(unit_state, reason="native_unit_state_unavailable")
    need(type(state) is dict and state.get("ActiveState") == "inactive" and state.get("MainPID") == "0",
        "native_controls_require_stopped_worker")


def _public(transition, value, phase):
    return {"schema": "amasi_ovh_native_result_v1", "phase": phase,
        "private_sha256": transition.private_sha256, **value["candidate"],
        "activation_performed": False, "customer_delivery_tested": False}


def admit_forward(transition, api, *, expected_private_sha256, clock):
    """Current evidence check before the controller mutates any environment.

    This is not backup/frontier, H0, release or service-start authorization.
    Repeat it at the bot-CAS boundary; never retime the stored binding.
    """
    value = _transition(transition, expected_private_sha256, api)
    now = _clock(clock)
    need(now >= value["admitted_at"], "native_clock_reversed")
    if _uses_meta(value["plan"]["choices"]):
        try:
            api.catalog_binding(value["plan"]["catalog_binding"], value["plan"]["catalog_binding_sha256"], now)
        except Exception:
            raise NativeBlocked("fresh_native_catalog_binding_required") from None
    else:
        # A bounded current admission is still mandatory even though no Graph
        # binding exists. The caller must separately re-read full H0/cutover.
        need(0 <= now - value["admitted_at"] <= 120
             and 0 <= now - value["h0"]["observed_at"] <= 120,
             "fresh_service_first_admission_required")
    return _public(transition, value, "forward_evidence_current")


def _bot_transition(transition, api, *, expected_private_sha256, read_runtime,
                    read_bot, read_environment, unit_state, write_bot, clock=None, restore):
    value = _transition(transition, expected_private_sha256, api)
    need(all(callable(fn) for fn in (read_runtime, read_bot, read_environment, unit_state, write_bot)),
        "trusted_native_callbacks_required")
    _stopped(unit_state)
    runtime = _runtime(_call(read_runtime, reason="native_runtime_unavailable"),
                       value["candidate"], value["updater_sha256"], value["reader_sha256"])
    # Both apply and restore run while the candidate image is still present.
    # Environment was applied before bot enablement; restore undoes bot first.
    expected_environment = {"native_environment": value["plan"]["after"]["environment"],
                           "native_environment_literals": value["after_environment_literals"]}
    need(_call(read_environment, reason="native_environment_unavailable") == expected_environment,
        "native_environment_changed")
    before, after = ("after", "before") if restore else ("before", "after")
    current = _call(read_bot, copy.deepcopy(runtime), reason="native_snapshot_unavailable")
    need(current == value["plan"][before]["bot"], "native_snapshot_changed")
    if not restore:
        admit_forward(transition, api, expected_private_sha256=expected_private_sha256, clock=clock)
    _stopped(unit_state)
    request = {"operation": "restore" if restore else "apply", "bot": current["bot"],
        "schema": api.UNIFIED_NATIVE_PLAN_SCHEMA, "expected": copy.deepcopy(current),
        "candidate": copy.deepcopy(value["plan"][after]["bot"]),
        "choices": copy.deepcopy(value["plan"]["choices"]),
        "catalog_binding": copy.deepcopy(value["plan"]["catalog_binding"])}
    try:
        # The trusted callback must execute the accepted API's NATIVE_BOT_RUBY
        # against this exact runtime, preserving its in-transaction full CAS.
        # The controller must persist an attempt intent BEFORE invoking Ruby;
        # it must quarantine an unknown outcome outside this stateless layer.
        # A return value alone never counts as readback or permits a retry.
        write_bot(request, copy.deepcopy(runtime), api)
        _stopped(unit_state)
        need(read_runtime() == runtime, "native_runtime_changed")
        need(read_bot(copy.deepcopy(runtime)) == request["candidate"], "native_bot_readback_mismatch")
        need(read_environment() == expected_environment, "native_environment_changed")
    except Exception:
        raise NativeOutcomeUnknown("native_write_outcome_unknown") from None
    return _public(transition, value, "bot_restored_environment_pending" if restore else "native_controls_applied")


def apply_bot(transition, api, **kwargs):
    """One CAS per invocation; caller owns durable attempt/unknown-state gates."""
    return _bot_transition(transition, api, restore=False, **kwargs)


def restore_bot(transition, api, **kwargs):
    """Exact historical undo; no Graph call or freshness renewal is required.

    After success, restore the environment_target(... restore=True) output,
    then call verify_completed(... restored=True). No service is started here.
    """
    return _bot_transition(transition, api, restore=True, **kwargs)


def verify_completed(transition, api, *, expected_private_sha256, current_bot, current_environment, restored=False):
    value = _transition(transition, expected_private_sha256, api)
    need(type(restored) is bool, "invalid_native_restore_selection")
    target = "before" if restored else "after"
    literals = value["h0"]["native_environment_literals"] if restored else value["after_environment_literals"]
    need(current_bot == value["plan"][target]["bot"] and current_environment == {
        "native_environment": value["plan"][target]["environment"], "native_environment_literals": literals},
        "native_completion_readback_mismatch")
    return _public(transition, value, "native_controls_restored" if restored else "native_controls_verified")
