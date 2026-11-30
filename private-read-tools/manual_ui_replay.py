#!/usr/bin/env python3
"""Strict PRIVATE captured-bundle replay. Never connects to source databases.

This is a diagnostic candidate execution, not independent financial acceptance.
Manual UI slices remain non-atomic. A separately verified Mongo snapshot
envelope may retain its capture provenance; that does not certify the local
query engine or independent financial arithmetic. Keep all files outside Git.
"""
from __future__ import annotations

import argparse
import ast
import asyncio
from collections import Counter
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import inspect
import json
import logging
import os
from pathlib import Path
import re
import socket
import stat
import sys

from bson import BSON, json_util
from bson.json_util import CANONICAL_JSON_OPTIONS
import mongomock
from pymongo.database import Database as MongoDatabase

import run_readonly as guard


AUTH_SETTINGS_CONSUMER_AST = "0e19d69114e6fcdd9e33c417bab8137a68914b7b92c964848a150883e5a3f4e6"
SNAPSHOT_KIND = "mongodb_readonly_snapshot"
SNAPSHOT_COMMANDS = {"find", "getMore", "killCursors", "endSessions", "hello", "isMaster", "ismaster"}


class EvidenceGap(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def canonical(value):
    # BSON embedded-document equality and embedded _id identity are sensitive
    # to field order. Canonical Extended JSON preserves types; sorting value
    # keys would incorrectly equate different Mongo predicates or identities.
    return json_util.dumps(value, json_options=CANONICAL_JSON_OPTIONS,
                           ensure_ascii=False, separators=(",", ":"))


def encoded_bytes(value, *, sort_keys=False):
    """Preserve source document order; sort only manifest/audit identities."""
    return json.dumps(value, ensure_ascii=False, sort_keys=sort_keys,
                      separators=(",", ":"), allow_nan=False).encode()


def strict_json(raw):
    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                raise EvidenceGap("bundle_duplicate_json_key")
            value[key] = item
        return value
    def constant(_value):
        raise EvidenceGap("bundle_nonfinite_json_literal")
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)


def load_private_bundle(path, expected_source, *, expected_worker_sha256=None,
                        expected_file_sha256=None,
                        evaluation_database=None, evaluation_socket_path=None):
    """Load one private immutable input; bind execution to its exact bytes."""
    path = Path(path)
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_uid != os.getuid() or info.st_size > 256 * 1024 * 1024):
            raise EvidenceGap("bundle_file_must_be_private")
        raw = stream.read(256 * 1024 * 1024 + 1)
    if len(raw) > 256 * 1024 * 1024:
        raise EvidenceGap("bundle_file_size_limit")
    digest = hashlib.sha256(raw).hexdigest()
    value = strict_json(raw)
    typed = isinstance(value, dict) and (value.get("metadata") or {}).get("capture_kind") == SNAPSHOT_KIND
    if (expected_file_sha256 is not None or typed) and (
            not isinstance(expected_file_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_file_sha256)
            or digest != expected_file_sha256):
        raise EvidenceGap("bundle_capture_receipt_digest_mismatch")
    bundle = Bundle(value, expected_source, expected_worker_sha256=expected_worker_sha256,
                    evaluation_database=evaluation_database, evaluation_socket_path=evaluation_socket_path)
    bundle.input_file_sha256 = digest
    bundle.capture_receipt_bound = expected_file_sha256 == digest
    bundle.engine_provenance["input_file_sha256"] = digest
    return bundle


def atom_fields(value):
    """Field paths touched by a predicate, sort, or aggregation expression."""
    fields = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if not key.startswith("$"):
                fields.add(key)
            fields.update(atom_fields(item))
    elif isinstance(value, (list, tuple)):
        for item in value:
            fields.update(atom_fields(item))
    elif isinstance(value, str) and value.startswith("$") and not value.startswith("$$"):
        fields.add(value[1:])
    return fields


def intersects(left, right):
    # Mongo field paths traverse arrays without an index. Type provenance may
    # identify the exact captured element (items.0.amount); both spellings
    # therefore overlap. Numeric object keys are conservatively treated the
    # same way rather than allowing an uncertain value through.
    left = ".".join(part for part in left.split(".") if not part.isdecimal())
    right = ".".join(part for part in right.split(".") if not part.isdecimal())
    if not left or not right:
        return True
    return left == right or left.startswith(right + ".") or right.startswith(left + ".")


def conjuncts(query):
    if not isinstance(query, dict):
        raise EvidenceGap("query_shape_unsupported")
    atoms = set()
    for key, value in query.items():
        if key == "$and":
            if not isinstance(value, list) or not value:
                raise EvidenceGap("query_shape_unsupported")
            for child in value:
                atoms.update(conjuncts(child))
        else:
            atoms.add(canonical({key: value}))
    return atoms


def scope_covers(scope, query):
    """Exact predicates, plus strictly typed equality/$in subset implication.

    No range containment, OR distribution, string coercion, or numeric tolerance.
    """
    def terms(value):
        out = []
        for key, item in value.items():
            if key == "$and":
                for child in item:
                    out.extend(terms(child))
            else:
                out.append((key, item))
        return out
    def members(value):
        if isinstance(value, dict):
            if set(value) != {"$in"} or not isinstance(value["$in"], list):
                return None
            return {canonical(item) for item in value["$in"]}
        if isinstance(value, (list, tuple)):
            return None
        return {canonical(value)}
    def covered(captured, requested):
        if canonical(captured) == canonical(requested):
            return True
        comparisons = {"$gt", "$gte", "$lt", "$lte"}
        if (isinstance(captured, dict) and isinstance(requested, dict)
                and captured and set(captured) <= comparisons and set(requested) <= comparisons
                and set(captured) <= set(requested)):
            # Adding an upper/lower bound only narrows the same field. Every
            # captured bound must remain byte-for-byte typed-identical: this
            # does not infer that one differing date/range contains another.
            return all(canonical(value) == canonical(requested[key]) for key, value in captured.items())
        available, wanted = members(captured), members(requested)
        return available is not None and wanted is not None and wanted <= available
    # Preserve the earlier shape validation before considering implication.
    conjuncts(scope)
    conjuncts(query)
    actual = terms(query)
    return all(any(k == key and covered(value, v) for k, v in actual)
               for key, value in terms(scope))


def scope_field(collection):
    if collection == guard.STATE_COLLECTION:
        return ("_id", "owner_id")
    if collection == "operational_provider_statements_v1":
        return ("owner_id",)
    if collection == "mz2_atomic_owners":
        return ("_id",)
    return ("user_id",)


def projection_excludes(path, projection):
    if not isinstance(projection, dict) or not projection:
        return False
    # An indexed Mongo projection is not proof that an array element was
    # removed. Nor may overlap normalization erase a numeric object key here.
    # Only an exact, non-indexed raw ancestor can prove omission.
    if any(value in (0, False) and not any(part.isdecimal() for part in key.split("."))
           and (path == key or path.startswith(key + "."))
           for key, value in projection.items()):
        return True
    inclusions = [key for key, value in projection.items() if value not in (0, False)]
    if inclusions:
        if path == "_id" and projection.get("_id") not in (0, False):
            return False  # Mongo includes _id by default in inclusion projections.
        return not any(intersects(path, key) for key in inclusions)
    return False


class Bundle:
    """Finite query-slice authority plus a local Mongo-compatible evaluator.

    Coverage implication is deliberately narrow: captured predicates must be
    exact, apart from strictly typed equality/$in subsets. A full-owner slice
    can serve narrower owner queries. Range/OR/partition inference fails.
    """
    def __init__(self, value, expected_source, *, expected_worker_sha256=None,
                 evaluation_database=None, evaluation_socket_path=None):
        self.gaps = Counter()
        self.requests = []
        self.query_evaluations = []
        self.field_elisions = []
        self._active_candidate_root = None
        self._slices = {}
        self._client = mongomock.MongoClient()
        self._network_socket_path = None
        self.engine = "mongomock"
        self.engine_provenance = {"engine": "mongomock", "seed_bson_verified": False}
        self.input_file_sha256 = None
        self.capture_receipt_bound = False
        try:
            self.bundle_content_sha256 = hashlib.sha256(encoded_bytes(value)).hexdigest()
        except (TypeError, ValueError, OverflowError):
            self.fail("bundle_encoding_invalid")
        if not isinstance(value, dict):
            self.fail("bundle_identity_invalid")
        self.metadata = deepcopy(value.get("metadata") or {})
        self.owner = self.metadata.get("owner_id")
        if (type(value.get("schema_version")) is not int or value["schema_version"] != 1
                or not isinstance(self.owner, str)
                or not self.owner.strip() or self.owner != self.owner.strip()
                or self.metadata.get("source_sha") != expected_source
                or not re.fullmatch(r"[0-9a-f]{40}", expected_source)):
            self.fail("bundle_identity_invalid")
        self.capture_kind = self.metadata.get("capture_kind")
        if self.metadata.get("timezone") != "Asia/Riyadh":
            self.fail("bundle_timezone_invalid")
        if self.capture_kind == SNAPSHOT_KIND:
            self._validate_snapshot(value, expected_worker_sha256)
        elif (self.capture_kind != "manual_ui_documents" or self.metadata.get("atomic_snapshot") is not False):
            self.fail("manual_capture_provenance_invalid")
        try:
            started = datetime.fromisoformat(self.metadata["started_at"].replace("Z", "+00:00"))
            completed = datetime.fromisoformat(self.metadata["completed_at"].replace("Z", "+00:00"))
            if started.tzinfo is None or completed.tzinfo is None or completed < started:
                raise ValueError()
        except (KeyError, TypeError, AttributeError, ValueError):
            self.fail("manual_capture_interval_unproved")
        for key in ("from_date", "to_date"):
            try:
                datetime.strptime(self.metadata[key], "%Y-%m-%d")
            except (KeyError, TypeError, ValueError):
                self.fail("bundle_period_invalid")
        if self.metadata["from_date"] > self.metadata["to_date"]:
            self.fail("bundle_period_invalid")
        collections = value.get("collections")
        if not isinstance(collections, dict):
            self.fail("bundle_collections_invalid")
        for name, slices in collections.items():
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name):
                self.fail("bundle_collection_name_invalid")
            if not isinstance(slices, list) or not slices:
                self.fail("bundle_slice_missing")
            for item in slices:
                self._load_slice(name, item)
        if evaluation_database is not None or evaluation_socket_path is not None:
            self._enable_real_evaluator(evaluation_database, evaluation_socket_path)

    def _enable_real_evaluator(self, database, socket_path):
        """Seed only the caller's new private Unix-socket Mongo instance.

        The caller owns process/client/database cleanup. Source capture has
        already completed; no source credentials or production client is used.
        Every typed slice is validated before the first scratch write.
        """
        if self.capture_kind != SNAPSHOT_KIND or not isinstance(database, MongoDatabase):
            self.fail("real_evaluator_requires_typed_snapshot")
        try:
            path = Path(socket_path)
            if (not path.is_absolute() or path.is_symlink() or path.parent.is_symlink()
                    or path.parent.resolve() != path.parent
                    or not stat.S_ISSOCK(path.stat().st_mode) or path.stat().st_uid != os.getuid()
                    or stat.S_IMODE(path.parent.stat().st_mode) != 0o700
                    or path.parent.stat().st_uid != os.getuid()
                    or not re.fullmatch(r"private_replay_[0-9a-f]{32}", database.name)):
                self.fail("real_evaluator_private_socket_unproved")
            client = database.client
            # Check configured seeds before asking the driver to select a server.
            if (client._topology_settings.seeds != {(str(path), None)}
                    or client.options.direct_connection is not True
                    or client.options.replica_set_name is not None
                    or client.options.load_balanced is True
                    or client.options.pool_options._credentials is not None):
                self.fail("real_evaluator_endpoint_unproved")
        except EvidenceGap:
            raise
        except Exception:
            self.fail("real_evaluator_configuration_invalid")
        self._network_socket_path = str(path)
        try:
            with no_network(self):
                if client.address != (str(path), None) or client.nodes != {(str(path), None)}:
                    self.fail("real_evaluator_endpoint_unproved")
                build = client.admin.command({"buildInfo": 1})
                if (not isinstance(build, dict) or build.get("ok") != 1
                        or not isinstance(build.get("version"), str)
                        or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+].*)?", build["version"])
                        or not isinstance(build.get("gitVersion"), str)
                        or not re.fullmatch(r"[0-9a-f]{40}", build["gitVersion"])):
                    self.fail("real_evaluator_server_build_unproved")
                if database.list_collection_names():
                    self.fail("real_evaluator_database_not_empty")
                ordinal = 0
                for slices in self._slices.values():
                    for item in slices:
                        collection = database["slice_" + str(ordinal)]
                        ordinal += 1
                        rows = item["typed_rows"]
                        if rows:
                            collection.insert_many(deepcopy(rows), ordered=True)
                        copied = list(collection.find({}))
                        if ([BSON.encode(row) for row in rows] != [BSON.encode(row) for row in copied]
                                or collection.count_documents(item["scope"]) != len(rows)):
                            self.fail("real_evaluator_seed_bson_mismatch")
                        item["collection"] = collection
                self.engine = "mongodb"
                self.engine_provenance = {"engine": "mongodb", "transport": "unix_socket",
                    "server_version": build["version"], "server_git_version": build["gitVersion"],
                    "fresh_database": True, "seed_bson_verified": True,
                    "seeded_slice_count": ordinal, "bundle_content_sha256": self.bundle_content_sha256}
        except EvidenceGap:
            raise
        except Exception:
            self.fail("real_evaluator_initialization_failed")

    def _validate_snapshot(self, value, expected_worker_sha256):
        evidence = self.metadata.get("snapshot_evidence")
        manifest, collections = value.get("capture_manifest"), value.get("collections")
        if (self.metadata.get("atomic_snapshot") is not True or not isinstance(evidence, dict)
                or not isinstance(manifest, list) or not 0 < len(manifest) <= 256
                or not isinstance(collections, dict)
                or not isinstance(expected_worker_sha256, str)
                or not re.fullmatch(r"[0-9a-f]{64}", expected_worker_sha256)
                or evidence.get("worker_sha256") != expected_worker_sha256):
            self.fail("snapshot_producer_or_manifest_unproved")
        # Hash the original encoded manifest before decoding BSON query values.
        digest = hashlib.sha256(encoded_bytes(manifest, sort_keys=True)).hexdigest()
        if evidence.get("manifest_sha256") != digest:
            self.fail("snapshot_manifest_digest_mismatch")
        names = set()
        for item in manifest:
            if (not isinstance(item, dict) or set(item) != {"collection", "scope"}
                    or not isinstance(item.get("collection"), str) or item["collection"] in names
                    or item["collection"] not in collections):
                self.fail("snapshot_manifest_scope_mismatch")
            names.add(item["collection"])
            slices = collections[item["collection"]]
            if (not isinstance(slices, list) or len(slices) != 1 or not isinstance(slices[0], dict)
                    or encoded_bytes(item["scope"]) != encoded_bytes(slices[0].get("scope"))):
                self.fail("snapshot_manifest_scope_mismatch")
        if names != set(collections):
            self.fail("snapshot_manifest_scope_mismatch")
        count = len(manifest)
        outcomes = evidence.get("read_outcomes")
        commands = evidence.get("command_types")
        if (evidence.get("session_mode") != "snapshot" or evidence.get("snapshot_requested") is not True
                or evidence.get("serialized_reads") is not True or type(evidence.get("session_count")) is not int
                or evidence["session_count"] != 1 or evidence.get("read_methods") != ["find"]
                or evidence.get("all_cursors_exhausted") is not True
                or evidence.get("cluster_time_consistent") is not True
                or type(evidence.get("read_count")) is not int or evidence["read_count"] != count
                or not isinstance(outcomes, dict) or set(outcomes) != {"succeeded", "failed"}
                or any(type(outcomes[key]) is not int for key in outcomes)
                or outcomes != {"succeeded": count, "failed": 0}
                or not isinstance(commands, dict) or set(commands) - SNAPSHOT_COMMANDS
                or any(type(value) is not int or value < 0 for value in commands.values())
                or commands.get("find") != count):
            self.fail("snapshot_read_audit_unproved")
        point = evidence.get("selected_at_cluster_time")
        if (not isinstance(point, dict) or set(point) != {"$timestamp"}
                or not isinstance(point["$timestamp"], dict) or set(point["$timestamp"]) != {"t", "i"}
                or any(type(point["$timestamp"][key]) is not int for key in ("t", "i"))
                or not 0 < point["$timestamp"]["t"] <= 2**32 - 1
                or not 0 <= point["$timestamp"]["i"] <= 2**32 - 1):
            self.fail("snapshot_server_timestamp_unproved")

    def _decode_canonical(self, value):
        try:
            row = json_util.loads(encoded_bytes(value))
            restored = json.loads(json_util.dumps(row, json_options=CANONICAL_JSON_OPTIONS,
                ensure_ascii=False, separators=(",", ":"), allow_nan=False))
            if encoded_bytes(restored) != encoded_bytes(value):
                self.fail("snapshot_bson_encoding_not_canonical")
            return row
        except EvidenceGap:
            raise
        except Exception:
            self.fail("snapshot_bson_encoding_invalid")

    def fail(self, code):
        self.gaps[code] += 1
        raise EvidenceGap(code)

    def _load_slice(self, name, item):
        if not isinstance(item, dict):
            self.fail("bundle_slice_invalid")
        scope = item.get("scope")
        if self.capture_kind == SNAPSHOT_KIND:
            scope = self._decode_canonical(scope)
        if (not guard.safe_tree(scope) or not all(guard.has_scope(scope, field, self.owner)
                for field in scope_field(name))):
            self.fail("bundle_scope_invalid")
        records = item.get("documents")
        if (item.get("complete") is not True or item.get("exhausted") is not True
                or type(item.get("expected_count")) is not int
                or not isinstance(records, list) or item["expected_count"] != len(records)):
            self.fail("bundle_slice_completion_unproved")
        if item.get("ordering") not in {"captured", "source_query"}:
            self.fail("bundle_ordering_provenance_missing")
        if self.capture_kind == SNAPSHOT_KIND and item["ordering"] != "source_query":
            self.fail("snapshot_source_order_unproved")
        rows, unknown, identities, source_keys = [], set(), set(), set()
        for index, record in enumerate(records):
            if not isinstance(record, dict) or not isinstance(record.get("value"), dict):
                self.fail("bundle_document_invalid")
            source_key = record.get("source_record_key")
            if not isinstance(source_key, str) or not source_key or source_key in source_keys:
                self.fail("bundle_source_document_identity_unproved")
            source_keys.add(source_key)
            encoding = record.get("encoding")
            paths = record.get("unknown_types")
            if encoding not in {"plain_json", "canonical_extended_json"} or not isinstance(paths, list):
                self.fail("bundle_type_provenance_missing")
            if any(not isinstance(path, str) or not path or path.startswith("$") for path in paths):
                self.fail("bundle_type_provenance_invalid")
            if self.capture_kind == SNAPSHOT_KIND and (encoding != "canonical_extended_json" or paths):
                self.fail("snapshot_document_type_unproved")
            try:
                text = json.dumps(record["value"], allow_nan=False)
                row = (self._decode_canonical(record["value"]) if self.capture_kind == SNAPSHOT_KIND else
                       json_util.loads(text) if encoding == "canonical_extended_json" else json.loads(text))
            except EvidenceGap:
                raise
            except (TypeError, ValueError, OverflowError):
                self.fail("bundle_document_encoding_invalid")
            if self.capture_kind == SNAPSHOT_KIND:
                if ("_id" not in row or source_key != hashlib.sha256(BSON.encode({"_id": row["_id"]})).hexdigest()):
                    self.fail("snapshot_source_document_identity_unproved")
            if "_id" not in row:
                paths = [*paths, "_id"]
                # A private evaluator key only. It must never affect a query,
                # sort, output projection, or financial proof.
                row["_id"] = "manual-ui-internal-" + str(index)
            for field in scope_field(name):
                if row.get(field) != self.owner:
                    self.fail("bundle_document_owner_conflict")
            key = canonical(row["_id"])
            if key in identities:
                self.fail("bundle_duplicate_physical_identity")
            identities.add(key)
            unknown.update(paths)
            rows.append(row)
        if any(intersects(path, field) for path in unknown for field in atom_fields(scope)):
            self.fail("bundle_scope_type_unknown")
        physical = self._client["private_ui_replay"]["slice_" + str(sum(map(len, self._slices.values())))]
        try:
            if rows:
                physical.insert_many(deepcopy(rows))
            if physical.count_documents(scope) != len(rows):
                self.fail("bundle_document_outside_recorded_scope")
        except EvidenceGap:
            raise
        except Exception:
            self.fail("bundle_scope_evaluation_unsupported")
        self._slices.setdefault(name, []).append({
            "scope": deepcopy(scope), "atoms": conjuncts(scope), "collection": physical,
            "unknown": unknown, "ordering": item["ordering"],
            "fingerprint": hashlib.sha256(json_util.dumps(rows, json_options=CANONICAL_JSON_OPTIONS,
                ensure_ascii=False, separators=(",", ":")).encode()).hexdigest(),
            "typed_rows": deepcopy(rows),
        })

    def _select(self, name, query, projection=None, *, expressions=None):
        self.requests.append({"collection": name, "filter": deepcopy(query), "projection": deepcopy(projection)})
        if name not in self._slices:
            self.fail("collection_not_captured")
        if not guard.safe_tree(query) or not all(guard.has_scope(query, field, self.owner)
                                                for field in scope_field(name)):
            self.fail("query_owner_scope_invalid")
        wanted = conjuncts(query)
        matches = [item for item in self._slices[name] if scope_covers(item["scope"], query)]
        if not matches:
            self.fail("query_scope_not_captured")
        if len({(item["fingerprint"], tuple(sorted(item["unknown"])), item["ordering"])
                for item in matches}) > 1:
            self.fail("overlapping_capture_slices_conflict")
        item = matches[0]
        fields = atom_fields(query) | atom_fields(expressions)
        for path in item["unknown"]:
            if any(intersects(path, field) for field in fields):
                self.fail("query_field_type_unknown")
            if not projection_excludes(path, projection):
                self.fail("returned_field_type_unknown")
        return item

    def checked(self, function):
        try:
            return function()
        except EvidenceGap:
            raise
        except Exception:
            self.fail("query_engine_operation_unsupported")

    def read(self, name, query, projection=None):
        item = self._select(name, query, projection)
        return deepcopy(self.checked(lambda: list(item["collection"].find(query, projection))))

    def independent_read(self, name, query):
        """Simple independent-cost seam; physical IDs are explicitly unused."""
        return self.read(name, query, {"_id": 0})

    def assert_complete(self):
        if self.gaps:
            raise EvidenceGap("replay_has_unresolved_evidence")

    def close(self):
        # The injected real database/client/daemon belong to the caller. This
        # method does not drop a database or close an externally owned client.
        self._client.close()

    def _auth_settings_id_is_discarded(self):
        """Prove this specific loaded consumer discards physical _id.

        Query shape alone is insufficient: unrelated settings readers remain
        blocked. No type or substitute value is invented for the omitted ID.
        """
        root = self._active_candidate_root
        module = sys.modules.get("auth")
        function = getattr(module, "ensure_user_settings", None)
        if root is None or function is None:
            return False
        path = Path(getattr(module, "__file__", "")).resolve()
        if path != root / "backend" / "auth.py":
            return False
        try:
            parsed = ast.parse(path.read_text())
            node = next(item for item in parsed.body if isinstance(item, ast.AsyncFunctionDef)
                        and item.name == "ensure_user_settings")
            digest = hashlib.sha256(ast.dump(node, include_attributes=False).encode()).hexdigest()
            if digest != AUTH_SETTINGS_CONSUMER_AST:
                return False
            frame = inspect.currentframe()
            try:
                for _ in range(32):
                    frame = frame.f_back
                    if frame is None:
                        return False
                    if frame.f_code is function.__code__:
                        return True
            finally:
                del frame
        except Exception:
            return False
        return False

    def __getitem__(self, name):
        bundle = self

        class Cursor:
            def __init__(self, cursor, item, evaluation):
                self.cursor, self.item = cursor, item
                self.evaluation = evaluation
                self.consumed = 0
                self.exhausted = False
            def sort(self, key_or_list, direction=None):
                keys = [key_or_list] if isinstance(key_or_list, str) else [pair[0] for pair in key_or_list]
                if any(intersects(path, key) for path in self.item["unknown"] for key in keys):
                    bundle.fail("sort_field_type_unknown")
                bundle.checked(lambda: self.cursor.sort(key_or_list, direction) if direction is not None else self.cursor.sort(key_or_list))
                self.evaluation["explicit_sort"] = True
                return self
            def limit(self, value):
                bundle.checked(lambda: self.cursor.limit(value))
                self.evaluation["cursor_limit"] = value
                return self
            def skip(self, value):
                bundle.checked(lambda: self.cursor.skip(value))
                self.evaluation["cursor_skip"] = value
                return self
            def batch_size(self, value):
                return self
            def max_time_ms(self, value):
                return self
            async def to_list(self, length=None):
                rows = []
                while length is None or len(rows) < length:
                    try:
                        rows.append(next(self.cursor))
                    except StopIteration:
                        self.exhausted = True
                        break
                    except Exception:
                        bundle.fail("query_engine_operation_unsupported")
                self.consumed += len(rows)
                self._record_bound(length)
                return deepcopy(rows)
            def _record_bound(self, length):
                matched = self.evaluation.get("matched_count")
                skipped = self.evaluation.get("cursor_skip", 0)
                limit = self.evaluation.get("cursor_limit", 0)
                available = max(matched - skipped, 0) if matched is not None else None
                limited = min(available, limit) if available is not None and limit > 0 else available
                self.evaluation.update(requested_length=length, consumed_rows=self.consumed,
                    cursor_exhausted=self.exhausted or limited is not None and self.consumed >= limited,
                    matching_rows_omitted=(max(available - self.consumed, 0) if available is not None else None))
                self.evaluation["result_limit_review_required"] = (
                    available is not None and self.consumed < available
                    or available is None and not self.exhausted)
            def __aiter__(self):
                return self
            async def __anext__(self):
                try:
                    value = deepcopy(next(self.cursor))
                    self.consumed += 1
                    self._record_bound(None)
                    return value
                except StopIteration:
                    self.exhausted = True
                    self._record_bound(None)
                    raise StopAsyncIteration from None
                except Exception:
                    bundle.fail("query_engine_operation_unsupported")
            async def close(self):
                return None

        class Collection:
            def find(self, query, projection=None, **options):
                item = bundle._select(name, query, projection)
                evaluation = {"collection": name, "operation": "find", "explicit_sort": False,
                    "matched_count": bundle.checked(lambda: item["collection"].count_documents(query)),
                    "result_limit_review_required": True, "consumed_rows": 0}
                bundle.query_evaluations.append(evaluation)
                cursor = Cursor(bundle.checked(lambda: item["collection"].find(query, projection)), item, evaluation)
                for key, value in options.items():
                    if key in {"sort", "limit", "skip"}:
                        getattr(cursor, key)(value)
                    elif key not in {"max_time_ms", "batch_size"}:
                        bundle.fail("query_option_unsupported")
                return cursor
            async def find_one(self, query, projection=None, **options):
                if (name == "settings" and query == {"user_id": bundle.owner}
                        and projection is None and not options and bundle._auth_settings_id_is_discarded()):
                    # ReplayAudit retains the original None projection. The
                    # effective source projection is explicit in requests.
                    projection = {"_id": 0}
                    bundle.field_elisions.append({"collection": "settings", "path": "_id",
                        "consumer": "auth.ensure_user_settings", "consumer_ast_sha256": AUTH_SETTINGS_CONSUMER_AST,
                        "basis": "unconditional_consumer_pop_before_return"})
                rows = await self.find(query, projection, **options).to_list(1)
                return rows[0] if rows else None
            async def count_documents(self, query, **options):
                if options:
                    bundle.fail("count_option_unsupported")
                item = bundle._select(name, query, {"_id": 0})
                return bundle.checked(lambda: item["collection"].count_documents(query))
            async def distinct(self, key, query=None, **options):
                if options:
                    bundle.fail("distinct_option_unsupported")
                item = bundle._select(name, query, {"_id": 0, key: 1}, expressions={key: 1})
                return deepcopy(bundle.checked(lambda: item["collection"].distinct(key, query)))
            def aggregate(self, pipeline, **options):
                if (not isinstance(pipeline, list) or not pipeline or set(pipeline[0]) != {"$match"}
                        or set(options) - {"allowDiskUse", "maxTimeMS", "batchSize"}
                        or options.get("allowDiskUse", False) is not False):
                    bundle.fail("aggregate_contract_unsupported")
                # No implicit dropping of unknown source types. Full typed
                # inputs are required before evaluating any pipeline.
                item = bundle._select(name, pipeline[0]["$match"], None, expressions=pipeline)
                evaluation = {"collection": name, "operation": "aggregate", "matched_count": None,
                    "result_limit_review_required": True, "consumed_rows": 0}
                bundle.query_evaluations.append(evaluation)
                return Cursor(bundle.checked(lambda: iter(item["collection"].aggregate(pipeline))), item, evaluation)
        return Collection()


class ReplayAudit(guard.Audit):
    def begin(self, collection, operation, query, projection=None, stages=None):
        record = super().begin(collection, operation, query, projection, stages)
        record["filter"] = deepcopy(query)
        record["projection"] = deepcopy(projection)
        return record
    def capture(self, record, rows):
        # Source is the typed input bundle, never the diagnostic projection.
        record["returned_rows"] += len(rows)


def comparison_aggregates(response):
    """Expose candidate aggregates only; never calculate independent expectations."""
    if not isinstance(response, dict):
        return None
    totals = response.get("totals") or {}
    ads = response.get("ads_v2") or {}
    bank = ads.get("bank_commissions") or {}
    tiktok = (ads.get("providers") or {}).get("tiktok") or {}
    recognized = bank.get("recognized_commissions")
    reasons = Counter()
    def money(value):
        if value is None:
            return None
        try:
            if isinstance(value, bool):
                raise ValueError()
            number = Decimal(str(value))
            if not number.is_finite():
                raise ValueError()
            return number
        except (ValueError, TypeError, InvalidOperation):
            reasons["candidate_aggregate_number_invalid"] += 1
            return None
    full = money(bank.get("total_fee_sar"))
    partial = money(recognized.get("total_fee_sar")) if isinstance(recognized, dict) else None
    if full is not None and partial is not None:
        reasons["candidate_bank_merge_paths_overlap"] += 1
    known = full if full is not None else partial if partial is not None else Decimal(0)
    groups = [row for row in response.get("payment_breakdown") or []
              if isinstance(row, dict) and row.get("key") == "ad_bank_commissions"]
    details = [row for group in groups for row in group.get("sub_methods") or []]
    def fee_sum(rows):
        values = [money(row.get("fee_amount")) if isinstance(row, dict) else None for row in rows]
        if any(value is None for value in values):
            reasons["candidate_bank_detail_amount_missing"] += 1
            return None
        return sum(values, Decimal(0))
    group_fee, detail_fee = fee_sum(groups), fee_sum(details)
    return {"known_bank_fee_sar": known, "full_bank_fee_sar": full,
        "recognized_bank_fee_sar": partial,
        "bank_coverage_complete": (bank.get("coverage") or {}).get("complete"),
        "bank_fee_group_count": len(groups), "bank_fee_detail_count": len(details),
        "bank_fee_groups_sar": group_fee, "bank_fee_details_sar": detail_fee,
        "operating_salaries_total": totals.get("operating_salaries_total"),
        "operating_recurring_total": totals.get("operating_recurring_total"),
        "product_cost_complete": totals.get("product_cost_complete"),
        "computed_product_cost": totals.get("computed_product_cost"),
        # These source fields are recognized subtotals, not portfolio totals.
        # The non-Snap field intentionally excludes Snapchat. TikTok adds its
        # field only when an account is expected, and null is not a proved zero.
        "known_non_snap_spend_sar": money(ads.get("known_subtotal_sar")),
        "known_tiktok_spend_sar": money(tiktok.get("known_subtotal_sar")),
        "known_tiktok_spend_field_present": "known_subtotal_sar" in tiktok,
        "reason_counts": dict(reasons)}


@contextmanager
def no_network(bundle):
    methods = [(socket, "create_connection"), (socket, "getaddrinfo"),
               (socket.socket, "connect"), (socket.socket, "connect_ex")]
    originals = [(target, name, getattr(target, name)) for target, name in methods]
    sends = [(socket.socket, name, getattr(socket.socket, name))
             for name in ("send", "sendall", "sendto", "sendmsg", "sendfile")
             if hasattr(socket.socket, name)]
    def deny(*args, **kwargs):
        bundle.fail("network_attempt_blocked")
    def guarded_connect(original):
        def call(sock, address, *args, **kwargs):
            if (sock.family == socket.AF_UNIX and bundle._network_socket_path is not None
                    and isinstance(address, str) and address == bundle._network_socket_path):
                return original(sock, address, *args, **kwargs)
            return deny()
        return call
    def guarded_send(original):
        def call(sock, *args, **kwargs):
            # asyncio uses local socket pairs for thread wakeups. They are
            # process-local IPC, not a connection to Mongo or an ad provider.
            if sock.family == socket.AF_UNIX:
                return original(sock, *args, **kwargs)
            return deny()
        return call
    try:
        for target, name, original in originals:
            setattr(target, name, guarded_connect(original) if target is socket.socket else deny)
        for target, name, original in sends:
            setattr(target, name, guarded_send(original))
        yield
    finally:
        for target, name, original in originals + sends:
            setattr(target, name, original)


async def replay(bundle, *, calculator=None):
    audit = ReplayAudit()
    db = guard.readonly_database(bundle, bundle.owner, audit)
    legacy_result = None
    calculator_kind = "synthetic_callback" if calculator is not None else "candidate"
    if calculator is None:
        async def calculator(read_db):
            # Imports are inside the network boundary too. No source bootstrap
            # may load a .env or initialize the application server.
            guard.block_environment_loading()
            import dashboard_v2_routes
            import legacy_dashboard_reader
            async def legacy(**options):
                nonlocal legacy_result
                if options.get("persist_settings") is not False or options.get("allow_self_heal") is not False:
                    bundle.fail("candidate_write_configuration_invalid")
                legacy_result = await legacy_dashboard_reader.dashboard(database=db, owner_id=bundle.owner, **options)
                return deepcopy(legacy_result)
            source_root = Path(dashboard_v2_routes.__file__).resolve().parent.parent
            try:
                guard.clean_source(source_root, bundle.metadata["source_sha"])
            except Exception:
                bundle.fail("candidate_source_identity_mismatch")
            filters = bundle.metadata.get("filters") or {}
            bundle._active_candidate_root = source_root
            try:
                response = await dashboard_v2_routes._compute_dashboard_v2(
                    read_db, legacy, user={"id": bundle.owner, "role": "owner"},
                    from_date=bundle.metadata["from_date"], to_date=bundle.metadata["to_date"],
                    payment_methods=filters.get("payment_methods"), shipping_companies=filters.get("shipping_companies"),
                    report_statuses=filters.get("report_statuses"), include_month_kpis=False,
                    include_product_rows=False, include_account_results=False, persist_settings=False)
            finally:
                bundle._active_candidate_root = None
            try:
                guard.clean_source(source_root, bundle.metadata["source_sha"])
            except Exception:
                bundle.fail("candidate_source_changed_during_replay")
            return response
    result = None
    error_type = None
    execution_started_at = datetime.now(timezone.utc).isoformat()
    try:
        with no_network(bundle):
            result = await calculator(db)
    except Exception as error:
        error_type = type(error).__name__
    execution_completed_at = datetime.now(timezone.utc).isoformat()
    complete = (error_type is None and not bundle.gaps and not audit.blocked_operations
                and not audit.read_error_types and not audit.capture_error_types)
    return {
        "source_sha": bundle.metadata["source_sha"], "capture_kind": bundle.capture_kind,
        "bundle_content_sha256": bundle.bundle_content_sha256,
        "input_file_sha256": bundle.input_file_sha256,
        "capture_receipt_bound": bundle.capture_receipt_bound,
        "execution_started_at": execution_started_at, "execution_completed_at": execution_completed_at,
        "calculator_kind": calculator_kind,
        "atomic_snapshot": bundle.metadata["atomic_snapshot"], "candidate_execution_complete": complete,
        "independent_acceptance": False, "production_equivalence_verified": False,
        "engine": bundle.engine, "engine_provenance": deepcopy(bundle.engine_provenance), "error_type": error_type,
        "gap_counts": dict(bundle.gaps), "read_error_types": dict(audit.read_error_types),
        "blocked_operations": dict(audit.blocked_operations), "writes_blocked": audit.writes_blocked,
        "candidate": guard.compact_response(result) if isinstance(result, dict) else None,
        "comparison_aggregates": comparison_aggregates(result),
        "legacy": guard.compact_response(legacy_result) if isinstance(legacy_result, dict) else None,
        "requests": bundle.requests, "read_audit": audit.reads,
        "query_evaluations": bundle.query_evaluations,
        "query_limit_review_required": any(item.get("result_limit_review_required") for item in bundle.query_evaluations),
        "field_elisions": bundle.field_elisions,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--checkout", required=True, type=Path)
    parser.add_argument("--expected-source", required=True)
    parser.add_argument("--expected-worker-sha256")
    parser.add_argument("--expected-file-sha256")
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    try:
        source = guard.clean_source(args.checkout.resolve(strict=True), args.expected_source)
        bundle = load_private_bundle(args.bundle, source, expected_worker_sha256=args.expected_worker_sha256,
                                     expected_file_sha256=args.expected_file_sha256)
        sys.path.insert(0, str(args.checkout.resolve() / "backend"))
        sys.dont_write_bytecode = True
        logging.disable(logging.CRITICAL)
        with redirect_stdout(guard.SilentOutput()), redirect_stderr(guard.SilentOutput()):
            guard.block_environment_loading()
            result = asyncio.run(replay(bundle))
        guard.clean_source(args.checkout.resolve(), source)
        if args.output_dir.resolve().is_relative_to(args.checkout.resolve()):
            raise EvidenceGap("output_must_be_outside_checkout")
        _, digest = guard.write_private_export(args.output_dir, result)
        print(json.dumps({key: result[key] for key in (
            "source_sha", "capture_kind", "atomic_snapshot", "candidate_execution_complete",
            "independent_acceptance", "production_equivalence_verified", "engine", "error_type",
            "gap_counts", "read_error_types", "blocked_operations", "writes_blocked")}
            | {"private_output_sha256": digest}, ensure_ascii=False))
        return 0 if result["candidate_execution_complete"] else 2
    except Exception as error:
        print(json.dumps({"candidate_execution_complete": False, "independent_acceptance": False,
                          "error_type": type(error).__name__,
                          "reason": error.code if isinstance(error, EvidenceGap) else "private_replay_failed"}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
