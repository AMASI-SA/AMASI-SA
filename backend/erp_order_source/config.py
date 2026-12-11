"""Trusted, independent ERP source configuration. Disabled unless selected."""
from dataclasses import dataclass, field
import re


TENANT_ID = "amasi"
COMPANY = "مؤسسة أماسي الخليج التجارية"
STORE_ID = "1673234356"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z", re.ASCII)


@dataclass(frozen=True, repr=False)
class SourceConfig:
    owner_id: str
    key_id: str
    secret: bytes = field(repr=False)
    tenant_id: str = TENANT_ID
    company: str = COMPANY
    store_id: str = STORE_ID

    def __post_init__(self):
        if (type(self.owner_id) is not str or _ID.fullmatch(self.owner_id) is None
                or type(self.key_id) is not str or _ID.fullmatch(self.key_id) is None
                or type(self.secret) is not bytes or len(self.secret) != 32
                or self.tenant_id != TENANT_ID or self.company != COMPANY
                or self.store_id != STORE_ID):
            raise ValueError("erp_source_configuration_invalid")

    def expected_scope(self):
        return {"tenant_id": self.tenant_id, "company": self.company,
                "mezan_owner_id": self.owner_id, "salla_store_id": self.store_id}


def read_config(env):
    enabled = env.get("MEZAN_ERP_SOURCE_ENABLED", "0")
    if enabled == "0":
        return None
    if enabled != "1":
        raise ValueError("erp_source_configuration_invalid")
    try:
        encoded = env.get("MEZAN_ERP_SOURCE_HMAC_KEY")
        if type(encoded) is not str or re.fullmatch(r"[a-fA-F0-9]{64}", encoded) is None:
            raise ValueError
        return SourceConfig(
            owner_id=env.get("MEZAN_ERP_SOURCE_OWNER_ID"),
            key_id=env.get("MEZAN_ERP_SOURCE_KEY_ID"),
            secret=bytes.fromhex(encoded),
            tenant_id=env.get("MEZAN_ERP_SOURCE_TENANT_ID"),
            company=env.get("MEZAN_ERP_SOURCE_COMPANY"),
            store_id=env.get("MEZAN_ERP_SOURCE_STORE_ID"),
        )
    except Exception:
        raise ValueError("erp_source_configuration_invalid") from None
