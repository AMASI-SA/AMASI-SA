"""Lossless overflow storage with bounded, immutable owner-scoped BSON pages.

Only the existing owner revision publishes references. Staging a page cannot
apply a financial operation, and old revisions keep their immutable pages.
"""
import re
import os
import zlib
from hashlib import sha256

from bson import BSON, decode as decode_bson
from bson.errors import InvalidBSON

from operational_balance_archive import ArchiveError, CapacityError, SNAPSHOT, _checkpoint, _prepare_read

PAGED = "paged_operational_state_v1"
VALUE_MARK = {"stored_in_paged_operational_state_v1": True}
# Old financial readers reject this packet version instead of interpreting
# an externally stored value as an empty ledger during a rolling publication.
OLD_READER_GUARD = {"version": 2, "paged_operational_state": True}
FORMAT_PROJECTION = {PAGED: 1, "owner_id": 1,
                     SNAPSHOT + ".version": 1, SNAPSHOT + ".paged_operational_state": 1}
CHUNK_BYTES = 256 * 1024
FANOUT = 64
KINDS = frozenset({"state_leaf_v1", "state_index_v1"})
LEGACY_CLAIM = "legacy_movement_scope_v1"
_PATH = re.compile(r"(?:engine\.)?[A-Za-z_][A-Za-z0-9_]*\Z")
_KEY = re.compile(r"[0-9a-f]{64}\Z")
_INLINE_FIELDS = frozenset({"_id", "owner_id", "revision", "status", "started_at",
                           "salary_contract_revision", "employee_finance_notification_pending_active",
                           "ad_funding"})  # Bounded funding configuration remains server-projectable.


def writes_enabled():
    """Activate only after the read-compatible release has been verified."""
    return os.environ.get("OPERATIONAL_STATE_PAGES_WRITE_ENABLED", "").strip().lower() == "true"


def _marked(value):
    return isinstance(value, dict) and set(value) == set(VALUE_MARK) and value[next(iter(VALUE_MARK))] is True


def _reader_guard(value):
    return (isinstance(value, dict) and set(value) == set(OLD_READER_GUARD)
            and type(value.get("version")) is int and value["version"] == 2
            and value.get("paged_operational_state") is True)


def storage_fields(owner, stored):
    """Validate the compact format header before choosing a storage reader.

    A projected external marker is not legacy financial data. Callers must
    retain FORMAT_PROJECTION (or the full packet) so a missing manifest cannot
    erase a receipt, salary guard, or saved statement acceptance.
    """
    packet = stored.get(SNAPSHOT)
    if PAGED in stored:
        if stored.get("owner_id") != owner or not _reader_guard(packet):
            raise ArchiveError("immutable state compatibility guard missing")
        return metadata(owner, stored)["fields"]
    engine = stored.get("engine")
    marked = any(_marked(value) for value in stored.values()) or (
        isinstance(engine, dict) and any(_marked(value) for value in engine.values()))
    if (marked or isinstance(packet, dict) and
            (packet.get("version") == 2 or "paged_operational_state" in packet)):
        raise ArchiveError("missing immutable state manifest")
    return {}


def format_projection(projection):
    """Add only compact format fields without parent/child path collisions."""
    columns = dict(projection)
    for path in FORMAT_PROJECTION:
        if any(rule != 0 and (path == key or path.startswith(key + "."))
               for key, rule in columns.items()):
            continue
        # Fetch the complete manifest if the caller selected one of its
        # children. The original projection is reapplied after validation.
        columns = {key: rule for key, rule in columns.items() if not key.startswith(path + ".")}
        columns[path] = 1
    return columns


def _key(document):
    return sha256(BSON.encode({k: v for k, v in document.items() if k != "_id"})).hexdigest()


def _document(owner, path, **body):
    result = {"owner_id": owner, "path": path, **body}
    return {"_id": _key(result), **result}


def is_page(document):
    return isinstance(document, dict) and document.get("kind") in KINDS


def legacy_claim_key(actor, request):
    return sha256(BSON.encode({"kind": LEGACY_CLAIM, "actor_id": actor, "request_id": request})).hexdigest()


def validate_legacy_claim(row):
    if (not isinstance(row, dict) or set(row) != {"_id", "kind", "owner_id", "actor_id", "request_id"}
            or row["kind"] != LEGACY_CLAIM
            or any(not isinstance(row[k], str) or not row[k] for k in ("owner_id", "actor_id", "request_id"))
            or row["_id"] != legacy_claim_key(row["actor_id"], row["request_id"])):
        raise ArchiveError("invalid legacy movement scope proof")
    return row


def validate_document(document, owner, path):
    _checkpoint()
    if (not is_page(document) or document.get("owner_id") != owner or document.get("path") != path
            or not isinstance(path, str) or not _PATH.fullmatch(path)
            or not isinstance(document.get("_id"), str) or not _KEY.fullmatch(document["_id"])
            or document["_id"] != _key(document)
            or type(document.get("offset")) is not int or document["offset"] < 0
            or type(document.get("size")) is not int or document["size"] <= 0):
        raise ArchiveError("invalid immutable state page")
    common = {"_id", "owner_id", "path", "kind", "offset", "size"}
    if document["kind"] == "state_leaf_v1":
        if (set(document) != common | {"sha256", "data"} or document["size"] > CHUNK_BYTES
                or not isinstance(document["data"], bytes)
                or len(document["data"]) > CHUNK_BYTES + 2048
                or not isinstance(document["sha256"], str) or not _KEY.fullmatch(document["sha256"])):
            raise ArchiveError("invalid immutable state leaf")
    elif (set(document) != common | {"leaves", "refs"}
          or type(document.get("leaves")) is not int or document["leaves"] <= 1
          or not isinstance(document.get("refs"), list) or not 2 <= len(document["refs"]) <= FANOUT):
        raise ArchiveError("invalid immutable state index")
    return document


def _reference(document):
    return {"id": document["_id"], "size": document["size"],
            "leaves": document.get("leaves", 1)}


def _valid_reference(ref):
    return (isinstance(ref, dict) and set(ref) == {"id", "size", "leaves"}
            and isinstance(ref["id"], str) and _KEY.fullmatch(ref["id"])
            and type(ref["size"]) is int and ref["size"] > 0
            and type(ref["leaves"]) is int and 0 < ref["leaves"] <= ref["size"])


def _metadata(owner, fields):
    body = {"version": 1, "fields": {path: fields[path] for path in sorted(fields)}}
    return {**body, "sha256": sha256(BSON.encode({"owner_id": owner, **body})).hexdigest()}


def metadata(owner, stored):
    meta = stored.get(PAGED)
    if (not isinstance(meta, dict) or type(meta.get("version")) is not int or meta["version"] != 1
            or not isinstance(meta.get("fields"), dict) or not meta["fields"]
            or any(not isinstance(path, str) or not _PATH.fullmatch(path)
                   or path in _INLINE_FIELDS or not _valid_reference(ref)
                   for path, ref in meta["fields"].items())
            or meta != _metadata(owner, meta["fields"])):
        raise ArchiveError("invalid immutable state manifest")
    return meta


def prepare_value_replacement(owner, stored, path, value, limit):
    """Pure revision-fenced storage plan for an already externalized slot."""
    if stored.get("owner_id") != owner or stored.get("_id") != owner:
        raise ArchiveError("immutable state replacement owner mismatch")
    fields = dict(metadata(owner, stored)["fields"])
    if path not in fields:
        raise ArchiveError("immutable state replacement requires an existing slot")
    ref, pages = _encode(owner, path, value, limit)
    fields[path] = ref
    return _metadata(owner, fields), pages


def _get(state, path):
    if path.startswith("engine."):
        return state.get("engine", {}).get(path[7:])
    return state.get(path)


def _put(state, path, value):
    if path.startswith("engine."):
        state.setdefault("engine", {})[path[7:]] = value
    else:
        state[path] = value


def _encode(owner, path, value, limit):
    raw = BSON.encode({"value": value})
    step = min(CHUNK_BYTES, max(128, limit // 4))
    fanout = min(FANOUT, max(2, limit // 512))
    pages, level = [], []
    for offset in range(0, len(raw), step):
        _checkpoint()
        part = raw[offset:offset + step]
        page = _document(owner, path, kind="state_leaf_v1", offset=offset, size=len(part),
                         sha256=sha256(part).hexdigest(), data=zlib.compress(part, level=1))
        if len(BSON.encode(page)) > limit:
            raise CapacityError("immutable page envelope capacity")
        pages.append(page)
        level.append(page)
    while len(level) > 1:
        following = []
        for start in range(0, len(level), fanout):
            _checkpoint()
            group = level[start:start + fanout]
            if len(group) == 1:
                following.append(group[0])
                continue
            page = _document(owner, path, kind="state_index_v1", offset=group[0]["offset"],
                             size=sum(row["size"] for row in group),
                             leaves=sum(row.get("leaves", 1) for row in group),
                             refs=[_reference(row) for row in group])
            if len(BSON.encode(page)) > limit:
                raise CapacityError("immutable index envelope capacity")
            pages.append(page)
            following.append(page)
        level = following
    return _reference(level[0]), pages


def prepare(owner, raw, before, after, limit):
    """Pure fallback: move values to bounded pages, never raise existing limits."""
    from operational_balance_archive import MARKER, SNAPSHOT
    _checkpoint()
    if after.get("owner_id") != owner or before.get("owner_id") != owner:
        raise ArchiveError("immutable state owner mismatch")
    old = metadata(owner, raw)["fields"] if PAGED in raw else {}
    if PAGED in raw or MARKER in raw:
        prefix = before.get("engine", {}).get("audit", [])
        if MARKER in raw and PAGED not in raw:
            prefix = prefix[:raw[MARKER]['count']]
        if after.get("engine", {}).get("audit", [])[:len(prefix)] != prefix:
            raise ArchiveError("immutable reconciliation audit changed")
    head = {**after, "engine": dict(after.get("engine", {}))}
    fields, pages = {}, []
    candidates = {key: value for key, value in after.items()
                  if key not in _INLINE_FIELDS | {"engine", PAGED, SNAPSHOT} and _PATH.fullmatch(key)}
    candidates.update({"engine." + key: value for key, value in after.get("engine", {}).items()
                       if key != "as_of" and _PATH.fullmatch("engine." + key)})
    # Small revision fences, activity flags and configuration scalars remain
    # queryable/updateable by their existing narrowly authorized writers.
    candidates = {path: value for path, value in candidates.items()
                  if path in old or len(BSON.encode({"v": value})) >= 1024}
    ordered = sorted(candidates, key=lambda path: (path in old, len(BSON.encode({"v": candidates[path]}))), reverse=True)
    for path in ordered:
        _checkpoint()
        if path not in old and fields and len(BSON.encode(head)) <= limit:
            break
        ref, staged = _encode(owner, path, candidates[path], limit)
        fields[path] = ref
        # The old root already proves durability of an identical immutable
        # tree. A new payment must not restage an unchanged financial snapshot.
        if ref != old.get(path):
            pages.extend(staged)
        _put(head, path, dict(VALUE_MARK))
        head[PAGED] = _metadata(owner, fields)
        head[SNAPSHOT] = dict(OLD_READER_GUARD)
    if not fields or len(BSON.encode(head)) > limit:
        raise CapacityError("operational state capacity")
    if "movements" in fields and "movements" not in old:
        seen = set()
        for item in before.get("movements", []):
            actor, request = item.get("actor_id"), item.get("request_id")
            if not isinstance(actor, str) or not actor or not isinstance(request, str) or not request:
                continue
            key = legacy_claim_key(actor, request)
            if key not in seen:
                pages.append({"_id": key, "kind": LEGACY_CLAIM, "owner_id": owner,
                              "actor_id": actor, "request_id": request})
                seen.add(key)
    return head, pages


def _decode_leaf(row):
    try:
        decoder = zlib.decompressobj()
        part = decoder.decompress(row["data"], row["size"] + 1)
        if (len(part) != row["size"] or not decoder.eof or decoder.unused_data
                or sha256(part).hexdigest() != row["sha256"]):
            raise ArchiveError("incomplete immutable state leaf")
        return part
    except zlib.error as exc:
        raise ArchiveError("unreadable immutable state leaf") from exc


def _validate_prefetched_group(raw_rows, codec, owner, path, group):
    """Validate every returned page and leaf before exposing the ordered group."""
    decoded = []
    for raw, (ref, expected_offset) in zip(raw_rows, group, strict=True):
        _checkpoint()
        try:
            row = BSON(raw).decode(codec_options=codec) if raw is not None else None
        except InvalidBSON as exc:
            raise ArchiveError("unreadable immutable state page") from exc
        row = validate_document(row, owner, path)
        if row["offset"] != expected_offset or _reference(row) != ref:
            raise ArchiveError("immutable state reference mismatch")
        decoded.append((row, _decode_leaf(row) if row["kind"] == "state_leaf_v1" else None))
        _checkpoint()
    return decoded


async def _read_prefetched_group(capability, owner, path, group):
    """Bounded raw reads using the already reviewed refresh-only capability."""
    import asyncio
    from operational_audit_prefetch import _read_raw, MAX_PREFETCH_BYTES
    from operational_financial_activity_runtime import join_task, prepare_in_thread

    collection, codec = capability
    tasks = [asyncio.create_task(_read_raw(collection, owner, ref)) for ref, _ in group]
    raw_rows = []
    try:
        for task in tasks:
            raw_rows.append(await asyncio.shield(task))
        if sum(len(raw) for raw in raw_rows if raw is not None) > MAX_PREFETCH_BYTES:
            raise ArchiveError("immutable state prefetch capacity")
        return await prepare_in_thread(_validate_prefetched_group, raw_rows, codec,
                                       owner, path, group)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        # Join admitted socket/executor reads before releasing the lease.
        await join_task(asyncio.gather(*tasks, return_exceptions=True))


async def _read_value(db, owner, path, root):
    from operational_balance_archive import AUDIT_PAGES
    from operational_demand_refresh import checkpoint, demand_context
    from operational_audit_prefetch import _collection, PREFETCH_PAGES
    context = demand_context()
    visible = context is not None and context.db is db and context.owner == owner
    # Only the exact ordinary Motor refresh lease can use read-ahead.
    # Transactional and opaque adapters retain their sequential path.
    capability = _collection(db, owner) if visible else None
    pending, parts, seen = [(root, 0)], [], set()
    position = leaves = reads = 0
    while pending:
        _checkpoint()
        group = [pending.pop()]
        # Never prefetch across an unexpanded index. Preserve depth-first order.
        if capability is not None and _valid_reference(group[0][0]) and group[0][0]["leaves"] == 1:
            while (pending and len(group) < PREFETCH_PAGES
                   and _valid_reference(pending[-1][0]) and pending[-1][0]["leaves"] == 1):
                group.append(pending.pop())
        for ref, _ in group:
            if not _valid_reference(ref) or ref["id"] in seen:
                raise ArchiveError("invalid immutable state reference")
            seen.add(ref["id"])
        if capability is not None:
            await checkpoint()
            decoded = await _read_prefetched_group(capability, owner, path, group)
            await checkpoint()
        else:
            if visible and reads % 8 == 0:
                await checkpoint()
            ref, expected_offset = group[0]
            row = await db[AUDIT_PAGES].find_one({"_id": ref["id"], "owner_id": owner})
            row = await _prepare_read(validate_document, row, owner, path)
            if row["offset"] != expected_offset or _reference(row) != ref:
                raise ArchiveError("immutable state reference mismatch")
            part = await _prepare_read(_decode_leaf, row) if row["kind"] == "state_leaf_v1" else None
            decoded = [(row, part)]
        reads += len(group)
        for (ref, expected_offset), (row, part) in zip(group, decoded, strict=True):
            _checkpoint()
            if row["kind"] == "state_leaf_v1":
                if position != expected_offset:
                    raise ArchiveError("immutable state order mismatch")
                parts.append(part)
                position += len(part)
                leaves += 1
            else:
                offset, children = expected_offset, []
                for child in row["refs"]:
                    if not _valid_reference(child):
                        raise ArchiveError("invalid immutable state child")
                    children.append((child, offset))
                    offset += child["size"]
                if (offset != expected_offset + ref["size"]
                        or sum(child["leaves"] for child in row["refs"]) != ref["leaves"]):
                    raise ArchiveError("incomplete immutable state index")
                pending.extend(reversed(children))
    if position != root["size"] or leaves != root["leaves"]:
        raise ArchiveError("incomplete immutable state value")
    if visible:
        await checkpoint()
    def decode():
        _checkpoint()
        try:
            value = decode_bson(b"".join(parts))
        except InvalidBSON as exc:
            raise ArchiveError("unreadable immutable BSON state") from exc
        if set(value) != {"value"}:
            raise ArchiveError("invalid immutable BSON envelope")
        _checkpoint()
        return value["value"]
    return await _prepare_read(decode)

async def hydrate(db, owner, stored, *, selected=None, require_markers=()):
    """Restore full state or explicit projection roots before financial decoding."""
    fields = storage_fields(owner, stored)
    if PAGED not in stored:
        return stored
    result = {**stored, "engine": dict(stored.get("engine", {}))}
    for path in require_markers:
        if path in fields and not _marked(_get(stored, path)):
            raise ArchiveError("immutable state marker mismatch")
    for path, ref in fields.items():
        wanted = selected is None or any(path == key or path.startswith(key + ".")
                                         or key.startswith(path + ".") for key in selected)
        if not wanted:
            continue
        if (selected is None or path in require_markers) and not _marked(_get(stored, path)):
            raise ArchiveError("immutable state marker mismatch")
        _put(result, path, await _read_value(db, owner, path, ref))
    result.pop(PAGED, None)
    del result[SNAPSHOT]
    return result


_MISSING = object()


def _project_path(value, parts):
    if not parts:
        return value
    if isinstance(value, list):
        return [r if r is not _MISSING else {} for r in
                (_project_path(item, parts) for item in value)]
    if not isinstance(value, dict) or parts[0] not in value:
        return _MISSING
    original = value[parts[0]]
    child = _project_path(original, parts[1:])
    if child is _MISSING and isinstance(original, dict):
        child = {}
    return {parts[0]: child} if child is not _MISSING else _MISSING


def _merge_projection(left, right):
    if isinstance(left, dict) and isinstance(right, dict):
        result = dict(left)
        for key, value in right.items():
            result[key] = _merge_projection(result[key], value) if key in result else value
        return result
    if isinstance(left, list) and isinstance(right, list) and len(left) == len(right):
        return [_merge_projection(a, b) for a, b in zip(left, right)]
    return right


def _remove_path(value, parts):
    if isinstance(value, list):
        return [_remove_path(item, parts) for item in value]
    if not isinstance(value, dict) or parts[0] not in value:
        return value
    result = dict(value)
    if len(parts) == 1:
        result.pop(parts[0], None)
    else:
        result[parts[0]] = _remove_path(result[parts[0]], parts[1:])
    return result


def _project_value(value, projection):
    """Preserve the existing read boundary after hydrating an external value."""
    if projection is None:
        return value
    included = {key: rule for key, rule in projection.items() if key != "_id" and rule != 0}
    if not included:
        result = value
        for key, rule in projection.items():
            if rule == 0:
                result = _remove_path(result, key.split("."))
        return result
    result = {"_id": value["_id"]} if projection.get("_id", 1) and "_id" in value else {}
    for key, rule in included.items():
        fragment = _project_path(value, key.split("."))
        if fragment is _MISSING:
            continue
        if isinstance(rule, dict):
            # Bounded metadata includes nested array slices. Only dictionary
            # parents and the existing scalar root predicates are supported.
            items = value
            for part in key.split("."):
                items = items.get(part, _MISSING) if isinstance(items, dict) else _MISSING
            if items is _MISSING:
                raise ArchiveError("unsupported immutable state projection")
            if set(rule) == {"$elemMatch"} and isinstance(rule["$elemMatch"], dict):
                if "." in key or not isinstance(items, list):
                    raise ArchiveError("unsupported immutable state projection")
                query = rule["$elemMatch"]
                if any(isinstance(v, dict) or k.startswith("$") for k, v in query.items()):
                    raise ArchiveError("unsupported immutable state array predicate")
                found = next((row for row in items if isinstance(row, dict)
                              and all(row.get(k) == v for k, v in query.items())), _MISSING)
                if found is _MISSING:
                    continue
                fragment = {key: [found]}
            elif set(rule) == {"$slice"} and type(rule["$slice"]) is int:
                n = rule["$slice"]
                # Mongo leaves a non-array field unchanged; its consumer then
                # applies the existing schema validation instead of hiding it.
                fragment = (items[:n] if n >= 0 else items[n:]) if isinstance(items, list) else items
                for part in reversed(key.split(".")):
                    fragment = {part: fragment}
            else:
                raise ArchiveError("unsupported immutable state array projection")
        result = _merge_projection(result, fragment)
    return result


async def _restore_view(db, owner, stored, projection):
    if stored is None:
        return None
    paths = storage_fields(owner, stored)
    if PAGED not in stored:
        # Mongo has already applied business predicates/slices, including its
        # empty-parent behavior. Remove only injected format metadata rather
        # than reinterpret a legacy projection or fetch its packet payload.
        if projection is not None and any(k != "_id" and v != 0 for k, v in projection.items()):
            result = dict(stored)
            if not projection.get("owner_id"):
                result.pop("owner_id", None)
            if SNAPSHOT in result and not projection.get(SNAPSHOT):
                packet_fields = {key[len(SNAPSHOT) + 1:]: rule for key, rule in projection.items()
                                 if key.startswith(SNAPSHOT + ".") and rule != 0}
                if packet_fields:
                    result[SNAPSHOT] = _project_value(result[SNAPSHOT], {"_id": 0, **packet_fields})
                else:
                    result.pop(SNAPSHOT, None)
            return result
        return await _prepare_read(_project_value, stored, projection)
    inclusion = projection is not None and any(k != "_id" and v != 0 for k, v in projection.items())
    if projection is None:
        selected = None
        required = set(paths)
    elif inclusion:
        selected = {key for key, rule in projection.items() if rule != 0}
        required = {path for path in paths if any(rule == 1 and
                    (path == key or path.startswith(key + ".")) for key, rule in projection.items())}
    else:
        excluded = {key for key, rule in projection.items() if rule == 0}
        selected = {path for path in paths if not any(path == key or path.startswith(key + ".") for key in excluded)}
        required = set(selected)
    restored = await hydrate(db, owner, stored, selected=selected, require_markers=required)
    return await _prepare_read(_project_value, restored, projection)


async def _read_view(db, query, projection=None, **kwargs):
    """Owner-bound read with the same projection for both storage versions."""
    owner = query.get("owner_id") or query.get("_id")
    if not isinstance(owner, str) or not owner or query.get("_id") != owner:
        raise ArchiveError("immutable state view requires an exact owner")
    collection = db["operational_balance_states_v1"]
    # These fences are never externalized. Keep metadata-only callers' exact
    # projection and avoid acquiring any financial storage capability.
    if (projection and any(rule == 1 for rule in projection.values())
            and all(rule == 1 or key == "_id" and rule == 0
                           for key, rule in projection.items())
            and set(projection) <= (_INLINE_FIELDS - {'ad_funding'}) | {"engine.as_of"}):
        return await collection.find_one(query, projection, **kwargs)
    columns = None if projection is None else dict(projection)
    inclusion = columns is not None and any(k != "_id" and v != 0 for k, v in columns.items())
    separate_header = False
    if inclusion:
        columns = format_projection(columns)
    elif columns is not None:
        # Exclusion projections already contain the format header unless the
        # caller explicitly removes it. Do not convert them to mixed Mongo
        # projections or fetch a full legacy packet just to obtain two flags.
        columns.pop("owner_id", None)
        separate_header = any(rule == 0 and any(path == key or path.startswith(key + ".")
            for path in FORMAT_PROJECTION if path != "owner_id") for key, rule in columns.items())
        if separate_header:
            columns.pop("revision", None)
    stored = (await collection.find_one(query, **kwargs) if columns is None
              else await collection.find_one(query, columns, **kwargs))
    if stored is not None and separate_header:
        if type(stored.get("revision")) is not int:
            raise ArchiveError("immutable state revision missing")
        header = await collection.find_one({**query, "revision": stored["revision"]},
            {"_id": 0, "revision": 1, **FORMAT_PROJECTION}, **kwargs)
        if header is None:
            raise ArchiveError("immutable state changed during format read")
        stored = _merge_projection(stored, header)
    return await _restore_view(db, owner, stored, projection)


async def read_view(db, query, projection=None, **kwargs):
    try:
        return await _read_view(db, query, projection, **kwargs)
    except ArchiveError:
        from operational_balance_store import fail
        fail("operational_audit_archive_invalid", "تعذر التحقق من اكتمال السجل المالي المحفوظ", 503)


async def hydrate_view(db, owner, stored, *, projection):
    """Restore a previously bounded API cursor projection with fixed errors."""
    try:
        return await _restore_view(db, owner, stored, projection)
    except ArchiveError:
        from operational_balance_store import fail
        fail("operational_audit_archive_invalid", "تعذر التحقق من اكتمال السجل المالي المحفوظ", 503)
