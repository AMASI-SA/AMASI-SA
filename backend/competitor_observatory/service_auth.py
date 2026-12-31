"""Dedicated observatory identity lifecycle, separate from native app authority."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import re

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

IDENTITIES = "competitor_observatory_service_identities"
CAPABILITIES = frozenset({"observatory.probe", "observatory.preview", "observatory.collection"})
MAX_IDENTITIES_PER_OWNER = 4
IDENTITY_LIFETIME = timedelta(days=90)
_IDENTIFIER = re.compile(r"[a-f0-9]{32}")
_REFERENCE = re.compile(r"[a-f0-9]{64}")
_TOKEN = re.compile(r"obsw_([a-f0-9]{32})\.[A-Za-z0-9_-]{43}")
_DUMMY_VERIFIER = "0" * 64


class ServiceIdentityError(RuntimeError):
    def __init__(self, code: str, status_code: int = 503):
        self.code, self.status_code = code, status_code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class ServicePrincipal:
    """Never substitute this object for a native user or application JWT."""

    credential_id: str
    owner_id: str
    capabilities: frozenset[str]
    policy_ref: str
    config_epoch: int
    configuration_sha256: str
    expires_at: str


def _owner_string(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 200:
        raise ServiceIdentityError("observatory_owner_required", 403)
    return value.strip()


def native_owner_id(user):
    """Stricter than staff observation grants; keep native bounded owner IDs."""
    if not isinstance(user, dict):
        raise ServiceIdentityError("observatory_owner_required", 403)
    owner = _owner_string(user.get("id"))
    if (str(user.get("role") or "").strip().casefold() != "owner"
            or (user.get("disabled") is not None and user["disabled"] is not False)
            or (user.get("is_active") is not None and user["is_active"] is not True)
            or user.get("deleted_at") or user.get("_session_client") == "amasi_mobile"
            or user.get("_mobile_actor_id") or user.get("_delegated_actor_id")
            or user.get("delegated") or user.get("_mcp_subject") or user.get("_service_principal")
            or user.get("created_by") not in (None, "", owner)):
        raise ServiceIdentityError("observatory_owner_required", 403)
    return owner


def _slot_ids(owner):
    digest = hashlib.sha256(owner.encode("utf-8")).hexdigest()
    return [f"identity-v1:{digest}:{slot}" for slot in range(MAX_IDENTITIES_PER_OWNER)]


def _utc(value):
    # BSON datetimes returned without tzinfo are still UTC, not local time.
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


class IdentityService:
    def __init__(self, db, *, load_owner_policy, owner_is_active, clock=None):
        self._identities = db[IDENTITIES]
        self._load_owner_policy = load_owner_policy
        self._owner_is_active = owner_is_active
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._initialized = False
        self._index_lock = asyncio.Lock()

    def _now(self):
        value = self._clock()
        if not isinstance(value, datetime) or value.tzinfo is None:
            raise ServiceIdentityError("observatory_service_unavailable")
        return value.astimezone(timezone.utc)

    async def _initialize(self):
        if self._initialized:
            return
        async with self._index_lock:
            if not self._initialized:
                try:
                    await self._identities.create_index("credential_id", unique=True, sparse=True,
                                                        name="observatory_unique_credential")
                except Exception:
                    raise ServiceIdentityError("observatory_service_unavailable") from None
                self._initialized = True

    async def _active(self, owner):
        try:
            return await self._owner_is_active(owner) is True
        except Exception:
            raise ServiceIdentityError("observatory_service_unavailable") from None

    async def _policy(self, owner, *, allow_disabled=False):
        try:
            policy = await self._load_owner_policy(owner)
        except Exception:
            raise ServiceIdentityError("observatory_service_policy_unavailable") from None
        if policy is None or (isinstance(policy, dict) and policy.get("enabled") is False):
            if allow_disabled:
                return None
            raise ServiceIdentityError("observatory_service_disabled")
        if (not isinstance(policy, dict) or policy.get("owner_id") != owner
                or policy.get("enabled") is not True
                or not isinstance(policy.get("policy_ref"), str) or not _REFERENCE.fullmatch(policy["policy_ref"])
                or not isinstance(policy.get("configuration_sha256"), str)
                or not _REFERENCE.fullmatch(policy["configuration_sha256"])
                or type(policy.get("config_epoch")) is not int or not 1 <= policy["config_epoch"] < 2**63):
            raise ServiceIdentityError("observatory_service_policy_unavailable")
        return {key: policy[key] for key in ("owner_id", "policy_ref", "config_epoch", "configuration_sha256")}

    async def _control_owner(self, principal):
        owner = native_owner_id(principal)
        if not await self._active(owner):
            raise ServiceIdentityError("observatory_owner_required", 403)
        return owner

    @staticmethod
    def _descriptor(value):
        if (not isinstance(value, dict) or set(value) != {"version", "credential_id", "verifier", "policy_ref"}
                or type(value.get("version")) is not int or value["version"] != 1
                or not isinstance(value.get("credential_id"), str) or not _IDENTIFIER.fullmatch(value["credential_id"])
                or any(not isinstance(value.get(key), str) or not _REFERENCE.fullmatch(value[key])
                       for key in ("verifier", "policy_ref"))):
            raise ServiceIdentityError("observatory_service_request_invalid", 422)
        return dict(value)

    @staticmethod
    def _metadata(row, now, policy=None):
        if (not isinstance(row.get("credential_id"), str) or not _IDENTIFIER.fullmatch(row["credential_id"])
                or any(not isinstance(row.get(key), str) or not _REFERENCE.fullmatch(row[key])
                       for key in ("policy_ref", "configuration_sha256"))
                or type(row.get("config_epoch")) is not int or not 1 <= row["config_epoch"] < 2**63):
            raise ServiceIdentityError("observatory_service_unavailable")
        expires = _utc(row.get("expires_at"))
        created = _utc(row.get("created_at"))
        revoked = _utc(row.get("revoked_at"))
        current = policy is not None and all(row.get(key) == policy[key] for key in (
            "owner_id", "policy_ref", "config_epoch", "configuration_sha256"))
        return {"credential_id": row["credential_id"],
                "active": bool(current and row.get("active") is True and expires is not None and expires > now
                               and created is not None and timedelta(0) < expires - created <= IDENTITY_LIFETIME
                               and type(row.get("version")) is int and row["version"] == 1
                               and row.get("capabilities") == sorted(CAPABILITIES)),
                "current_policy": current,
                "capabilities": sorted(CAPABILITIES), "policy_ref": row["policy_ref"],
                "config_epoch": row["config_epoch"], "configuration_sha256": row["configuration_sha256"],
                "created_at": created.isoformat() if created else None,
                "expires_at": expires.isoformat() if expires else None,
                "revoked_at": revoked.isoformat() if revoked else None}

    async def enroll(self, owner_principal, descriptor):
        owner = await self._control_owner(owner_principal)
        policy = await self._policy(owner)
        descriptor = self._descriptor(descriptor)
        if descriptor["policy_ref"] != policy["policy_ref"]:
            raise ServiceIdentityError("observatory_service_policy_mismatch", 409)
        await self._initialize()
        now = self._now()
        try:
            if await self._identities.find_one({"credential_id": descriptor["credential_id"]}, {"_id": 1}):
                raise ServiceIdentityError("observatory_service_identity_conflict", 409)
            for identifier in _slot_ids(owner):
                record = {"_id": identifier, "owner_id": owner, "version": 1, "active": True,
                          "credential_id": descriptor["credential_id"], "verifier": descriptor["verifier"],
                          "policy_ref": policy["policy_ref"], "config_epoch": policy["config_epoch"],
                          "configuration_sha256": policy["configuration_sha256"], "capabilities": sorted(CAPABILITIES),
                          "created_at": now, "expires_at": now + IDENTITY_LIFETIME, "revoked_at": None}
                try:
                    installed = await self._identities.find_one_and_update(
                        {"_id": identifier, "owner_id": owner, "$or": [
                            {"credential_id": {"$exists": False}}, {"active": False}, {"expires_at": {"$lte": now}}]},
                        {"$set": record}, upsert=True, return_document=ReturnDocument.AFTER,
                    )
                except DuplicateKeyError:
                    if await self._identities.find_one({"credential_id": descriptor["credential_id"]}, {"_id": 1}):
                        raise ServiceIdentityError("observatory_service_identity_conflict", 409) from None
                    continue
                if installed:
                    return {"assigned": True, **self._metadata(installed, now, policy)}
            raise ServiceIdentityError("observatory_service_identity_capacity", 409)
        except ServiceIdentityError:
            raise
        except Exception:
            raise ServiceIdentityError("observatory_service_unavailable") from None

    async def list_metadata(self, owner_principal):
        owner = await self._control_owner(owner_principal)
        # Revocation and metadata remain available after policy disablement.
        policy = await self._policy(owner, allow_disabled=True)
        try:
            rows = await self._identities.find({"owner_id": owner, "_id": {"$in": _slot_ids(owner)}},
                                               {"verifier": 0}).limit(MAX_IDENTITIES_PER_OWNER).to_list(MAX_IDENTITIES_PER_OWNER)
            return {"identities": [self._metadata(row, self._now(), policy) for row in rows]}
        except ServiceIdentityError:
            raise
        except Exception:
            raise ServiceIdentityError("observatory_service_unavailable") from None

    async def revoke(self, owner_principal, credential_id):
        owner = await self._control_owner(owner_principal)
        if not isinstance(credential_id, str) or not _IDENTIFIER.fullmatch(credential_id):
            raise ServiceIdentityError("observatory_service_identity_not_found", 404)
        try:
            policy = await self._policy(owner, allow_disabled=True)
        except ServiceIdentityError:
            # Broken or disabled configuration must never prevent revocation.
            policy = None
        try:
            row = await self._identities.find_one_and_update(
                {"owner_id": owner, "credential_id": credential_id, "_id": {"$in": _slot_ids(owner)}},
                {"$set": {"active": False, "revoked_at": self._now()}}, return_document=ReturnDocument.AFTER)
        except ServiceIdentityError:
            raise
        except Exception:
            raise ServiceIdentityError("observatory_service_unavailable") from None
        if row is None:
            raise ServiceIdentityError("observatory_service_identity_not_found", 404)
        return {"revoked": True, **self._metadata(row, self._now(), policy)}

    async def authenticate(self, authorization, *, capability):
        if not isinstance(capability, str) or capability not in CAPABILITIES:
            raise ServiceIdentityError("observatory_service_capability_denied", 403)
        parts = authorization.split(" ") if isinstance(authorization, str) and len(authorization) <= 200 else []
        match = _TOKEN.fullmatch(parts[1]) if len(parts) == 2 and parts[0].casefold() == "bearer" else None
        if match is None:
            raise ServiceIdentityError("observatory_service_credential_invalid", 401)
        try:
            row = await self._identities.find_one({"credential_id": match.group(1)})
        except Exception:
            raise ServiceIdentityError("observatory_service_unavailable") from None
        verifier = row.get("verifier") if isinstance(row, dict) else None
        valid_verifier = isinstance(verifier, str) and _REFERENCE.fullmatch(verifier) is not None
        matched = hmac.compare_digest(hashlib.sha256(parts[1].encode("ascii")).hexdigest(),
                                      verifier if valid_verifier else _DUMMY_VERIFIER)
        now = self._now()
        created, expires = (_utc(row.get(key)) if row else None for key in ("created_at", "expires_at"))
        if (not row or not valid_verifier or not matched or row.get("active") is not True
                or type(row.get("version")) is not int or row["version"] != 1
                or row.get("credential_id") != match.group(1) or row.get("capabilities") != sorted(CAPABILITIES)
                or type(row.get("config_epoch")) is not int or not 1 <= row["config_epoch"] < 2**63
                or created is None or expires is None or expires <= now or created > now + timedelta(minutes=1)
                or not timedelta(0) < expires - created <= IDENTITY_LIFETIME):
            raise ServiceIdentityError("observatory_service_credential_invalid", 401)
        try:
            owner = _owner_string(row.get("owner_id"))
        except ServiceIdentityError:
            raise ServiceIdentityError("observatory_service_credential_invalid", 401) from None
        if row.get("_id") not in _slot_ids(owner) or not await self._active(owner):
            raise ServiceIdentityError("observatory_service_credential_invalid", 401)
        policy = await self._policy(owner)
        if any(row.get(key) != policy[key] for key in ("policy_ref", "config_epoch", "configuration_sha256")):
            raise ServiceIdentityError("observatory_service_credential_invalid", 401)
        return ServicePrincipal(row["credential_id"], owner, CAPABILITIES, policy["policy_ref"],
                                policy["config_epoch"], policy["configuration_sha256"], expires.isoformat())
