"""Lossless overflow storage with bounded, immutable owner-scoped BSON pages.

Only the existing owner revision publishes references. Staging a page cannot
apply a financial operation, and old revisions keep their immutable pages.
"""
import re
import zlib
from hashlib import sha256

from bson import BSON, decode as decode_bson
from bson.errors import InvalidBSON

from operational_balance_archive import ArchiveError, CapacityError, _checkpoint, _prepare_read

PAGED = "paged_operational_state_v1"
VALUE_MARK = {"stored_in_paged_operational_state_v1": True}
# Old financial readers reject this packet version instead of interpreting
# an externally stored value as an empty ledger during a rolling publication.
OLD_READER_GUARD = {"version": 2, "paged_operational_state": True}
CHUNK_BYTES = 256 * 1024
FANOUT = 64
KINDS = frozenset({"state_leaf_v1", "state_index_v1"})
_PATH = re.compile(r"(?:engine\.)?[A-Za-z_][A-Za-z0-9_]*\Z")
_KEY = re.compile(r"[0-9a-f]{64}\Z")
_IDENTITY = frozenset({"_id", "owner_id", "revision", "status", "started_at"})


def _key(document):
    return sha256(BSON.encode({k: v for k, v in document.items() if k != "_id"})).hexdigest()


def _document(owner, path, **body):
    result = {"owner_id": owner, "path": path, **body}
    return {"_id": _key(result), **result}


def is_page(document):
    return isinstance(document, dict) and document.get("kind") in KINDS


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
                   or path in _IDENTITY or not _valid_reference(ref)
                   for path, ref in meta["fields"].items())
            or meta != _metadata(owner, meta["fields"])):
        raise ArchiveError("invalid immutable state manifest")
    return meta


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
    from operational_balance_archive import SNAPSHOT
    _checkpoint()
    old = metadata(owner, raw)["fields"] if PAGED in raw else {}
    if "engine.audit" in old:
        prefix = before.get("engine", {}).get("audit", [])
        if after.get("engine", {}).get("audit", [])[:len(prefix)] != prefix:
            raise ArchiveError("immutable reconciliation audit changed")
    head = {**after, "engine": dict(after.get("engine", {}))}
    fields, pages = {}, []
    candidates = {key: value for key, value in after.items()
                  if key not in _IDENTITY | {"engine", PAGED, SNAPSHOT} and _PATH.fullmatch(key)}
    candidates.update({"engine." + key: value for key, value in after.get("engine", {}).items()
                       if key != "as_of" and _PATH.fullmatch("engine." + key)})
    ordered = sorted(candidates, key=lambda path: (path in old, len(BSON.encode({"v": candidates[path]}))), reverse=True)
    for path in ordered:
        _checkpoint()
        if path not in old and fields and len(BSON.encode(head)) <= limit:
            break
        ref, staged = _encode(owner, path, candidates[path], limit)
        fields[path] = ref
        pages.extend(staged)
        _put(head, path, dict(VALUE_MARK))
        head[PAGED] = _metadata(owner, fields)
        head[SNAPSHOT] = dict(OLD_READER_GUARD)
    if not fields or len(BSON.encode(head)) > limit:
        raise CapacityError("operational state capacity")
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


async def _read_value(db, owner, path, root):
    from operational_balance_archive import AUDIT_PAGES
    from operational_demand_refresh import checkpoint, demand_context
    context = demand_context()
    visible = context is not None and context.db is db and context.owner == owner
    pending, parts, seen = [(root, 0)], [], set()
    position = leaves = reads = 0
    while pending:
        _checkpoint()
        ref, expected_offset = pending.pop()
        if not _valid_reference(ref) or ref["id"] in seen:
            raise ArchiveError("invalid immutable state reference")
        seen.add(ref["id"])
        if visible and reads % 8 == 0:
            await checkpoint()
        row = await db[AUDIT_PAGES].find_one({"_id": ref["id"], "owner_id": owner})
        row = await _prepare_read(validate_document, row, owner, path)
        reads += 1
        if (row["offset"] != expected_offset or _reference(row) != ref):
            raise ArchiveError("immutable state reference mismatch")
        if row["kind"] == "state_leaf_v1":
            if position != expected_offset:
                raise ArchiveError("immutable state order mismatch")
            part = await _prepare_read(_decode_leaf, row)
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


async def hydrate(db, owner, stored, *, selected=None):
    """Restore full state or explicit projection roots before financial decoding."""
    from operational_balance_archive import SNAPSHOT
    if PAGED not in stored:
        if stored.get(SNAPSHOT) == OLD_READER_GUARD:
            raise ArchiveError("missing immutable state manifest")
        return stored
    if stored.get("owner_id") != owner:
        raise ArchiveError("immutable state owner mismatch")
    meta = metadata(owner, stored)
    result = {**stored, "engine": dict(stored.get("engine", {}))}
    for path, ref in meta["fields"].items():
        wanted = selected is None or any(path == key or path.startswith(key + ".")
                                         or key.startswith(path + ".") for key in selected)
        if not wanted:
            continue
        if selected is None and _get(stored, path) != VALUE_MARK:
            raise ArchiveError("immutable state marker mismatch")
        _put(result, path, await _read_value(db, owner, path, ref))
    result.pop(PAGED, None)
    if result.get(SNAPSHOT) != OLD_READER_GUARD:
        raise ArchiveError("immutable state compatibility guard missing")
    del result[SNAPSHOT]
    return result
