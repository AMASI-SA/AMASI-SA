"""Bounded, resumable reads of the native immutable archive.

No database write or original accounting capability. Paged BSON values are
consumed record by record using the native owner/hash/offset/leaf validators,
not hydrated into a complete Python list or dictionary. A caller may persist
only projected rows and the byte/ordinal checkpoint, bound to the exact
committed root and revision. No raw BSON bytes belong in a derived copy.
"""
from __future__ import annotations

import json
import struct

from bson import BSON
from bson.errors import InvalidBSON
from operational_balance_archive import ArchiveError, MARKER, _audit_metadata, validated_events
from operational_state_pages import (
    _valid_reference, _reference, _decode_leaf, validate_document,
)
from operational_financial_activity_runtime import prepare_in_thread, preparation_checkpoint
from . import finance_read as reads
from . import finance_order_pages as order_pages
from .finance_projection import alias, project_record, movement_identity_fields, FEE_CHILD_SECTIONS, fee_reference

PAGE_ROWS = 25
MAX_BATCH_PAGES = 64
MAX_BATCH_BYTES = 8 * 1024 * 1024
MAX_RECORD_BYTES = 256 * 1024
MAX_KEY_BYTES = 4096
MAX_PROJECTED_BYTES = 512 * 1024


def invalid():
    raise ArchiveError("invalid native archive batch")


class PagedBytes:
    def __init__(self, db, owner, path, root, deadline):
        if not _valid_reference(root):
            invalid()
        self.db, self.owner, self.path, self.root, self.deadline = db, owner, path, root, deadline
        self.size = root["size"]
        self.pages_read = self.wire_bytes = self.decoded_bytes = 0
        self.indexes = {}
        self.leaf = None

    async def _node(self, ref, offset):
        cached = self.indexes.get(ref["id"])
        if cached is not None:
            if cached["offset"] != offset or _reference(cached) != ref:
                invalid()
            return cached
        if self.pages_read >= MAX_BATCH_PAGES:
            reads.fail("archive_batch_page_capacity", 503)
        row = await reads.bounded_read(self.db[reads.PAGES],
            {"_id": ref["id"], "owner_id": self.owner}, deadline=self.deadline)
        self.pages_read += 1
        def checked():
            validated = validate_document(row, self.owner, self.path)
            if validated["offset"] != offset or _reference(validated) != ref:
                invalid()
            return len(BSON.encode(validated))
        self.wire_bytes += await prepare_in_thread(checked)
        if self.wire_bytes > MAX_BATCH_BYTES:
            reads.fail("archive_batch_wire_capacity", 503)
        if row["kind"] == "state_index_v1":
            self.indexes[ref["id"]] = row
        return row

    async def _leaf_for(self, position):
        if not 0 <= position < self.size:
            invalid()
        if self.leaf is not None:
            start, raw = self.leaf
            if start <= position < start + len(raw):
                return self.leaf
        ref, offset = self.root, 0
        while True:
            preparation_checkpoint()
            row = await self._node(ref, offset)
            if row["kind"] == "state_leaf_v1":
                if not offset <= position < offset + row["size"]:
                    invalid()
                if self.decoded_bytes + row["size"] > MAX_BATCH_BYTES:
                    reads.fail("archive_batch_decoded_capacity", 503)
                raw = await prepare_in_thread(_decode_leaf, row)
                self.decoded_bytes += len(raw)
                self.leaf = (offset, raw)
                return self.leaf
            cursor = offset
            leaves = 0
            selected = None
            for child in row["refs"]:
                if not _valid_reference(child):
                    invalid()
                stop = cursor + child["size"]
                if cursor <= position < stop:
                    selected = child, cursor
                cursor = stop
                leaves += child["leaves"]
            if cursor != offset + ref["size"] or leaves != ref["leaves"] or selected is None:
                invalid()
            ref, offset = selected

    async def read(self, position, size):
        if (type(position) is not int or type(size) is not int or position < 0
                or size < 0 or position + size > self.size or size > MAX_RECORD_BYTES + 8):
            invalid()
        result = bytearray()
        while len(result) < size:
            preparation_checkpoint()
            start, raw = await self._leaf_for(position + len(result))
            local = position + len(result) - start
            take = min(size - len(result), len(raw) - local)
            result.extend(raw[local:local + take])
        return bytes(result)

    def metrics(self):
        return {"native_pages_read": self.pages_read, "native_wire_bytes": self.wire_bytes,
                "native_decoded_bytes": self.decoded_bytes}


class InlineBytes:
    """One selected inline value only; never use this for an entire archive."""
    def __init__(self, raw):
        self.raw = raw
        self.size = len(raw)

    async def read(self, position, size):
        if position < 0 or size < 0 or position + size > self.size or size > MAX_RECORD_BYTES + 8:
            invalid()
        return self.raw[position:position + size]


async def int32(source, pos):
    return struct.unpack("<i", await source.read(pos, 4))[0]


async def cstring(source, start, end):
    parts = bytearray()
    pos = start
    while pos < end and len(parts) <= MAX_KEY_BYTES:
        raw = await source.read(pos, min(128, end - pos, MAX_KEY_BYTES + 1 - len(parts)))
        nul = raw.find(b"\0")
        if nul >= 0:
            parts.extend(raw[:nul])
            try:
                return parts.decode("utf-8"), pos + nul + 1
            except UnicodeDecodeError as exc:
                raise ArchiveError("invalid native BSON key") from exc
        parts.extend(raw)
        pos += len(raw)
    invalid()


# BSON primitive widths, including legacy deprecated values understood by BSON.
_FIXED = {0x01: 8, 0x06: 0, 0x07: 12, 0x08: 1, 0x09: 8, 0x0A: 0,
          0x10: 4, 0x11: 8, 0x12: 8, 0x13: 16, 0x7F: 0, 0xFF: 0}


async def element(source, pos, end):
    if not 0 <= pos < end:
        invalid()
    kind = (await source.read(pos, 1))[0]
    if kind == 0:
        invalid()
    key, payload = await cstring(source, pos + 1, end)
    if kind in _FIXED:
        stop = payload + _FIXED[kind]
    elif kind in {0x03, 0x04, 0x0F}:
        length = await int32(source, payload)
        if length < (14 if kind == 0x0F else 5):
            invalid()
        stop = payload + length
    elif kind in {0x02, 0x0D, 0x0E, 0x0C}:
        length = await int32(source, payload)
        if length < 1:
            invalid()
        stop = payload + 4 + length + (12 if kind == 0x0C else 0)
    elif kind == 0x05:
        length = await int32(source, payload)
        if length < 0:
            invalid()
        stop = payload + 5 + length
    elif kind == 0x0B:
        _, middle = await cstring(source, payload, end)
        _, stop = await cstring(source, middle, end)
    else:
        invalid()
    if not payload <= stop <= end:
        invalid()
    return kind, key, payload, stop


async def container(source, nested=()):
    if source.size < 5 or await int32(source, 0) != source.size:
        invalid()
    kind, key, payload, stop = await element(source, 4, source.size - 1)
    if key != "value" or stop != source.size - 1 or await source.read(stop, 1) != b"\0":
        invalid()
    for name in nested:
        if kind != 0x03 or await source.read(stop - 1, 1) != b"\0":
            return None
        position = payload + 4
        found = None
        while position < stop - 1:
            child = await element(source, position, stop - 1)
            if child[1] == name:
                if found is not None:
                    invalid()
                found = child
            position = child[3]
        if position != stop - 1:
            invalid()
        if found is None:
            return None
        kind, _, payload, stop = found
    if kind not in {0x03, 0x04}:
        return {"readable_shape": False}
    if await int32(source, payload) != stop - payload or await source.read(stop - 1, 1) != b"\0":
        invalid()
    return {"readable_shape": True, "array": kind == 0x04,
            "start": payload + 4, "end": stop - 1}


def decode_element(raw, key):
    if len(raw) > MAX_RECORD_BYTES:
        reads.fail("archive_record_capacity", 503)
    try:
        decoded = BSON(struct.pack("<i", len(raw) + 5) + raw + b"\0").decode()
    except InvalidBSON as exc:
        raise ArchiveError("invalid native BSON record") from exc
    if set(decoded) != {key}:
        invalid()
    return decoded[key]


def project_rows(owner, section, rows, *, array, offset):
    stats = {"visited": 0, "private_fields_omitted": 0, "unsupported_fields_omitted": 0, "redacted_values": 0}
    result = []
    for i, (key, source) in enumerate(rows):
        preparation_checkpoint()
        if section == "provider_fees" and not array and key in FEE_CHILD_SECTIONS and isinstance(source, (dict, list)):
            result.append(fee_reference(owner, key))
            continue
        row = {"index": offset + i} if array else {"key_ref": alias(owner, key)}
        row["value"] = project_record(owner, source, stats)
        if section == "movements":
            if not array:
                reads.fail("movement_identity_invalid", 503)
            movement_identity_fields(owner, source, row)
        result.append(row)
    if len(json.dumps(result, ensure_ascii=True, allow_nan=False).encode()) > MAX_PROJECTED_BYTES:
        reads.fail("archive_projection_page_capacity", 503)
    stats.pop("visited")
    return result, stats


async def bson_batch(source, owner, section, *, offset=0, cursor=None, nested=(), limit=PAGE_ROWS, report_inputs=False, native_visit=False):
    view = await container(source, nested)
    return await view_batch(source, owner, section, view, offset=offset, cursor=cursor, limit=limit, report_inputs=report_inputs, native_visit=native_visit)


async def view_batch(source, owner, section, view, *, offset=0, cursor=None, limit=PAGE_ROWS, report_inputs=False, native_visit=False):
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= PAGE_ROWS:
        invalid()
    if view is None or not view["readable_shape"]:
        if offset != 0 or cursor is not None:
            invalid()
        return {"present": view is not None, "readable_shape": False, "records": [],
                "done": True, "next_offset": 0, "cursor": None, "projection": {}}
    pos = view["start"] if cursor is None else cursor
    if (type(pos) is not int or not view["start"] <= pos <= view["end"]
            or (offset == 0 and pos != view["start"])
            or (offset > 0 and cursor is None)):
        invalid()
    rows = []
    while len(rows) < limit and pos < view["end"]:
        kind, key, payload, stop = await element(source, pos, view["end"])
        if section == "provider_fees" and not view["array"] and key in FEE_CHILD_SECTIONS and kind in (0x03, 0x04):
            # Validate framing without decoding or treating a complete order map as one row.
            if await int32(source, payload) != stop - payload or await source.read(stop - 1, 1) != b"\0":
                invalid()
            rows.append((key, {}))
            pos = stop
            continue
        if stop - pos > MAX_RECORD_BYTES:
            reads.fail("archive_record_capacity", 503)
        if view["array"] and key != str(offset + len(rows)):
            invalid()
        raw = await source.read(pos, stop - pos)
        value = await prepare_in_thread(decode_element, raw, key)
        rows.append((key, value))
        pos = stop
    if pos > view["end"]:
        invalid()
    projected, stats = await prepare_in_thread(project_rows, owner, section, rows,
                                                array=view["array"], offset=offset)
    result = {"present": True, "readable_shape": True, "records": projected,
              "done": pos == view["end"], "next_offset": offset + len(projected),
              "cursor": pos, "projection": stats, "ordering": "native_storage_order"}
    if report_inputs and section == "movements" and rows:
        from .finance_report_fragments import build
        result["report_fragment"] = await prepare_in_thread(build, owner, rows, offset)
    if report_inputs and section in order_pages.SECTIONS and rows:
        result["report_order_refs"] = await prepare_in_thread(order_pages.order_refs, owner, section, rows)
        if native_visit:
            result["_native_pairs"] = rows
    return result


async def read_paged_batch(db, owner, path, root, section, *, deadline,
                           offset=0, cursor=None, nested=(), limit=PAGE_ROWS, report_inputs=False, native_visit=False):
    source = PagedBytes(db, owner, path, root, deadline)
    result = await bson_batch(source, owner, section, offset=offset,
                              cursor=cursor, nested=nested, limit=limit, report_inputs=report_inputs, native_visit=native_visit)
    return {**result, "metrics": source.metrics()}


async def read_legacy_audit_batch(db, owner, stored, *, deadline, offset=0, limit=PAGE_ROWS):
    if MARKER not in stored or stored.get("owner_id") != owner or stored.get("_id") != owner:
        invalid()
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= PAGE_ROWS:
        invalid()
    meta, tail = await prepare_in_thread(_audit_metadata, stored)
    refs, count, seen = meta["pages"], 0, set()
    for ref in refs:
        if (not isinstance(ref, dict) or set(ref) != {"id", "count"}
                or not isinstance(ref["id"], str) or len(ref["id"]) != 64
                or ref["id"] in seen or type(ref["count"]) is not int or ref["count"] <= 0):
            invalid()
        count += ref["count"]
        seen.add(ref["id"])
    if count != meta["count"]:
        invalid()
    total = count + len(tail["tail"])
    if offset > total:
        invalid()
    end = min(total, offset + limit)
    rows, start, pages, size = [], 0, 0, 0
    for ref in refs:
        stop = start + ref["count"]
        if start < end and stop > offset:
            if pages >= MAX_BATCH_PAGES:
                reads.fail("archive_batch_page_capacity", 503)
            stored_page = await reads.bounded_read(db[reads.PAGES],
                {"_id": ref["id"], "owner_id": owner}, deadline=deadline)
            events = await prepare_in_thread(validated_events, stored_page, owner, start, ref)
            size += await prepare_in_thread(lambda: len(BSON.encode(stored_page)))
            pages += 1
            if size > MAX_BATCH_BYTES:
                reads.fail("archive_batch_wire_capacity", 503)
            rows.extend(events[max(0, offset - start):min(ref["count"], end - start)])
        start = stop
        if start >= end:
            break
    if end > count:
        rows.extend(tail["tail"][max(0, offset - count):end - count])
    if len(rows) != end - offset:
        invalid()
    projected, stats = await prepare_in_thread(project_rows, owner, "reconciliation_audit",
                       [(str(offset + i), v) for i, v in enumerate(rows)], array=True, offset=offset)
    return {"present": True, "readable_shape": True, "records": projected,
            "done": end == total, "next_offset": end, "cursor": None, "projection": stats,
            "ordering": "native_storage_order", "metrics": {"native_pages_read": pages,
                 "native_wire_bytes": size, "native_decoded_bytes": size}}


class PackedBytes:
    """Forward streaming zlib reader with a bounded decompressed window.

    The native compressed packet is bounded by the state document. No full
    decompressed packet is created. The verified compressed-byte digest and
    index can be saved as a checkpoint, never raw decompressed bytes.
    """
    CHUNK = 256 * 1024
    INPUT = 64 * 1024

    def __init__(self, packet):
        import hashlib
        import zlib
        from operational_balance_archive import MAX_SNAPSHOT_BSON
        self.data = packet["data"]
        self.size = packet["size"]
        self.expected_sha = packet["sha256"]
        if type(self.size) is not int or not 0 < self.size <= MAX_SNAPSHOT_BSON or not isinstance(self.data, bytes):
            invalid()
        self.compressed_sha = hashlib.sha256(self.data).hexdigest()
        self._reset()

    def _reset(self):
        import hashlib
        import zlib
        self.decoder = zlib.decompressobj()
        self.digest = hashlib.sha256()
        self.input_pos = self.generated = self.window_start = 0
        self.pending = self.window = b""

    def _next(self):
        import zlib
        preparation_checkpoint()
        if self.decoder.eof:
            if self.pending or self.input_pos != len(self.data) or self.decoder.unused_data:
                invalid()
            return False
        while True:
            preparation_checkpoint()
            if not self.pending and self.input_pos < len(self.data):
                self.pending = self.data[self.input_pos:self.input_pos + self.INPUT]
                self.input_pos += len(self.pending)
            before = len(self.pending)
            try:
                raw = self.decoder.decompress(self.pending, self.CHUNK)
            except zlib.error as exc:
                raise ArchiveError("unreadable native packed stream") from exc
            self.pending = self.decoder.unconsumed_tail
            if self.decoder.unused_data:
                invalid()
            if raw:
                self.window_start, self.window = self.generated, raw
                self.generated += len(raw)
                if self.generated > self.size:
                    invalid()
                self.digest.update(raw)
                return True
            if self.decoder.eof:
                if self.pending or self.input_pos != len(self.data):
                    invalid()
                return False
            if not self.pending and self.input_pos >= len(self.data):
                invalid()
            if self.pending and len(self.pending) >= before:
                invalid()

    def _read(self, position, size):
        if (type(position) is not int or type(size) is not int or position < 0 or size < 0
                or position + size > self.size or size > MAX_RECORD_BYTES + 8):
            invalid()
        if size == 0:
            return b""
        if position < self.window_start:
            self._reset()
        result = bytearray()
        while len(result) < size:
            target = position + len(result)
            while not self.window_start <= target < self.window_start + len(self.window):
                if not self._next():
                    invalid()
            local = target - self.window_start
            take = min(size - len(result), len(self.window) - local)
            result.extend(self.window[local:local + take])
        return bytes(result)

    async def read(self, position, size):
        return await prepare_in_thread(self._read, position, size)

    def verify(self):
        while self._next():
            pass
        if self.generated != self.size or self.digest.hexdigest() != self.expected_sha:
            invalid()


async def packet_index(source, owner, fields):
    """Verify the native packed envelope and SHA in one streaming pass."""
    from operational_balance_archive import SNAPSHOT_MARK
    if await int32(source, 0) != source.size:
        invalid()
    pos, outer_end = 4, source.size - 1
    kind, key, _, stop = await element(source, pos, outer_end)
    if kind != 0x02 or key != "owner_id" or stop - pos > MAX_RECORD_BYTES:
        invalid()
    if await prepare_in_thread(decode_element, await source.read(pos, stop - pos), key) != owner:
        invalid()
    kind, key, payload, stop = await element(source, stop, outer_end)
    if kind != 0x03 or key != "fields" or stop != outer_end:
        invalid()
    pos, field_end = payload + 4, stop - 1
    result = {}
    while pos < field_end:
        kind, name, payload, stop = await element(source, pos, field_end)
        if name not in fields or name in result:
            invalid()
        if kind in {0x03, 0x04}:
            if kind == 0x03 and stop - payload == len(BSON.encode(SNAPSHOT_MARK)):
                candidate = await prepare_in_thread(decode_element, await source.read(pos, stop - pos), name)
                if candidate == SNAPSHOT_MARK:
                    invalid()
            result[name] = {"readable_shape": True, "array": kind == 0x04,
                            "start": payload + 4, "end": stop - 1}
            if await source.read(stop - 1, 1) != b"\0":
                invalid()
        else:
            result[name] = {"readable_shape": False}
        pos = stop
    if pos != field_end or set(result) != set(fields):
        invalid()
    if await source.read(field_end, 2) != b"\0\0":
        invalid()
    await prepare_in_thread(source.verify)
    return {"compressed_sha256": source.compressed_sha, "packet_sha256": source.expected_sha,
            "size": source.size, "fields": result}


def valid_packet_index(index, source, fields):
    if (not isinstance(index, dict) or set(index) != {"compressed_sha256", "packet_sha256", "size", "fields"}
            or index["compressed_sha256"] != source.compressed_sha
            or index["packet_sha256"] != source.expected_sha or index["size"] != source.size
            or not isinstance(index["fields"], dict) or set(index["fields"]) != set(fields)):
        return False
    for view in index["fields"].values():
        if not isinstance(view, dict) or type(view.get("readable_shape")) is not bool:
            return False
        if view["readable_shape"]:
            if (set(view) != {"readable_shape", "array", "start", "end"}
                    or type(view["array"]) is not bool or type(view["start"]) is not int
                    or type(view["end"]) is not int or not 0 < view["start"] <= view["end"] < source.size):
                return False
        elif set(view) != {"readable_shape"}:
            return False
    return True


async def nested_view(source, view, nested):
    for name in nested:
        if view is None or not view["readable_shape"] or view["array"]:
            return None
        p, end, found = view["start"], view["end"], None
        while p < end:
            kind, key, payload, stop = await element(source, p, end)
            if key == name:
                if found is not None:
                    invalid()
                if kind in (0x03, 0x04):
                    if await int32(source, payload) != stop - payload or await source.read(stop - 1, 1) != b"\0":
                        invalid()
                    found = {"readable_shape": True, "array": kind == 0x04, "start": payload + 4, "end": stop - 1}
                else:
                    found = {"readable_shape": False}
            p = stop
        if p != end:
            invalid()
        view = found
    return view


async def read_packed_batch(owner, stored, field, section, *, offset=0, cursor=None,
                            verified_index=None, limit=PAGE_ROWS, nested=(), report_inputs=False, native_visit=False):
    """Revalidate the exact packet identity and resume at a logical row boundary.

    A restarted process may stream the compressed prefix again; decompressed
    memory remains bounded and the packet index is verified once per identity.
    """
    import re
    from operational_balance_archive import SNAPSHOT, SNAPSHOT_MARK, SNAPSHOT_FIELDS
    packet = stored.get(SNAPSHOT)
    fields = packet.get("fields") if isinstance(packet, dict) else None
    engine = stored.get("engine")
    if (stored.get("owner_id") != owner or stored.get("_id") != owner
            or not isinstance(engine, dict) or not isinstance(packet, dict)
            or type(packet.get("version")) is not int or packet["version"] != 1
            or not isinstance(fields, list) or not fields or any(not isinstance(k, str) for k in fields)
            or fields != sorted(set(fields)) or not set(fields) <= SNAPSHOT_FIELDS
            or field not in fields or any(engine.get(k) != SNAPSHOT_MARK for k in fields)
            or any(engine.get(k) == SNAPSHOT_MARK for k in SNAPSHOT_FIELDS - set(fields))
            or not re.fullmatch(r"[a-f0-9]{64}", str(packet.get("sha256")))
            or not isinstance(packet.get("data"), bytes) or type(packet.get("size")) is not int):
        invalid()
    source = PackedBytes(packet)
    if verified_index is None:
        verified_index = await packet_index(source, owner, fields)
        source._reset()
    elif not valid_packet_index(verified_index, source, fields):
        invalid()
    view = await nested_view(source, verified_index["fields"][field], nested)
    result = await view_batch(source, owner, section, view,
                              offset=offset, cursor=cursor, limit=limit, report_inputs=report_inputs, native_visit=native_visit)
    return {**result, "packet_index": verified_index,
            "metrics": {"native_pages_read": 0, "native_wire_bytes": len(source.data),
                        "native_decoded_bytes": source.generated,
                        "streaming_window_bytes": source.CHUNK}}
