#!/usr/bin/env python3
"""Plan optional sales-handoff keys; explicitly create missing keys privately.

Default: sanitized offline plan. Explicit --create-private-bundle creates a
NEW 0700 directory with 0600 files outside Git. It never exports or replaces
existing keys, enables a flag, sends a message, or updates a running service.
"""
import argparse
import json
import os
import re
import secrets
import sys

from credential_support import (KEY_SCOPES, PREFIX, SCOPE_FLAGS, SafeProblem, load_environment,
                                _open_private_parent, _write_private_file)

TARGETS = ("SALES_HANDOFF", "OUTCOME")
KEY_ID = re.compile(r"[A-Za-z0-9_-]{1,64}\Z", re.ASCII)


def configuration_plan(environ):
    issues, owners, secrets_seen, ids_seen = set(), set(), set(), set()
    present = {}
    owner = environ.get("MEZAN_ASSISTED_SALLA_OWNER_ID", "")
    if (type(owner) is not str or not 1 <= len(owner) <= 200
            or owner != owner.strip() or any(ord(c) < 32 for c in owner)):
        issues.add("manual_order_owner_configuration_required")
    else:
        owners.add(owner)
    for scope in KEY_SCOPES:
        fields = [environ.get(PREFIX + scope + "_" + k, "") for k in ("OWNER_ID", "KEY_ID", "KEY_HEX")]
        flags = [environ.get(PREFIX + flag, "0") for flag in SCOPE_FLAGS[scope]]
        if any(type(flag) is not str or flag not in ("0", "1") for flag in flags):
            issues.add("invalid_enabled_flag")
        if any(type(v) is not str for v in fields):
            issues.add("invalid_scope_configuration")
            continue
        merchant, key_id, encoded = fields
        present[scope] = any(fields)
        if not any(fields):
            if "1" in flags:
                issues.add("enabled_scope_configuration_missing")
            continue
        if not merchant or not encoded or (not key_id and scope != "OUTCOME"):
            issues.add("partial_scope_configuration")
        if merchant:
            if len(merchant) > 200 or merchant != merchant.strip() or any(ord(c) < 32 for c in merchant):
                issues.add("invalid_owner_configuration")
            owners.add(merchant)
        if key_id:
            if not KEY_ID.fullmatch(key_id):
                issues.add("invalid_scope_key_id")
            if key_id in ids_seen:
                issues.add("scope_key_ids_not_distinct")
            ids_seen.add(key_id)
        if encoded:
            try:
                raw = bytes.fromhex(encoded)
            except ValueError:
                issues.add("invalid_scope_key_hex")
            else:
                if not 32 <= len(raw) <= 128:
                    issues.add("invalid_scope_key_length")
                if raw in secrets_seen:
                    issues.add("scope_keys_not_distinct")
                secrets_seen.add(raw)
    if len(owners) != 1:
        issues.add("scope_owners_do_not_match")
    missing = [scope for scope in TARGETS if not present.get(scope)]
    return {"schema": "whatsapp_sales_outcome_credentials_v1", "plan_valid": not issues,
            "state": "invalid_configuration" if issues else "ready_to_prepare" if missing else "existing_credentials_preserved",
            "missing_scopes": missing, "existing_credentials_preserved": True,
            "can_create_private_bundle": bool(missing) and not issues,
            "bundle_created": False, "private_file_count": 0, "runtime_changed": False,
            "issues": sorted(issues)}


def create_private_bundle(environ, destination):
    report = configuration_plan(environ)
    if not report["can_create_private_bundle"]:
        if report["plan_valid"]:
            report["issues"].append("existing_credentials_not_exported")
        return report
    parent_fd = directory_fd = None
    created, directory_created = [], False
    try:
        parent_fd, name = _open_private_parent(destination)
        os.mkdir(name, 0o700, dir_fd=parent_fd)
        directory_created = True
        directory_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
        os.fchmod(directory_fd, 0o700)
        known_keys = {bytes.fromhex(environ[PREFIX + scope + "_KEY_HEX"]) for scope in KEY_SCOPES
                      if environ.get(PREFIX + scope + "_KEY_HEX")}
        known_ids = {environ.get(PREFIX + scope + "_KEY_ID") for scope in KEY_SCOPES}
        settings, payloads = {}, {}
        for scope in report["missing_scopes"]:
            key, key_id = secrets.token_bytes(32), "wa-" + scope.lower().replace("_", "-") + "-" + secrets.token_hex(10)
            if key in known_keys or key_id in known_ids:
                raise SafeProblem("generated_credential_collision")
            known_keys.add(key)
            known_ids.add(key_id)
            settings.update({PREFIX + scope + "_OWNER_ID": environ["MEZAN_ASSISTED_SALLA_OWNER_ID"],
                             PREFIX + scope + "_KEY_ID": key_id, PREFIX + scope + "_KEY_HEX": key.hex()})
            if scope == "SALES_HANDOFF":
                settings[PREFIX + scope + "_ENABLED"] = "0"
                payloads["mezan.sales-handoff.key"] = key
                payloads["mezan.sales-handoff.key-id"] = key_id.encode("ascii")
            elif scope == "OUTCOME":
                settings[PREFIX + "OUTCOME_OBSERVATION_ENABLED"] = "0"
        payloads["mezan-sales-outcomes.json"] = (json.dumps(settings, sort_keys=True) + "\n").encode("ascii")
        manifest = {"schema": "whatsapp_sales_outcome_private_bundle_v1", "runtime_changed": False,
                    "mezan_settings_format": "json_mapping_not_shell", "mezan_key_encoding": "hex",
                    "whatsapp_key_encoding": "raw_bytes_without_newline", "new_scopes": report["missing_scopes"],
                    "activation_required_separately": True, "private_files": sorted(payloads)}
        payloads["bundle-manifest.json"] = (json.dumps(manifest, sort_keys=True) + "\n").encode("ascii")
        for filename, content in payloads.items():
            _write_private_file(directory_fd, filename, content, created)
        os.fsync(directory_fd)
        report.update(bundle_created=True, state="private_bundle_prepared", private_file_count=len(created))
    except SafeProblem as exc:
        report["issues"].append(str(exc))
    except FileExistsError:
        report["issues"].append("private_bundle_destination_exists")
    except (OSError, ValueError, TypeError):
        report["issues"].append("private_bundle_creation_failed")
    finally:
        if directory_created and not report["bundle_created"]:
            if directory_fd is not None:
                for filename in created:
                    try:
                        os.unlink(filename, dir_fd=directory_fd)
                    except OSError:
                        pass
            try:
                os.rmdir(name, dir_fd=parent_fd)
            except OSError:
                report["issues"].append("private_bundle_cleanup_incomplete")
        if directory_fd is not None:
            os.close(directory_fd)
        if parent_fd is not None:
            os.close(parent_fd)
    if not report["bundle_created"]:
        report["state"] = "private_bundle_not_created"
    return report


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise SafeProblem("invalid_arguments")


def main(argv=None, environ=None):
    report = {"schema": "whatsapp_sales_outcome_credentials_v1", "plan_valid": False,
              "bundle_created": False, "runtime_changed": False, "issues": []}
    try:
        parser = Parser(description=__doc__)
        parser.add_argument("--env-file")
        parser.add_argument("--create-private-bundle", metavar="ABSOLUTE_PRIVATE_PATH")
        args = parser.parse_args(argv)
        effective, conflict = load_environment(os.environ if environ is None else environ, args.env_file)
        if conflict:
            raise SafeProblem("env_overlay_conflict")
        report = (create_private_bundle(effective, args.create_private_bundle)
                  if args.create_private_bundle else configuration_plan(effective))
    except SafeProblem as exc:
        report["issues"].append(str(exc))
    print(json.dumps(report, sort_keys=True))
    return 0 if report.get("plan_valid") and not report["issues"] else 2


if __name__ == "__main__":
    sys.exit(main())
