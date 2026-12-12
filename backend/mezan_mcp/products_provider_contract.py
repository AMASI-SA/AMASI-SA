"""Typed Salla product operations; no arbitrary paths or provider payloads.

Source contracts: docs.salla.dev/product/create-product.md,
product-options/{create,update,delete}, product-variants/update and
special-offer/{create,update,change-offer-status}. Special offers deliberately
expose the documented product buy-X-get-Y percentage shape, including 100% gifts.
"""
from __future__ import annotations

from datetime import date
import re
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

ProviderId = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,29}$", max_length=30)]
ProductId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]{1,128}$", max_length=128)]
Money = Annotated[float, Field(ge=0, le=100000000, allow_inf_nan=False)]
ProductIds = Annotated[list[Annotated[int, Field(gt=0, le=2**53-1)]], Field(min_length=1, max_length=50)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class OptionValue(StrictModel):
    name: str = Field(min_length=1, max_length=100)
    price: Money | None = None
    display_value: str | None = Field(default=None, max_length=100,
                                    description="Text, a #RGB/#RRGGBB color, or an attached product image ID according to display_type.")
    is_default: bool = False

    @model_validator(mode="after")
    def non_null_values(self):
        if any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("product_option_value_must_have_non_null_fields")
        return self


class OptionFields(StrictModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    required: bool | None = None
    display_type: Literal["text", "image", "color"] | None = None
    values: list[OptionValue] | None = Field(default=None, min_length=1, max_length=100)
    visibility: Literal["always", "on_condition"] | None = None
    visibility_condition_type: Literal["=", "!=", ">", "<"] | None = None
    visibility_condition_option: ProviderId | None = None
    visibility_condition_value: ProviderId | None = None

    @model_validator(mode="after")
    def validate_fields(self):
        if not self.model_fields_set or any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("product_option_change_must_have_non_null_fields")
        if self.name is not None and not self.name.strip():
            raise ValueError("product_option_name_empty")
        condition = (self.visibility_condition_type, self.visibility_condition_option, self.visibility_condition_value)
        if self.visibility == "on_condition" and not all(condition):
            raise ValueError("product_option_condition_required")
        if any(condition) and (not all(condition) or self.visibility != "on_condition"):
            raise ValueError("product_option_condition_incomplete")
        if self.values:
            names = [item.name.strip().casefold() for item in self.values]
            if any(not name for name in names) or len(set(names)) != len(names):
                raise ValueError("product_option_values_duplicate_or_empty")
            if sum(value.is_default for value in self.values) > 1:
                raise ValueError("product_option_multiple_defaults")
            for value in self.values:
                if self.display_type == "color" and (value.display_value is None or not re.fullmatch(r"#(?:[A-Fa-f0-9]{3}|[A-Fa-f0-9]{6})", value.display_value)):
                    raise ValueError("product_option_color_required")
                if self.display_type == "image":
                    if value.display_value is None or not re.fullmatch(r"[1-9][0-9]{0,29}", value.display_value):
                        raise ValueError("product_option_image_id_required")
        return self


class OptionCreate(StrictModel):
    kind: Literal["option_create"]
    product_id: ProductId
    option: OptionFields

    @model_validator(mode="after")
    def complete_choice(self):
        if not self.option.name or not self.option.values:
            raise ValueError("product_option_create_requires_name_and_values")
        return self


class OptionUpdate(StrictModel):
    kind: Literal["option_update"]
    product_id: ProductId
    option_id: ProviderId
    changes: OptionFields


class OptionDelete(StrictModel):
    kind: Literal["option_delete"]
    product_id: ProductId
    option_id: ProviderId


class VariantFields(StrictModel):
    sku: str | None = Field(default=None, min_length=1, max_length=100)
    barcode: str | None = Field(default=None, max_length=100)
    price: Money | None = None
    sale_price: Money | None = None
    weight: float | None = Field(default=None, gt=0, le=1000000, allow_inf_nan=False,
                                 description="Weight in kilograms, the provider variant unit.")
    mpn: str | None = Field(default=None, max_length=100)
    gtin: str | None = Field(default=None, pattern=r"^(?:[0-9]{8}|[0-9]{12}|[0-9]{13}|[0-9]{14})$")

    @model_validator(mode="after")
    def check_patch(self):
        if not self.model_fields_set or any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("product_variant_change_must_have_non_null_fields")
        if self.sku is not None and not self.sku.strip():
            raise ValueError("product_variant_sku_empty")
        if self.price is not None and self.sale_price not in (None, 0) and self.sale_price >= self.price:
            raise ValueError("product_variant_sale_price_must_be_lower")
        return self


class VariantUpdate(StrictModel):
    kind: Literal["variant_update"]
    product_id: ProductId
    variant_id: ProviderId
    changes: VariantFields


class BuyProducts(StrictModel):
    type: Literal["product"] = "product"
    quantity: int = Field(ge=1, le=1000)
    products: ProductIds

    @model_validator(mode="after")
    def unique_products(self):
        if len(set(self.products)) != len(self.products):
            raise ValueError("product_offer_duplicate_products")
        return self


class GetProducts(BuyProducts):
    discount_type: Literal["percentage"] = "percentage"
    discount_amount: float = Field(gt=0, le=100, allow_inf_nan=False)


class BuyXGetYOffer(StrictModel):
    name: str = Field(min_length=1, max_length=200)
    message: str = Field(default="", max_length=1000)
    offer_type: Literal["buy_x_get_y"] = "buy_x_get_y"
    applied_channel: Literal["browser_and_application"] = "browser_and_application"
    applied_to: Literal["product"] = "product"
    start_date: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    expiry_date: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    min_purchase_amount: Money = 0
    buy: BuyProducts
    get: GetProducts

    @model_validator(mode="after")
    def dates(self):
        if not self.name.strip():
            raise ValueError("product_offer_name_empty")
        if date.fromisoformat(self.expiry_date) <= date.fromisoformat(self.start_date):
            raise ValueError("product_offer_expiry_must_follow_start")
        return self


class OfferCreate(StrictModel):
    kind: Literal["offer_create"]
    offer: BuyXGetYOffer


class OfferUpdate(StrictModel):
    kind: Literal["offer_update"]
    offer_id: ProviderId
    offer: BuyXGetYOffer


class OfferStatus(StrictModel):
    kind: Literal["offer_status"]
    offer_id: ProviderId
    status: Literal["active", "inactive"]


Operation = Annotated[Union[OptionCreate, OptionUpdate, OptionDelete, VariantUpdate,
                            OfferCreate, OfferUpdate, OfferStatus], Field(discriminator="kind")]
_OPERATION = TypeAdapter(Operation)


def validate_operation(value) -> dict:
    return _OPERATION.validate_python(value).model_dump(mode="json", exclude_none=True)


def operation_schema() -> dict:
    return _OPERATION.json_schema()
