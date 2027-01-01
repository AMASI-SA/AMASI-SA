"""Read the native fixed-cohort handoff without changing its original bytes."""
import asyncio
from datetime import datetime, timezone
from hashlib import sha256
import json

from bson import json_util, Timestamp
from fastapi import HTTPException

from . import inventory_wire as wire
from .service import SourceUnavailable


HANDOFF_TIMEOUT_SECONDS = 20
MAX_OPERATION_SECONDS = 30
HANDOFF_FIELDS = frozenset({"original_envelope_raw", "manifest_fields", "source_identity", "profile", "observed_at"})
MANIFEST_FIELDS = frozenset({"schema", "payload_sha256", "release", "deployment_git_sha",
    "deployment_identity_available", "reader_sha256", "source_file_pins", "sha256", "bytes",
    "atClusterTime", "created_at"})


class InventoryEvidenceError(SourceUnavailable):
    """Closed HTTP semantics without retaining native exception details."""

    def __init__(self, status_code):
        if status_code not in {409, 413}:
            raise ValueError("erp_inventory_evidence_status_invalid")
        self.status_code = status_code
        self.detail = ("erp_inventory_evidence_limit" if status_code == 413
                       else "erp_inventory_evidence_unresolved")
        super().__init__(self.detail)


def _native_manifest(handoff, request, owner):
    from inventory_pilot_handoff import PILOT, _canonical

    if (type(handoff) is not dict or set(handoff) != HANDOFF_FIELDS
            or type(handoff["original_envelope_raw"]) is not bytes
            or not handoff["original_envelope_raw"]
            or type(handoff["manifest_fields"]) is not dict
            or set(handoff["manifest_fields"]) != MANIFEST_FIELDS):
        raise SourceUnavailable("erp_inventory_unavailable")
    raw, manifest = handoff["original_envelope_raw"], handoff["manifest_fields"]
    if len(raw) > wire.MAX_RESPONSE_BYTES:
        raise InventoryEvidenceError(413)
    stamp = manifest["atClusterTime"]
    stamp_parts = stamp.get("$timestamp") if type(stamp) is dict else None
    release_types = {"verified_identity_available": bool, "source_git_sha": str,
                     "release_id": str, "protocol_version": int}
    if (type(manifest["deployment_identity_available"]) is not bool
            or type(stamp) is not dict or set(stamp) != {"$timestamp"}
            or type(stamp_parts) is not dict or set(stamp_parts) != {"t", "i"}
            or any(type(value) is not int or not 0 <= value <= 2**32 - 1 for value in stamp_parts.values())
            or type(manifest["release"]) is not dict or set(manifest["release"]) != set(release_types)
            or any(type(manifest["release"][key]) is not kind for key, kind in release_types.items())):
        raise SourceUnavailable("erp_inventory_unavailable")
    envelope = json_util.loads(raw)
    metadata = envelope["payload"]["metadata"]
    identity, profile = handoff["source_identity"], handoff["profile"]
    release = {key: identity[key] for key in
        ("verified_identity_available", "source_git_sha", "release_id", "protocol_version")}
    point = metadata["atClusterTime"]
    if (type(envelope) is not dict or set(envelope) != {"hash_algorithm", "hash_scope", "payload_sha256", "payload"}
            or envelope["hash_algorithm"] != "sha256"
            or envelope["hash_scope"] != "canonical ExtendedJSON v2 UTF8 payload"
            or metadata["owner_id"] != owner or metadata["is_owner"] is not True or metadata["read_only"] is not True
            or metadata["pilot"] != PILOT or metadata["schema"] != profile["private_schema"]
            or metadata["schema"] != manifest["schema"] or metadata["release"] != release or manifest["release"] != release
            or release["verified_identity_available"] is not True or release["protocol_version"] != 5
            or release["source_git_sha"] != request["expected_source_git_sha"]
            or metadata["source_head"] != release["source_git_sha"]
            or manifest["reader_sha256"] != metadata["reader_sha256"]
            or manifest["reader_sha256"] != identity["reader_sha256"]
            or manifest["reader_sha256"] != request["expected_reader_sha256"]
            or manifest["source_file_pins"] != metadata["source_file_pins"]
            or len(manifest["source_file_pins"]) != profile["source_pin_count"]
            or any(manifest[key] != identity[key] for key in ("deployment_git_sha", "deployment_identity_available"))
            or type(manifest["bytes"]) is not int or manifest["bytes"] != len(raw)
            or manifest["sha256"] != sha256(raw).hexdigest()
            or manifest["payload_sha256"] != envelope["payload_sha256"]
            or manifest["payload_sha256"] != sha256(_canonical(envelope["payload"])).hexdigest()
            or not isinstance(point, Timestamp)
            or manifest["atClusterTime"] != {"$timestamp": {"t": point.time, "i": point.inc}}
            or manifest["created_at"] != metadata["created_at"] or manifest["created_at"] != handoff["observed_at"]):
        raise SourceUnavailable("erp_inventory_unavailable")
    return manifest


class InventorySourceService:
    def __init__(self, db, config, *, clock=None, handoff_reader=None):
        self.config = config
        self._db = db
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        if handoff_reader is None:
            from inventory_pilot_handoff import read_handoff_bytes
            handoff_reader = read_handoff_bytes
        self._handoff_reader = handoff_reader

    def now(self):
        value = self._clock()
        if not isinstance(value, datetime) or value.tzinfo is None:
            raise SourceUnavailable("erp_inventory_unavailable")
        return value.astimezone(timezone.utc)

    async def read(self, request):
        try:
            wire._request(request)
            if any(request[key] != value for key, value in self.config.expected_scope().items()):
                raise SourceUnavailable("erp_inventory_unavailable")
            async with asyncio.timeout(MAX_OPERATION_SECONDS):
                handoff = await asyncio.wait_for(self._handoff_reader(
                    self._db, {"id": self.config.owner_id},
                    expected_source_git_sha=request["expected_source_git_sha"],
                    expected_reader_sha256=request["expected_reader_sha256"]), timeout=HANDOFF_TIMEOUT_SECONDS)
                manifest = _native_manifest(handoff, request, self.config.owner_id)
                # The original envelope already exists as canonical native
                # bytes. Only the separate manifest is materialized here,
                # once, with no BSON wrappers added to its integer fields.
                manifest_raw = json.dumps(manifest, sort_keys=True, ensure_ascii=False,
                    separators=(",", ":"), allow_nan=False).encode("utf-8")
                if len(handoff["original_envelope_raw"]) + len(manifest_raw) > wire.MAX_RESPONSE_BYTES:
                    raise InventoryEvidenceError(413)
                exported = self.now()
                raw = wire.seal_response(request, handoff["original_envelope_raw"], manifest_raw,
                    key_id=self.config.key_id, secret=self.config.secret,
                    source_identity=handoff["source_identity"], profile=handoff["profile"],
                    observed_at=handoff["observed_at"], exported_at=exported.isoformat(timespec="microseconds"))
                verified = wire.verify_response(raw, expected_request=request, key_id=self.config.key_id,
                    secret=self.config.secret, now=exported)
                if (verified["original_envelope_raw"] != handoff["original_envelope_raw"]
                        or verified["manifest_raw"] != manifest_raw):
                    raise SourceUnavailable("erp_inventory_unavailable")
                return raw
        except asyncio.CancelledError:
            raise
        except SourceUnavailable:
            raise
        except HTTPException as error:
            if error.status_code in {409, 413}:
                raise InventoryEvidenceError(error.status_code) from None
            raise SourceUnavailable("erp_inventory_unavailable") from None
        except wire.InventoryProtocolError as error:
            if str(error) == "erp_inventory_bytes_limit":
                raise InventoryEvidenceError(413) from None
            raise SourceUnavailable("erp_inventory_unavailable") from None
        except Exception:
            raise SourceUnavailable("erp_inventory_unavailable") from None
