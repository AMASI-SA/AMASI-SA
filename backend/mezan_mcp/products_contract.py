"""Typed inputs for product work. Unknown fields never become silent no-ops."""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator

from .security import validate_public_https_url

Identifier = Annotated[str, Field(strict=True, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")]
Money = Annotated[float, Field(ge=0, le=100000000, allow_inf_nan=False)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


def public_image_url(value):
    value = validate_public_https_url(value)
    parsed = urlparse(value)
    host = (parsed.hostname or "").lower()
    if (parsed.username or parsed.password or parsed.port not in (None, 443)
            or host == "localhost" or "." not in host
            or host.endswith((".localhost", ".local", ".internal", ".test"))):
        raise ValueError("public_https_image_url_required")
    return value


class SEO(Input):
    title: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def explicit_content(self):
        if not self.model_fields_set or any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("seo_requires_non_null_fields")
        return self


def scheduled_date(value):
    if value is None:
        return value
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError) as exc:
        raise ValueError("sale_date_must_be_iso8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("sale_date_timezone_required")
    return parsed.isoformat()


class ContentChanges(Input):
    """Only fields the native product publisher can actually change.

    Options, variants and images have dedicated operations; accepting arbitrary
    provider JSON here could report success for a field the provider ignores.
    """
    name: str | None = Field(default=None, min_length=2, max_length=200)
    description: str | None = Field(default=None, max_length=50000)
    short_description: str | None = Field(default=None, max_length=200)
    sku: str | None = Field(default=None, min_length=1, max_length=100)
    barcode: str | None = Field(default=None, pattern=r"^(?:|[0-9]{8}|[0-9]{12}|[0-9]{13}|[0-9]{14})$")
    price: Money | None = None
    sale_price: Money | None = None
    sale_starts_at: str | None = None
    sale_ends_at: str | None = None
    weight: float | None = Field(default=None, gt=0, le=1000000, allow_inf_nan=False)
    weight_type: Literal["kg", "g"] | None = None
    status: Literal["sale", "hidden", "out"] | None = None
    categories: list[Annotated[int, Field(strict=True, gt=0)]] | None = Field(default=None, max_length=50)
    brand: Annotated[int, Field(strict=True, gt=0)] | None = None
    seo: SEO | None = None

    _dates = field_validator("sale_starts_at", "sale_ends_at")(scheduled_date)

    @field_validator("price", "sale_price", "weight", mode="before")
    @classmethod
    def numeric_values(cls, value):
        if isinstance(value, bool):
            raise ValueError("numeric_value_required")
        return value

    @model_validator(mode="after")
    def meaningful_patch(self):
        if not self.model_fields_set:
            raise ValueError("empty_product_change")
        nullable = {"description", "short_description", "barcode", "sale_price", "sale_starts_at", "sale_ends_at"}
        if any(getattr(self, key) is None for key in self.model_fields_set - nullable):
            raise ValueError("product_field_cannot_be_null")
        if "weight_type" in self.model_fields_set and "weight" not in self.model_fields_set:
            raise ValueError("weight_is_required_with_weight_type")
        if self.price is not None and self.sale_price is not None and self.sale_price >= self.price:
            raise ValueError("sale_price_must_be_below_price")
        if self.sale_starts_at and self.sale_ends_at:
            if datetime.fromisoformat(self.sale_ends_at) <= datetime.fromisoformat(self.sale_starts_at):
                raise ValueError("sale_end_must_follow_start")
        return self


class MediaImage(Input):
    id: Identifier | None = None
    url: str = Field(min_length=1, max_length=4096)
    alt: str = Field(default="", max_length=250)
    is_main: StrictBool = False
    source: Literal["external_url", "salla"] | None = None

    @field_validator("url")
    @classmethod
    def public_image(cls, value):
        return public_image_url(value)

    @model_validator(mode="after")
    def source_matches_identity(self):
        if self.source == "salla" and not self.id:
            raise ValueError("salla_image_id_required")
        if self.id and self.source == "external_url":
            raise ValueError("existing_image_source_mismatch")
        return self


class OptionValuesPreview(Input):
    """Small, strict ChatGPT interface for complete option-value replacement.

    The native provider operation remains the sole source of execution and
    identity checks. This model only removes the error-prone nested MCP shape.
    """
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    product_id: str = Field(pattern=r"^[1-9][0-9]{0,29}$")
    option_id: str = Field(pattern=r"^[1-9][0-9]{0,29}$")
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    value_names: list[str] = Field(min_length=1, max_length=100)
    option_name: str | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_option_values(self):
        self.value_names = [value.strip() for value in self.value_names]
        if any(not value for value in self.value_names):
            raise ValueError("product_option_values_empty")
        if len({value.casefold() for value in self.value_names}) != len(self.value_names):
            raise ValueError("product_option_values_duplicate")
        if self.option_name is not None:
            self.option_name = self.option_name.strip()
            if not self.option_name:
                raise ValueError("product_option_name_empty")
        return self

    def to_preview(self) -> dict:
        changes = {"values": [{"name": value} for value in self.value_names]}
        if self.option_name is not None:
            changes["name"] = self.option_name
        return {"action": "provider", "idempotency_key": self.idempotency_key,
                "operation": {"kind": "option_update", "product_id": self.product_id,
                              "option_id": self.option_id, "changes": changes}}


class OptionManagementPreview(Input):
    """Safe flat create/update/delete of a choice option on an existing product.

    Reuses the existing native Salla provider proposal and execution fences.
    A complete values array replaces prior option values; omission preserves them.
    """
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    mode: Literal["create", "update", "delete"]
    product_id: str = Field(pattern=r"^[1-9][0-9]{0,29}$")
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    option_id: str | None = Field(default=None, pattern=r"^[1-9][0-9]{0,29}$")
    option_name: str | None = Field(default=None, min_length=1, max_length=100)
    required: StrictBool | None = None
    value_names: list[str] | None = Field(default=None, min_length=1, max_length=100)
    value_prices: list[Money] | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def check_mode(self):
        if self.option_name is not None:
            self.option_name = self.option_name.strip()
            if not self.option_name:
                raise ValueError("product_option_name_empty")
        if self.value_names is not None:
            if any(type(name) is not str for name in self.value_names):
                raise ValueError("product_option_value_name_string_required")
            self.value_names = [name.strip() for name in self.value_names]
            if (any(not name or len(name) > 100 for name in self.value_names)
                    or len({name.casefold() for name in self.value_names}) != len(self.value_names)):
                raise ValueError("product_option_values_duplicate_or_empty")
        if self.value_prices is not None:
            if self.value_names is None or len(self.value_prices) != len(self.value_names):
                raise ValueError("product_option_price_count_mismatch")
            if any(type(value) is bool for value in self.value_prices):
                raise ValueError("product_option_price_must_be_number")
        if self.mode == "create":
            if self.option_id is not None or not self.option_name or not self.value_names:
                raise ValueError("product_option_create_requires_name_and_values_without_id")
        elif self.mode == "update":
            if self.option_id is None or not any(key in self.model_fields_set for key in (
                    "option_name", "required", "value_names")):
                raise ValueError("product_option_update_requires_id_and_changes")
        else:
            if (self.option_id is None or self.option_name is not None or self.required is not None
                    or self.value_names is not None or self.value_prices is not None):
                raise ValueError("product_option_delete_requires_only_id")
        if self.option_id is None and "option_id" in self.model_fields_set:
            raise ValueError("product_option_id_null_disallowed")
        return self

    def to_preview(self) -> dict:
        operation = {"kind": "option_" + self.mode, "product_id": self.product_id}
        if self.option_id:
            operation["option_id"] = self.option_id
        if self.mode != "delete":
            fields = {}
            if self.option_name is not None:
                fields["name"] = self.option_name
            if self.required is not None:
                fields["required"] = self.required
            if self.value_names is not None:
                fields["values"] = [
                    {"name": name, **({"price": float(self.value_prices[i])} if self.value_prices is not None else {})}
                    for i, name in enumerate(self.value_names)
                ]
            operation["option" if self.mode == "create" else "changes"] = fields
        return {"action": "provider", "idempotency_key": self.idempotency_key, "operation": operation}

class Preview(Input):
    action: Literal["create", "update", "media", "provider"]
    idempotency_key: str = Field(strict=True, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    product_id: Identifier | None = None
    product: dict[str, Any] | None = None
    changes: ContentChanges | None = None
    media: list[MediaImage] | None = Field(default=None, min_length=1, max_length=10)
    operation: dict[str, Any] | None = None

    @model_validator(mode="after")
    def action_contract(self):
        fields = {key for key in ("product_id", "product", "changes", "media", "operation") if getattr(self, key) is not None}
        expected = {
            "create": {"product"}, "update": {"product_id", "changes"},
            "media": {"product_id", "media"}, "provider": {"operation"},
        }[self.action]
        if fields != expected:
            raise ValueError("product_action_arguments_mismatch")
        if self.action == "create":
            from product_creation_routes import ProductCreationDraftRequest
            # The browser model discards legacy quantity fields for backward
            # compatibility. MCP must instead report that stock has its own flow.
            if set(self.product) - set(ProductCreationDraftRequest.model_fields):
                raise ValueError("unsupported_product_creation_field")
            normalized = ProductCreationDraftRequest.model_validate(self.product, strict=True)
            for url in normalized.image_urls:
                public_image_url(url)
            self.product = normalized.model_dump(mode="json", exclude_unset=True)
        elif self.action == "media":
            if sum(image.is_main for image in self.media) != 1:
                raise ValueError("exactly_one_main_image_required")
            keys = [image.id or image.url for image in self.media]
            if len(set(keys)) != len(keys):
                raise ValueError("duplicate_product_image")
        elif self.action == "provider":
            from .products_provider_contract import validate_operation
            self.operation = validate_operation(self.operation)
        return self


def preview_schema():
    from product_creation_routes import ProductCreationDraftRequest
    from .products_provider_contract import operation_schema
    schema = Preview.model_json_schema()
    creation = ProductCreationDraftRequest.model_json_schema()
    provider = operation_schema()
    definitions = schema.setdefault("$defs", {})
    definitions.update(creation.pop("$defs", {}))
    definitions.update(provider.pop("$defs", {}))
    definitions["CreateProduct"] = creation
    definitions["ProviderOperation"] = provider
    schema["properties"]["product"] = {"anyOf": [{"$ref": "#/$defs/CreateProduct"}, {"type": "null"}], "default": None}
    schema["properties"]["operation"] = {"anyOf": [{"$ref": "#/$defs/ProviderOperation"}, {"type": "null"}], "default": None}
    return schema
