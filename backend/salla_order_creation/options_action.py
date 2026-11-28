"""Purpose-specific, read-only native Chatwoot order selection request."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .signature import ID, SignatureDenied, verify_signed_json

ProviderID = Annotated[int, Field(gt=0, lt=2**63)]


class SignedOrderOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    action: Literal["salla.read_order_options"]
    account_id: ProviderID
    inbox_id: ProviderID
    conversation_id: ProviderID
    intent_id: str = Field(pattern=ID)
    source_contact_id: ProviderID
    source_message_id: ProviderID
    product_ids: list[ProviderID] = Field(min_length=1, max_length=10)
    receiver_country_code: Literal["SA", "QA", "KW", "AE", "BH", "OM"] = "SA"

    @field_validator("product_ids")
    @classmethod
    def unique_products(cls, values: list[int]) -> list[int]:
        if len(set(values)) != len(values):
            raise ValueError("duplicate_product_selection")
        return values


def verify_order_options(raw: bytes, stamp: str, delivery: str,
                         signature: str, secret: bytes,
                         *, now: int | None = None) -> SignedOrderOptions:
    parsed = verify_signed_json(raw, stamp, delivery, signature, secret, now=now)
    try:
        return SignedOrderOptions.model_validate(parsed)
    except ValidationError:
        raise SignatureDenied("invalid_order_options_action") from None
