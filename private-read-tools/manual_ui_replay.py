#!/usr/bin/env python3
"""Strict PRIVATE manual-UI bundle replay. Never connects to Mongo or a provider.

This is a diagnostic candidate execution, not independent financial acceptance.
Input is a versioned, explicitly complete set of query slices, not a Mongo
snapshot. Keep input/output in the private Emergent project, outside Git.
"""
from __future__ import annotations

import argparse
import ast
import asyncio
from collections import Counter
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from copy import deepcopy
from datetime import datetime
import hashlib
import inspect
import json
import logging
from pathlib import Path
import re
import socket
import stat
import sys

from bson import json_util
from bson.json_util import CANONICAL_JSON_OPTIONS
import mongomock

import run_readonly as guard


AUTH_SETTINGS_CONSUMER_AST = "0e19d69114e6fcdd9e33c417bab8137a68914b7b92c964848a150883e5a3f4e6"


class EvidenceGap(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def canonical(value):
    return json_util.dumps(value, json_options=CANONICAL_JSON_OPTIONS, sort_keys=True,
                           ensure_ascii=False, separators=(",", ":"))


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
    def __init__(self, value, expected_source):
        self.gaps = Counter()
        self.requests = []
        self.field_elisions = []
        self._active_candidate_root = None
        self._slices = {}
        self._client = mongomock.MongoClient()
        self.metadata = deepcopy(value.get("metadata") or {})
        self.owner = self.metadata.get("owner_id")
        if (type(value.get("schema_version")) is not int or value["schema_version"] != 1
                or not isinstance(self.owner, str)
                or not self.owner.strip() or self.owner != self.owner.strip()
                or self.metadata.get("source_sha") != expected_source
                or not re.fullmatch(r"[0-9a-f]{40}", expected_source)):
            self.fail("bundle_identity_invalid")
        if (self.metadata.get("capture_kind") != "manual_ui_documents"
                or self.metadata.get("atomic_snapshot") is not False
                or self.metadata.get("timezone") != "Asia/Riyadh"):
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

    def fail(self, code):
        self.gaps[code] += 1
        raise EvidenceGap(code)

    def _load_slice(self, name, item):
        if not isinstance(item, dict):
            self.fail("bundle_slice_invalid")
        scope = item.get("scope")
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
            try:
                text = json.dumps(record["value"], allow_nan=False)
                row = json_util.loads(text) if encoding == "canonical_extended_json" else json.loads(text)
            except (TypeError, ValueError, OverflowError):
                self.fail("bundle_document_encoding_invalid")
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
            "fingerprint": hashlib.sha256(canonical(rows).encode()).hexdigest(),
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
            def __init__(self, cursor, item):
                self.cursor, self.item = cursor, item
            def sort(self, key_or_list, direction=None):
                keys = [key_or_list] if isinstance(key_or_list, str) else [pair[0] for pair in key_or_list]
                if any(intersects(path, key) for path in self.item["unknown"] for key in keys):
                    bundle.fail("sort_field_type_unknown")
                bundle.checked(lambda: self.cursor.sort(key_or_list, direction) if direction is not None else self.cursor.sort(key_or_list))
                return self
            def limit(self, value):
                bundle.checked(lambda: self.cursor.limit(value))
                return self
            def skip(self, value):
                bundle.checked(lambda: self.cursor.skip(value))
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
                        break
                    except Exception:
                        bundle.fail("query_engine_operation_unsupported")
                return deepcopy(rows)
            def __aiter__(self):
                return self
            async def __anext__(self):
                try:
                    return deepcopy(next(self.cursor))
                except StopIteration:
                    raise StopAsyncIteration from None
                except Exception:
                    bundle.fail("query_engine_operation_unsupported")
            async def close(self):
                return None

        class Collection:
            def find(self, query, projection=None, **options):
                item = bundle._select(name, query, projection)
                cursor = Cursor(bundle.checked(lambda: item["collection"].find(query, projection)), item)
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
                return Cursor(bundle.checked(lambda: iter(item["collection"].aggregate(pipeline))), item)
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
            setattr(target, name, deny)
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
    try:
        with no_network(bundle):
            result = await calculator(db)
    except Exception as error:
        error_type = type(error).__name__
    complete = (error_type is None and not bundle.gaps and not audit.blocked_operations
                and not audit.read_error_types and not audit.capture_error_types)
    return {
        "source_sha": bundle.metadata["source_sha"], "capture_kind": "manual_ui_documents",
        "calculator_kind": calculator_kind,
        "atomic_snapshot": False, "candidate_execution_complete": complete,
        "independent_acceptance": False, "production_equivalence_verified": False,
        "engine": "mongomock", "error_type": error_type,
        "gap_counts": dict(bundle.gaps), "read_error_types": dict(audit.read_error_types),
        "blocked_operations": dict(audit.blocked_operations), "writes_blocked": audit.writes_blocked,
        "candidate": guard.compact_response(result) if isinstance(result, dict) else None,
        "legacy": guard.compact_response(legacy_result) if isinstance(legacy_result, dict) else None,
        "requests": bundle.requests, "read_audit": audit.reads,
        "field_elisions": bundle.field_elisions,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--checkout", required=True, type=Path)
    parser.add_argument("--expected-source", required=True)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    try:
        source = guard.clean_source(args.checkout.resolve(strict=True), args.expected_source)
        if args.bundle.is_symlink() or stat.S_IMODE(args.bundle.stat().st_mode) != 0o600:
            raise EvidenceGap("bundle_file_must_be_private")
        value = json.loads(args.bundle.read_text())
        bundle = Bundle(value, source)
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
