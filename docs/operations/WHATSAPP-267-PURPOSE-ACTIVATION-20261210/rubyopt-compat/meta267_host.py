"""Bounded host integration for the accepted #267 Meta activation.

No operation runs on import. The root controller owns all authorization,
journaling, ingress/sender fencing, protected file writes and locks. It calls
``apply_bot_config`` only after persisting candidate_start_intent. It must keep
all returned private Docker profiles in protected memory/journal files.

Execution adapter: execute(argv, *, data, timeout, limit) -> (rc, stdout_bytes).
It must bound output while running, never log argv data/stdout/stderr, and kill
the host process on timeout. Ruby also bounds Rails boot and work internally.
observe(id_or_name) returns one standard Docker inspect object. Observed
container ID, image, name, start time and immutable profile are rechecked before
and after every runner. The root validates the whole accepted image first.
"""
import copy
import hashlib
import json
import re

import meta267_plan as plan

OLD_IMAGE = "sha256:76a79237a45f065d7e0cb6c686526b478fb7fe851310d9a404667534bd0d2fe5"
DOCKER = ("/usr/bin/docker", "--host", "unix:///var/run/docker.sock")
CONFIG_SCHEMA = "amasi_meta267_bot_config_v1"
CONFIG_PREFIX = "AMASI_META_267_CONFIG="
CONFIG_TIMEOUT = 180
CONFIG_OUTPUT_LIMIT = 131072
REFRESH_SERVICE = "amasi-meta-catalog-267.service"
REFRESH_TIMER = "amasi-meta-catalog-267.timer"
REVIEWED_DUPLICATE_RUBYOPT = "-r/amasi-infra/ruby_proxy_route.rb"


class HostRejected(ValueError):
    """Only fixed metadata-free error codes may escape this module."""


def need(ok, code):
    if not ok:
        raise HostRejected(code)


def environment_map(values):
    """Allow only the observed equal pair of the reviewed RUBYOPT literal."""
    need(type(values) is list and 0 < len(values) <= 2048, "environment_invalid")
    result, occurrences = {}, {}
    for item in values:
        need(type(item) is str and "=" in item and "\0" not in item,
             "environment_invalid")
        key, value = item.split("=", 1)
        need(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) is not None
             and (key not in result or (key == "RUBYOPT" and occurrences[key] == 1
                  and result[key] == value == REVIEWED_DUPLICATE_RUBYOPT)),
             "environment_duplicate_or_invalid")
        result[key] = value
        occurrences[key] = occurrences.get(key, 0) + 1
    return result


def normalized_profile(row):
    """Historical full profile comparison with strict environment validation."""
    need(type(row) is dict and type(row.get("Config")) is dict
         and type(row.get("HostConfig")) is dict, "container_profile_invalid")
    config = copy.deepcopy(row["Config"])
    host = copy.deepcopy(row["HostConfig"])
    config.pop("Hostname", None)
    config.pop("Image", None)
    values = config.get("Env")
    config["Env"] = environment_map(values)
    occurrences = {}
    for item in values:
        key = item.split("=", 1)[0]
        occurrences[key] = occurrences.get(key, 0) + 1
    host.pop("RestartPolicy", None)
    need(host.get("OomKillDisable") is None or host.get("OomKillDisable") is False,
         "unsafe_oom_policy")
    host["OomKillDisable"] = False
    return {"config": config, "host": host, "environment_occurrences": occurrences}


def expected_candidate_profile(old_row):
    result = normalized_profile(old_row)
    try:
        result["config"]["Env"] = plan.plan_environment(result["config"]["Env"])
        result["environment_occurrences"].update({key: 1 for key in plan.ENVIRONMENT})
    except plan.PlanRejected:
        raise HostRejected("managed_environment_conflict") from None
    return result


def profiles_equal(old_row, candidate_row, *, isolated=False):
    """Only the four reviewed Meta variables may differ from prior profile."""
    old = expected_candidate_profile(old_row)
    new = normalized_profile(candidate_row)
    if isolated:
        need(new["host"].get("NetworkMode") == "none", "inert_network_required")
        need("NetworkMode" in old["host"], "container_profile_invalid")
        old["host"].pop("NetworkMode")
        new["host"].pop("NetworkMode")
    return old == new


def with_meta_create_args(args, prior_env):
    """Add exact Meta overrides to the unchanged reviewed stack command.

    The pinned stack environment_guard still validates original env-file DB,
    proxy and crypto values. No env file is edited; the complete resulting
    container profile must be checked with profiles_equal before it starts.
    """
    need(type(args) in (list, tuple) and all(type(v) is str for v in args),
         "create_args_invalid")
    result = list(args)
    need(tuple(result[:3]) == DOCKER and len(result) > 5 and result[3] == "create"
         and result.count(plan.IMAGE_ID) == 1 and OLD_IMAGE not in result
         and result.count("--entrypoint") == 1 and result.count("--env-file") == 1
         and result.count("--env") == 1 and not any(x.startswith("--env=") for x in result)
         and result.count("--pull") == 1
         and result[result.index("--pull") + 1] == "never", "create_args_invalid")
    previous = environment_map(prior_env)
    try:
        plan.plan_environment(previous)
    except plan.PlanRejected:
        raise HostRejected("managed_environment_conflict") from None
    boundary = result.index("--entrypoint")
    need(boundary < result.index(plan.IMAGE_ID), "create_args_invalid")
    explicit = []
    for offset, arg in enumerate(result[:boundary]):
        if arg == "--env":
            need(offset + 1 < boundary, "create_args_invalid")
            explicit.append(result[offset + 1])
        elif arg.startswith("--env="):
            raise HostRejected("create_args_invalid")
    need(explicit == ["RUBYOPT=-r/amasi-infra/ruby_proxy_route.rb"],
         "reviewed_environment_args_changed")
    addition = [part for key, value in plan.ENVIRONMENT.items()
                for part in ("--env", key + "=" + value)]
    result[boundary:boundary] = addition
    return result


def _checked_container(row, *, accepted):
    need(type(row) is dict and type(row.get("State")) is dict,
         "container_observation_invalid")
    state = row["State"]
    need(type(row.get("Id")) is str and re.fullmatch(r"[0-9a-f]{64}", row["Id"])
         and row.get("Name") == "/" + plan.RAILS_CONTAINER
         and row.get("Image") == (plan.IMAGE_ID if accepted else OLD_IMAGE)
         and state.get("Running") is True and type(state.get("Pid")) is int
         and state["Pid"] > 0 and type(state.get("StartedAt")) is str
         and re.fullmatch(r"[0-9T:.Z+-]{20,64}", state["StartedAt"])
         and type(row.get("RestartCount")) is int and row["RestartCount"] >= 0,
         "expected_running_rails_required")
    profile = normalized_profile(row)
    env = profile["config"]["Env"]
    need(env.get("RAILS_ENV") == "production", "rails_environment_mismatch")
    if accepted:
        need(all(env.get(k) == v for k, v in plan.ENVIRONMENT.items()),
             "rails_environment_mismatch")
    else:
        try:
            plan.plan_environment(env)
        except plan.PlanRejected:
            raise HostRejected("managed_environment_conflict") from None
    return {"id": row["Id"], "image": row["Image"], "name": row["Name"],
            "pid": state["Pid"], "started_at": state["StartedAt"],
            "restart_count": row["RestartCount"], "profile": profile}


def _plan_container(row):
    return {"id": row["Id"], "name": plan.RAILS_CONTAINER,
            "image_id": plan.IMAGE_ID, "running": True}


def _execute_bound(row, argv, data, *, accepted, execute, observe, timeout, limit):
    before = _checked_container(row, accepted=accepted)
    def observed():
        try:
            return _checked_container(observe(row["Id"]), accepted=accepted)
        except Exception:
            raise HostRejected("rails_observation_unavailable") from None
    need(observed() == before,
         "rails_identity_changed_before_operation")
    # Adapter errors may contain protected output. Do not propagate their text.
    try:
        rc, raw = execute(argv, data=data, timeout=timeout, limit=limit)
    except Exception:
        raise HostRejected("rails_execution_unavailable") from None
    need(type(rc) is int and type(raw) is bytes and 0 < len(raw) <= limit,
         "rails_output_invalid")
    need(observed() == before,
         "rails_identity_changed_after_operation")
    return rc, raw


BOT_RUBY = r'''
require 'json'
require 'digest'
require 'timeout'

module AmasiMeta267Config
  class Stop < StandardError; end
  def self.need(ok, code)
    raise Stop, code unless ok
  end
  def self.canonical(value, depth = 0)
    need(depth <= 20, 'config_invalid')
    case value
    when Hash
      need(value.keys.all? { |key| key.is_a?(String) }, 'config_invalid')
      value.keys.sort.to_h { |key| [key, canonical(value[key], depth + 1)] }
    when Array
      value.map { |item| canonical(item, depth + 1) }
    when String, Integer, TrueClass, FalseClass, NilClass
      value
    when Float
      need(value.finite?, 'config_invalid')
      value
    else
      raise Stop, 'config_invalid'
    end
  end
  def self.digest(value)
    Digest::SHA256.hexdigest(JSON.generate(canonical(value)))
  end
end

result = { 'schema' => 'amasi_meta267_bot_config_v1', 'operation' => OPERATION,
  'ok' => false, 'bot_id' => EXPECTED_BOT, 'link_id' => nil, 'channel_id' => nil,
  'before_sha256' => nil, 'after_sha256' => nil, 'changed' => false,
  'flags_enabled' => false, 'messages_sent' => 0, 'provider_called' => false,
  'error' => 'operation_unavailable' }

begin
  Timeout.timeout(120) do
    AmasiMeta267Config.need(Rails.env.production?, 'scope_mismatch')
    ActiveRecord::Base.transaction(isolation: :repeatable_read) do
      connection = ActiveRecord::Base.connection
      connection.execute('SET TRANSACTION READ ONLY') if OPERATION == 'snapshot'
      connection.execute("SET LOCAL lock_timeout = '5s'")
      connection.execute("SET LOCAL statement_timeout = '30s'")
      inbox_scope = Inbox.where(id: 2, account_id: 1, channel_type: 'Channel::Whatsapp')
      inbox_scope = inbox_scope.lock if OPERATION == 'apply'
      inbox = inbox_scope.first
      AmasiMeta267Config.need(inbox, 'scope_mismatch')
      links_scope = AgentBotInbox.where(inbox_id: 2, account_id: 1).where(status: :active)
      links_scope = links_scope.lock if OPERATION == 'apply'
      links = links_scope.to_a
      AmasiMeta267Config.need(links.length == 1 && links[0].agent_bot_id == EXPECTED_BOT,
        'scope_mismatch')
      link = links[0]
      channel = inbox.channel
      channel.lock! if OPERATION == 'apply'
      AmasiMeta267Config.need(channel.account_id == 1 && channel.provider == 'whatsapp_cloud',
        'scope_mismatch')
      # Read-only local readiness, grounded in the accepted Reader constructor
      # and signed-cart secret gate. Reject missing material before fencing;
      # never create credentials or emit their values.
      provider = channel.provider_config
      AmasiMeta267Config.need(provider.is_a?(Hash) &&
        %w[business_account_id phone_number_id].all? { |key|
          provider[key].is_a?(String) && /\A[1-9][0-9]{0,31}\z/.match?(provider[key]) } &&
        %w[api_key app_secret].all? { |key|
          provider[key].is_a?(String) && provider[key].bytesize.between?(16, 4096) &&
          !provider[key].match?(/[\x00-\x20\x7f]/) }, 'provider_credentials_unavailable')
      bot_scope = AgentBot.where(id: EXPECTED_BOT, account_id: 1)
      bot_scope = bot_scope.lock if OPERATION == 'apply'
      bot = bot_scope.first
      AmasiMeta267Config.need(bot, 'scope_mismatch')
      config = bot.bot_config
      AmasiMeta267Config.need(config.is_a?(Hash) && config['mezan_history_enabled'] == true &&
        config['mezan_history_inbox_id'].is_a?(Integer) && config['mezan_history_inbox_id'] == 2 &&
        config['mezan_assisted_handoff_enabled'] == true &&
        FLAGS.all? { |key| !config.key?(key) || config[key] == true || config[key] == false },
        'config_invalid')
      before = AmasiMeta267Config.digest(config)
      target = config.merge(FLAGS.to_h { |key| [key, true] })
      after = AmasiMeta267Config.digest(target)
      changed = false
      if OPERATION == 'apply'
        AmasiMeta267Config.need(link.id == EXPECTED_SNAPSHOT['link_id'] &&
          inbox.channel_id == EXPECTED_SNAPSHOT['channel_id'], 'scope_changed')
        AmasiMeta267Config.need(before == EXPECTED_SNAPSHOT['before_sha256'] &&
          after == EXPECTED_SNAPSHOT['after_sha256'], 'config_changed')
        # This is the sole shared-state mutation. CAS under row locks precedes it.
        unless config == target
          bot.update!(bot_config: target)
          changed = true
        end
        bot.reload
        AmasiMeta267Config.need(bot.bot_config == target &&
          bot.bot_config.except(*FLAGS) == config.except(*FLAGS), 'config_readback_mismatch')
        AmasiMeta267Config.need(AmasiMeta267Config.digest(bot.bot_config) == after,
          'config_readback_mismatch')
      end
      result.merge!('link_id' => link.id, 'channel_id' => inbox.channel_id,
        'before_sha256' => before, 'after_sha256' => after, 'changed' => changed,
        'flags_enabled' => OPERATION == 'apply' || FLAGS.all? { |key| config[key] == true })
    end
    result['ok'] = true
    result['error'] = nil
  end
rescue AmasiMeta267Config::Stop => error
  result['error'] = error.message
rescue Timeout::Error
  result['error'] = 'operation_timeout'
rescue StandardError, LoadError
  result['error'] = 'operation_unavailable'
end
unless result['ok']
  result['link_id'] = result['channel_id'] = result['before_sha256'] = result['after_sha256'] = nil
  result['changed'] = result['flags_enabled'] = false
end
puts 'AMASI_META_267_CONFIG=' + JSON.generate(result)
exit(result['ok'] ? 0 : 2)
'''


def _bot_source(mode, bot_id, expected=None):
    need(mode in ("snapshot", "apply") and type(bot_id) is int
         and 0 < bot_id < 2**63, "bot_request_invalid")
    if mode == "apply":
        checked_snapshot(expected, bot_id=bot_id)
    else:
        need(expected is None, "bot_request_invalid")
    constants = {"OPERATION": mode, "EXPECTED_BOT": bot_id,
                 "FLAGS": list(plan.BOT_FLAGS), "EXPECTED_SNAPSHOT": expected}
    preamble = "require 'json'\n" + "\n".join(
        key + " = JSON.parse(" + json.dumps(json.dumps(value, ensure_ascii=True)) + ")"
        for key, value in constants.items())
    timeout = {"schema": CONFIG_SCHEMA, "operation": mode, "ok": False,
        "bot_id": bot_id, "link_id": None, "channel_id": None,
        "before_sha256": None, "after_sha256": None, "changed": False,
        "flags_enabled": False, "messages_sent": 0, "provider_called": False,
        "error": "operation_timeout"}
    launcher = ("begin; Timeout.timeout(120) { load '/app/bin/rails' }; "
        "rescue Timeout::Error; puts " + json.dumps(CONFIG_PREFIX + json.dumps(timeout))
        + "; exit 2; end")
    return (preamble + "\n" + BOT_RUBY).encode("utf-8"), launcher


def checked_snapshot(value, *, bot_id):
    keys = {"schema", "operation", "ok", "bot_id", "link_id", "channel_id",
            "before_sha256", "after_sha256", "changed", "flags_enabled",
            "messages_sent", "provider_called", "error"}
    need(type(value) is dict and set(value) == keys
         and value["schema"] == CONFIG_SCHEMA and value["operation"] == "snapshot"
         and value["ok"] is True and value["error"] is None
         and type(value["bot_id"]) is int and value["bot_id"] == bot_id
         and type(value["link_id"]) is int and 0 < value["link_id"] < 2**63
         and type(value["channel_id"]) is int and 0 < value["channel_id"] < 2**63
         and type(value["flags_enabled"]) is bool and value["changed"] is False
         and type(value["messages_sent"]) is int and value["messages_sent"] == 0
         and value["provider_called"] is False,
         "bot_snapshot_invalid")
    need(all(type(value[k]) is str and re.fullmatch(r"[0-9a-f]{64}", value[k])
             for k in ("before_sha256", "after_sha256")), "bot_snapshot_invalid")
    need(not value["flags_enabled"] or value["before_sha256"] == value["after_sha256"],
         "bot_snapshot_invalid")
    return value


def _parse_config(raw, *, mode, bot_id, rc, expected=None):
    try:
        need(type(raw) is bytes and 0 < len(raw) <= CONFIG_OUTPUT_LIMIT,
             "bot_output_invalid")
        lines = [line[len(CONFIG_PREFIX):] for line in raw.decode("utf-8", "strict").splitlines()
                 if line.startswith(CONFIG_PREFIX)]
        need(len(lines) == 1, "bot_output_invalid")
        def unique(pairs):
            result = {}
            for key, value in pairs:
                need(key not in result, "bot_output_invalid")
                result[key] = value
            return result
        value = json.loads(lines[0], object_pairs_hook=unique,
            parse_constant=lambda _: (_ for _ in ()).throw(HostRejected("bot_output_invalid")))
        if mode == "snapshot":
            need(rc == 0, "bot_operation_failed")
            checked_snapshot(value, bot_id=bot_id)
        else:
            checked_snapshot(expected, bot_id=bot_id)
            need(type(value) is dict and set(value) == set(expected)
                 and value["operation"] == "apply" and value["ok"] is True and rc == 0
                 and value["flags_enabled"] is True and type(value["changed"]) is bool,
                 "bot_operation_failed")
            need(all(value[k] == expected[k] and type(value[k]) is type(expected[k])
                     for k in expected if k not in ("operation", "changed", "flags_enabled")),
                 "bot_output_invalid")
            need(value["changed"] is (expected["before_sha256"] != expected["after_sha256"]),
                 "bot_output_invalid")
        return value
    except HostRejected:
        raise
    except Exception:
        raise HostRejected("bot_output_invalid") from None


def snapshot_bot_config(row, *, bot_id, execute, observe):
    """Read-only predecessor snapshot; outputs no bot config or credential values."""
    _checked_container(row, accepted=False)
    source, launcher = _bot_source("snapshot", bot_id)
    argv = (*DOCKER, "exec", "-i", row["Id"], "bundle", "exec", "ruby", "-rtimeout",
            "-e", launcher, "--", "runner", "-")
    rc, raw = _execute_bound(row, argv, source, accepted=False, execute=execute,
        observe=observe, timeout=CONFIG_TIMEOUT, limit=CONFIG_OUTPUT_LIMIT)
    return _parse_config(raw, mode="snapshot", bot_id=bot_id, rc=rc)


def apply_bot_config(row, *, bot_id, expected_snapshot, start_intent, execute, observe):
    """Shared DB mutation. Root must persist start intent before calling."""
    need(start_intent is True, "candidate_start_intent_required")
    _checked_container(row, accepted=True)
    source, launcher = _bot_source("apply", bot_id, expected_snapshot)
    argv = (*DOCKER, "exec", "-i", row["Id"], "bundle", "exec", "ruby", "-rtimeout",
            "-e", launcher, "--", "runner", "-")
    rc, raw = _execute_bound(row, argv, source, accepted=True, execute=execute,
        observe=observe, timeout=CONFIG_TIMEOUT, limit=CONFIG_OUTPUT_LIMIT)
    return _parse_config(raw, mode="apply", bot_id=bot_id, rc=rc, expected=expected_snapshot)


def refresh_and_readback(row, *, bot_id, execute, observe):
    """Explicit provider reads followed by independent shared-cache proof; no sends."""
    _checked_container(row, accepted=True)
    ref = _plan_container(row)
    expected_index = None
    results = {}
    for mode in ("refresh", "readback"):
        try:
            argv, source = plan.runner_invocation(ref, mode=mode, bot_id=bot_id,
                expected_index=expected_index)
        except plan.PlanRejected:
            raise HostRejected("index_request_invalid") from None
        rc, raw = _execute_bound(row, argv, source.encode("utf-8"), accepted=True,
            execute=execute, observe=observe, timeout=plan.HOST_TIMEOUT_SECONDS, limit=131072)
        try:
            value = plan.parse_runner_output(raw, mode=mode, returncode=rc,
                                            expected_index=expected_index)
        except plan.PlanRejected:
            raise HostRejected("index_output_invalid") from None
        need(value["ok"] is True, "index_" + value["error"] if value["error"] else "index_failed")
        results[mode] = value
        expected_index = {k: value[k] for k in ("indexed", "skipped", "checked_at")}
    return results


def syntax_check(*, execute):
    """Actual Ruby syntax check in pinned image, no network/mount/DB/provider."""
    sample = {"schema": CONFIG_SCHEMA, "operation": "snapshot", "ok": True,
        "bot_id": 1, "link_id": 1, "channel_id": 1, "before_sha256": "a" * 64,
        "after_sha256": "b" * 64, "changed": False, "flags_enabled": False,
        "messages_sent": 0, "provider_called": False, "error": None}
    index = {"indexed": 1, "skipped": 0, "checked_at": 1}
    ref = {"id": "a" * 64, "name": plan.RAILS_CONTAINER,
           "image_id": plan.IMAGE_ID, "running": True}
    sources = []
    for mode in ("snapshot", "apply"):
        source, launcher = _bot_source(mode, 1, sample if mode == "apply" else None)
        sources.extend([source, launcher.encode("ascii")])
    for mode in ("refresh", "readback"):
        argv, source = plan.runner_invocation(ref, mode=mode, bot_id=1,
            expected_index=index if mode == "readback" else None)
        sources.extend([source.encode("utf-8"), argv[11].encode("ascii")])
    combined = b"\n\n".join(sources) + b"\n"
    argv = (*DOCKER, "run", "--rm", "--pull=never", "--network", "none", "--read-only",
        "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user", "1000:1000",
        "--memory", "256m", "--memory-swap", "256m", "--cpus", "0.25", "--pids-limit", "32",
        "--cgroup-parent", "amasi-chatwoot.slice", "-i", "--entrypoint", "ruby",
        plan.IMAGE_ID, "-c", "-")
    try:
        rc, raw = execute(argv, data=combined, timeout=60, limit=8192)
    except Exception:
        raise HostRejected("ruby_syntax_check_unavailable") from None
    need(type(rc) is int and rc == 0 and type(raw) is bytes and raw.strip() == b"Syntax OK",
         "ruby_syntax_check_failed")
    return {"schema": "amasi_meta267_ruby_syntax_v1", "ok": True,
            "image_id": plan.IMAGE_ID, "network": "none", "source_count": len(sources),
            "source_sha256": hashlib.sha256(combined).hexdigest()}


def service_timer_content():
    """Root installs after activation; the dedicated runner owns its overlap lock."""
    service = ("[Unit]\nDescription=AMASI accepted Meta catalog index refresh\n"
        "After=docker.service\nRequires=docker.service\n"
        "[Service]\nType=oneshot\nUser=root\nGroup=root\nUMask=0077\n"
        "ExecStart=/usr/bin/python3 -I -B /usr/local/lib/amasi-chatwoot-meta-267/catalog_refresh267.py\n"
        "TimeoutStartSec=1500s\nNice=10\nNoNewPrivileges=yes\n"
        "StandardOutput=journal\nStandardError=journal\n")
    timer = ("[Unit]\nDescription=AMASI accepted Meta catalog index maintenance\n"
        "[Timer]\nOnBootSec=120s\nOnUnitActiveSec=1800s\nAccuracySec=60s\n"
        "RandomizedDelaySec=0\nPersistent=false\nUnit=" + REFRESH_SERVICE + "\n"
        "[Install]\nWantedBy=timers.target\n")
    return {REFRESH_SERVICE: service.encode("ascii"), REFRESH_TIMER: timer.encode("ascii")}


def render_refresh_script(template, *, backup_sha256, host_sha256, plan_sha256):
    """Render three reviewed pins; no source, runtime or secrets are executed."""
    need(type(template) is bytes and 1 <= len(template) <= 65536,
         "refresh_template_invalid")
    values = {b"__BACKUP_HELPER_SHA256__": backup_sha256,
              b"__HOST_MODULE_SHA256__": host_sha256,
              b"__PLAN_MODULE_SHA256__": plan_sha256}
    rendered = template
    for token, value in values.items():
        need(type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value)
             and rendered.count(token) == 1, "refresh_template_invalid")
        rendered = rendered.replace(token, value.encode("ascii"))
    try:
        compile(rendered, "catalog_refresh267.py", "exec")
    except (SyntaxError, UnicodeError):
        raise HostRejected("refresh_template_invalid") from None
    return rendered
