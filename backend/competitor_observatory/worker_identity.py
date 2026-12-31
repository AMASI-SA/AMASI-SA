"""Worker-local opaque credentials. No application, database or environment IO."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import re
import secrets

_IDENTIFIER = re.compile(r"[a-f0-9]{32}")
_REFERENCE = re.compile(r"[a-f0-9]{64}")
_TOKEN = re.compile(r"obsw_([a-f0-9]{32})\.([A-Za-z0-9_-]{43})")


@dataclass(frozen=True, slots=True)
class WorkerCredential:
    """The raw value belongs only in private worker storage and HTTPS headers."""

    credential_id: str
    _raw: str = field(repr=False)

    def __post_init__(self):
        match = _TOKEN.fullmatch(self._raw) if isinstance(self._raw, str) else None
        if (not isinstance(self.credential_id, str) or not _IDENTIFIER.fullmatch(self.credential_id)
                or match is None or match.group(1) != self.credential_id):
            raise ValueError("observatory_worker_credential_invalid")

    @classmethod
    def generate(cls) -> WorkerCredential:
        identifier = secrets.token_hex(16)
        return cls(identifier, f"obsw_{identifier}.{secrets.token_urlsafe(32)}")

    def descriptor(self, policy_ref: str) -> dict:
        if not isinstance(policy_ref, str) or not _REFERENCE.fullmatch(policy_ref):
            raise ValueError("observatory_service_policy_invalid")
        return {"version": 1, "credential_id": self.credential_id,
                "verifier": hashlib.sha256(self._raw.encode("ascii")).hexdigest(),
                "policy_ref": policy_ref}

    def authorization(self) -> dict[str, str]:
        return {"Authorization": "Bearer " + self._raw}

    def private_record(self) -> dict:
        """Explicit private persistence seam; never a pairing or API response."""
        return {"version": 1, "credential_id": self.credential_id, "token": self._raw}

    @classmethod
    def from_private_record(cls, record: dict) -> WorkerCredential:
        if (not isinstance(record, dict) or set(record) != {"version", "credential_id", "token"}
                or type(record["version"]) is not int or record["version"] != 1):
            raise ValueError("observatory_worker_credential_invalid")
        return cls(record["credential_id"], record["token"])
