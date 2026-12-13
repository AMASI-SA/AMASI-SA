#!/usr/bin/env python3
"""Plan a PRODUCT_COMMERCIAL credential pair; create only a private handoff bundle.

This tool never changes a service, environment, secret store, or runtime config.
Run it in an operator-controlled process that has the effective Mezan settings.
Do not copy the private bundle into a repository or include it in diagnostics.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import stat
import sys

from connection_check import KEY_ID, KEY_SCOPES, PREFIX, SafeProblem, load_environment


PRODUCT = "PRODUCT_COMMERCIAL"
FIELDS = ("OWNER_ID", "KEY_ID", "KEY_HEX")
FILES = ("mezan-product-commercial.json", "mezan.product-commercial.key",
         "mezan.product-commercial.key-id", "bundle-manifest.json")


def credential_plan(environ):
    """Return a sanitized plan. Existing, even disabled, keys are never rotated."""
    issues, owners, keys, key_ids = set(), set(), set(), set()
    has_existing_scope = False
    product_present = False
    for scope in KEY_SCOPES:
        prefix = PREFIX + scope + "_"
        values = [environ.get(prefix + suffix, "") for suffix in FIELDS]
        flag = environ.get(prefix + "ENABLED", "0")
        if type(flag) is not str or flag not in ("0", "1"):
            issues.add("invalid_enabled_flag")
        if any(type(value) is not str for value in values):
            issues.add("invalid_scope_configuration")
            continue
        present = [bool(value) for value in values]
        if scope == PRODUCT:
            product_present = any(present)
        if not any(present):
            if flag == "1":
                issues.add("enabled_scope_configuration_missing")
            continue
        complete = present[0] and present[2] and (present[1] or scope == "OUTCOME")
        if not complete:
            issues.add("partial_scope_configuration")
        owner, key_id, hex_key = values
        if owner:
            # JSON strings safely encode owner names in the private settings file.
            # Control characters are invalid in the service identity contract.
            if len(owner) > 200 or any(ord(char) < 32 for char in owner):
                issues.add("invalid_owner_configuration")
            owners.add(owner)
        if key_id:
            if KEY_ID.fullmatch(key_id) is None:
                issues.add("invalid_scope_key_id")
            if key_id in key_ids:
                issues.add("scope_key_ids_not_distinct")
            key_ids.add(key_id)
        if hex_key:
            try:
                key = bytes.fromhex(hex_key)
            except ValueError:
                issues.add("invalid_scope_key_hex")
            else:
                if not 32 <= len(key) <= 128:
                    issues.add("invalid_scope_key_length")
                if key in keys:
                    issues.add("scope_keys_not_distinct")
                keys.add(key)
        if scope != PRODUCT and complete:
            has_existing_scope = True
    if len(owners) > 1:
        issues.add("scope_owners_do_not_match")
    if not owners or not has_existing_scope:
        issues.add("existing_owner_scope_required")
    # A stage owner without its active stage key would not be an authority.
    stage_active = any(environ.get(PREFIX + scope + "_ENABLED", "0") == "1"
                       for scope in ("ORDER_STAGE", "CATALOG", "ORDER_STAGE_ATTESTED", "SENDER_ORDERS"))
    if stage_active and not all(environ.get(PREFIX + "STAGE_" + field, "") for field in FIELDS):
        issues.add("enabled_scope_configuration_missing")
    valid = not issues
    return {
        "schema": "whatsapp_product_credential_preparation_v1",
        "plan_valid": valid,
        "state": "invalid_configuration" if not valid else
                 "existing_product_credentials_preserved" if product_present else "ready_to_prepare",
        "product_credentials_present": product_present,
        "can_create_private_bundle": valid and not product_present,
        "bundle_created": False,
        "private_file_count": 0,
        "runtime_changed": False,
        "env_overlay_conflict": False,
        "issues": sorted(issues),
    }


def _open_private_parent(destination):
    """Validate a private, operator-owned parent; reject Git and symlink paths."""
    path = Path(destination)
    if not path.is_absolute() or path.name in ("", ".", ".."):
        raise SafeProblem("private_bundle_absolute_path_required")
    parent = path.parent
    fd = None
    try:
        if parent.resolve(strict=True) != parent:
            raise SafeProblem("private_bundle_symlink_path_rejected")
        if any((part / ".git").exists() or part.name == ".git"
               for part in (parent, *parent.parents)):
            raise SafeProblem("private_bundle_git_checkout_rejected")
        fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise SafeProblem("private_bundle_parent_not_private")
        return fd, path.name
    except SafeProblem:
        if fd is not None:
            os.close(fd)
        raise
    except (OSError, ValueError):
        if fd is not None:
            os.close(fd)
        raise SafeProblem("private_bundle_parent_unavailable") from None


def _write_private_file(directory_fd, name, data, created):
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,
                 dir_fd=directory_fd)
    created.append(name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb", closefd=False) as target:
            target.write(data)
            target.flush()
            os.fsync(fd)
    finally:
        os.close(fd)


def create_private_bundle(environ, destination):
    """Create a new exclusive bundle. Never export/replace an existing pair."""
    result = credential_plan(environ)
    if not result["can_create_private_bundle"]:
        if result["plan_valid"]:
            result["issues"].append("existing_product_credentials_not_replaced")
        return result
    parent_fd = directory_fd = None
    directory_created = False
    created = []
    try:
        parent_fd, name = _open_private_parent(destination)
        # mkdir is exclusive. An existing directory, file or symlink is rejected.
        os.mkdir(name, 0o700, dir_fd=parent_fd)
        directory_created = True
        directory_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
        os.fchmod(directory_fd, 0o700)
        existing_keys = {bytes.fromhex(environ[PREFIX + scope + "_KEY_HEX"])
                         for scope in KEY_SCOPES if environ.get(PREFIX + scope + "_KEY_HEX")}
        existing_ids = {environ.get(PREFIX + scope + "_KEY_ID") for scope in KEY_SCOPES}
        key, key_id = secrets.token_bytes(32), "wa-pc-" + secrets.token_hex(12)
        if key in existing_keys or key_id in existing_ids:
            raise SafeProblem("generated_credential_collision")
        owner = next(environ[PREFIX + scope + "_OWNER_ID"] for scope in KEY_SCOPES
                     if environ.get(PREFIX + scope + "_OWNER_ID"))
        # JSON is deliberately not a shell script or interpolated dotenv file.
        settings = {PREFIX + PRODUCT + "_ENABLED": "1",
                    PREFIX + PRODUCT + "_OWNER_ID": owner,
                    PREFIX + PRODUCT + "_KEY_ID": key_id,
                    PREFIX + PRODUCT + "_KEY_HEX": key.hex()}
        manifest = {"schema": "whatsapp_product_private_bundle_v1",
                    "scope": PRODUCT, "key_encoding_mezan": "hex",
                    "key_encoding_whatsapp": "raw_bytes_without_newline",
                    "runtime_changed": False, "mezan_settings_format": "json_mapping_not_shell",
                    "private_files": list(FILES[:-1])}
        payloads = ((json.dumps(settings, ensure_ascii=True, sort_keys=True) + "\n").encode("ascii"),
                    key, key_id.encode("ascii"),
                    (json.dumps(manifest, sort_keys=True) + "\n").encode("ascii"))
        for filename, payload in zip(FILES, payloads):
            # Names are tracked only after exclusive creation succeeds.
            _write_private_file(directory_fd, filename, payload, created)
        os.fsync(directory_fd)
        result.update(state="private_bundle_prepared", bundle_created=True, private_file_count=len(FILES))
    except SafeProblem as exc:
        result["issues"].append(str(exc))
    except FileExistsError:
        result["issues"].append("private_bundle_destination_exists")
    except (OSError, ValueError, TypeError):
        result["issues"].append("private_bundle_creation_failed")
    finally:
        if directory_created and not result["bundle_created"]:
            if directory_fd is not None:
                for filename in created:
                    try:
                        os.unlink(filename, dir_fd=directory_fd)
                    except OSError:
                        pass
            try:
                os.rmdir(name, dir_fd=parent_fd)
            except OSError:
                result["issues"].append("private_bundle_cleanup_incomplete")
        if directory_fd is not None:
            os.close(directory_fd)
        if parent_fd is not None:
            os.close(parent_fd)
    if not result["bundle_created"]:
        result["state"] = "private_bundle_not_created"
    return result


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise SafeProblem("invalid_arguments")


def main(argv=None, environ=None):
    report = {"schema": "whatsapp_product_credential_preparation_v1", "state": "failed",
              "bundle_created": False, "runtime_changed": False, "issues": []}
    try:
        parser = _Parser(description=__doc__)
        parser.add_argument("--env-file", help="Optional trusted dotenv overlay; process values win")
        parser.add_argument("--create-private-bundle", metavar="ABSOLUTE_PATH",
                            help="Explicit creation into a NEW directory under a private parent outside Git")
        args = parser.parse_args(argv)
        effective, conflict = load_environment(os.environ if environ is None else environ, args.env_file)
        report = (create_private_bundle(effective, args.create_private_bundle)
                  if args.create_private_bundle else credential_plan(effective))
        report["env_overlay_conflict"] = conflict
    except SafeProblem as exc:
        report["issues"].append(str(exc))
    print(json.dumps(report, sort_keys=True))
    return 0 if report.get("plan_valid") and not report["issues"] else 2


if __name__ == "__main__":
    sys.exit(main())
