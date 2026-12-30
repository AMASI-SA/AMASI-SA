"""Authenticated API shared by Mezan 2 and the employee application."""
from operational_state_pages import read_view
from starlette.requests import Request as HttpRequest
from mobile_app_permissions import mobile_app_access_for_user, OPERATIONAL_APP_WRITE, OPERATIONAL_APP_READ
from hashlib import sha256
from decimal import Decimal
import asyncio
import re
from typing import Annotated, Literal
from datetime import date
from pydantic import field_validator
from uuid import uuid5, NAMESPACE_URL

from fastapi import APIRouter, Depends, File, UploadFile, Response, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import DuplicateKeyError

from operational_visible_report_read import run_visible_report_read
from operational_financial_activity_runtime import checked_rows, prepare_in_thread
from operational_financial_position_views import FinancialPositionView, FORECAST_VIEWS, LABEL_VIEWS

from operational_balance_store import RECEIPTS, STATES, AUTHORIZATION_GUARD, check_authorization, audit, digest, fail, mutate, now, read
from operational_balance_service import (entity, save_opening, create_movement, report, refresh, freeze, supplier_return)


from operational_opening_inventory import OpeningRequest as StockOpeningRequest, OpeningApproval as StockOpeningApproval
from standalone_inventory_entry import EntryControl, OpeningDecision, PhysicalDecision


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class PreparationChoice(Input):
    route: Literal['direct_assembly', 'internal_preparation', 'supplier_file']
    physical: bool = Field(strict=True)


class PreparationRules(Input):
    revision: int = Field(ge=0, strict=True)
    token: str = Field(min_length=1, max_length=128)
    default_route: Literal['direct_assembly', 'internal_preparation', 'supplier_file']
    rules: dict[str, PreparationChoice] = Field(max_length=100)


class InventoryOptionRoles(Input):
    expected_revision: int = Field(ge=0, strict=True)
    catalog_fingerprint: str = Field(pattern=r'^[a-f0-9]{64}$')
    roles: dict[str, Literal['physical', 'customization', 'informational']] = Field(max_length=100)


class Request(Input):
    request_id: str = Field(min_length=8, max_length=160)


class ReceiptCurrencyRepair(Request):
    invoice_id: str = Field(min_length=1, max_length=200)
    expected_preview_hash: str = Field(pattern=r'^[a-f0-9]{64}$')
    expected_session_scope: str = Field(pattern=r'^[a-f0-9]{64}$')
    expected_as_of: str = Field(min_length=1, max_length=64)
    expected_revision: int = Field(ge=0, strict=True)


PartyType = Literal["employee", "provider", "courier", "store_driver", "ad_account", "pos_receivable",
                    "supplier", "external_person", "bank", "cash", "employee_custody",
                    "operating_expense", "owner_withdrawal"]


class AramexOrderStatus(Input):
    order_numbers: list[str] = Field(min_length=1, max_length=250)
    expected_session_scope: str = Field(pattern=r'^[a-f0-9]{64}$')
    preview_hash: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')
    request_id: str | None = Field(default=None, min_length=1, max_length=120)


class CourierTariffApproval(Request):
    party_id: str = Field(min_length=1, max_length=200)
    source_hash: str = Field(pattern=r'^[0-9a-f]{64}$')
    effective_from: str = Field(min_length=16, max_length=40)
    reason: str = Field(min_length=3, max_length=400)
    confirmed: Literal[True]
    cash_account_id: str | None = Field(default=None, min_length=1, max_length=200)


class ProviderHistoryApproval(Request):
    order_id: str = Field(min_length=1, max_length=160)
    expected_preview_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_session_scope: str = Field(pattern=r"^[a-f0-9]{64}$")
    evidence_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    statement_reference: str = Field(min_length=3, max_length=250)
    confirmed_outstanding: bool


class PosReceivableBinding(Input):
    expected_session_scope: str = Field(pattern=r'^[a-f0-9]{64}$')
    existing_id: str | None = Field(default=None, min_length=1, max_length=200)
    confirmed: Literal[True]


class CustomerWalletFlow(Input):
    period_start: str = Field(min_length=16, max_length=40)
    opening_balance: str = Field(min_length=1, max_length=30)
    added: str = Field(min_length=1, max_length=30)
    used: str = Field(min_length=1, max_length=30)
    other_deductions: str = Field(min_length=1, max_length=30)
    opening_verified: Literal[True]


class CustomerWalletSnapshot(Request):
    expected_session_scope: str = Field(pattern=r"^[a-f0-9]{64}$")
    merchant_id: str = Field(min_length=1, max_length=200)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    as_of: str = Field(min_length=16, max_length=40)
    remaining_balance: str = Field(min_length=1, max_length=30)
    source_reference: str = Field(min_length=3, max_length=500)
    source_hash: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    flow: CustomerWalletFlow | None = None


class Opening(Request):
    party_type: PartyType
    party_id: str = Field(min_length=1, max_length=200)
    direction: Literal["for_party", "for_us"]
    amount: str = Field(min_length=1, max_length=30)
    currency: str = Field(pattern="^[A-Z]{3}$")


class Finish(Request):
    opening: Opening | None = None


class SalaryStartPreview(Input):
    first_day: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")


class SalaryStartApproval(Request):
    first_day: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    expected_preview_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_session_scope: str = Field(pattern=r"^[a-f0-9]{64}$")
    opening_salaries_excluded: bool = Field(strict=True)


class HistoricalShippingPreview(Input):
    order_number: str = Field(min_length=1, max_length=160)


class HistoricalShippingApproval(Request):
    order_number: str = Field(min_length=1, max_length=160)
    expected_preview_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_session_scope: str = Field(pattern=r"^[a-f0-9]{64}$")
    evidence_ref: str = Field(min_length=3, max_length=300)
    confirm_opening_and_payouts: bool = Field(strict=True)


class NativePaymentLink(Input):
    payment_operation_id: str = Field(min_length=1, max_length=300)
    movement_id: str | None = Field(default=None, min_length=1, max_length=300)


class NativePurchaseSelection(Input):
    invoice_id: str = Field(min_length=1, max_length=300)
    existing_obligation_ids: list[Annotated[str, Field(min_length=1, max_length=300)]] = Field(default_factory=list, max_length=1000)
    payment_links: list[NativePaymentLink] = Field(default_factory=list, max_length=1000)
    evidence_ref: str = Field(min_length=3, max_length=300)


class NativePurchaseApproval(Request):
    selection: NativePurchaseSelection
    expected_preview_hash: str = Field(pattern=r'^[a-f0-9]{64}$')
    expected_session_scope: str = Field(pattern=r'^[a-f0-9]{64}$')
    confirm_reviewed_identities: bool = Field(strict=True)
    confirm_unrecorded_money: bool = Field(default=False, strict=True)


class Allocation(Input):
    obligation_id: str = Field(min_length=1, max_length=300)
    amount: str = Field(min_length=1, max_length=30)


class Movement(Request):
    business_date: str | None = None

    @field_validator("business_date")
    @classmethod
    def validate_business_date(cls, value):
        if value is not None and (len(value) != 10 or date.fromisoformat(value).isoformat() != value):
            raise ValueError("invalid_business_date")
        return value

    expected_session_scope: str = Field(min_length=64, max_length=64)
    direction: Literal["incoming", "outgoing"]
    party_type: PartyType
    party_id: str = Field(min_length=1, max_length=200)
    bank_id: str | None = Field(default=None, max_length=200)
    source_account_type: Literal["bank_auto", "bank", "cash", "employee_custody"] = "bank_auto"
    amount: str = Field(min_length=1, max_length=30)
    currency: str = Field(pattern="^[A-Z]{3}$")
    kind: Literal["payment", "collection", "settlement", "transfer", "refund", "wallet_funding", "correction"]
    external_operation: Literal["borrow", "lend", "repay_borrowing", "collect_lending"] | None = None
    order_number: str | None = Field(default=None, max_length=160)
    note: str = Field(default="", max_length=1000)
    receipt_id: str | None = Field(default=None, max_length=100)
    reference: str = Field(default="", max_length=160)
    allocations: list[Allocation] = Field(default_factory=list, max_length=1000)
    source: Literal["mezan2", "employee_app"] = "mezan2"
    actual_fee_amount: str = Field(default="0.00", max_length=30)
    bank_arrival_confirmed: Literal[True] | None = None
    fee_reference: str | None = Field(default=None, min_length=1, max_length=160)
    # Optional cross-currency ad funding. The advertisement amount/currency stay
    # in USD; the debited SAR bank leg and its actual bank fee are distinct.
    # Presence of any FX field requires all three, validated atomically by service.
    bank_currency: Literal["SAR"] | None = None
    bank_amount: str | None = Field(default=None, max_length=30)
    bank_fee_amount: str | None = Field(default=None, max_length=30)

    @field_validator("bank_arrival_confirmed", mode="before")
    @classmethod
    def explicit_bank_arrival_confirmation(cls, value):
        if value is not None and value is not True:
            raise ValueError("bank_arrival_confirmation_must_be_true")
        return value


class AddEntity(Request):
    name: str = Field(min_length=2, max_length=120)
    currency: Literal["SAR"] = "SAR"
    # External-person details only. Existing bank/cash clients keep their
    # original payloads and request hashes.
    phone: str = Field(default="", max_length=40)
    notes: str = Field(default="", max_length=500)
    person_type: Literal["person", "organization"] = "person"


class AdCatalogSelection(Request):
    version: int = Field(ge=0, strict=True)
    account_ids: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(max_length=500)


class AdFundingSettings(Request):
    version: int = Field(ge=0, strict=True)
    integration_account_id: str = Field(min_length=1, max_length=200)
    currency: str = Field(pattern=r'^[A-Z]{3}$')
    mode: Literal['wallet_first']
    evidence: str = Field(min_length=3, max_length=1000)


class ReturnItem(Input):
    id: str = Field(min_length=1, max_length=200)
    quantity: int = Field(gt=0, le=100000)


class CustomerReturn(Request):
    expected_session_scope: str = Field(min_length=64, max_length=64)
    order_number: str = Field(min_length=1, max_length=160)
    # Existing returns remain item-scoped by default. A compensation is an
    # order-level financial adjustment: no returned items or stock movement.
    case_type: Literal["item_return", "order_compensation"] = "item_return"
    items: list[ReturnItem] = Field(default_factory=list, max_length=1000)
    status: Literal["pending", "refunded", "salla_refund_recorded", "salla_refund_confirmed"] = "pending"
    # Explicit evidence-only declaration: Salla already processed this refund.
    # It does not authorize a second bank/provider posting.
    already_refunded_in_salla: bool = False
    amount: str | None = Field(default=None, max_length=30)
    refund_source_type: Literal["bank", "provider"] | None = None
    refund_source_id: str | None = Field(default=None, max_length=200)
    refund_reference: str = Field(default="", max_length=160)
    refunded_at: str | None = Field(default=None, max_length=40)
    shipping_kind: Literal["none", "courier", "store_driver"] = "none"
    shipping_id: str | None = Field(default=None, max_length=200)
    shipment_reference: str = Field(default="", max_length=160)
    shipment_completed: bool = False
    shipping_quote_hash: str | None = Field(default=None, max_length=64)
    note: str = Field(default="", max_length=1000)


class Freeze(Request):
    reason: str = Field(min_length=3, max_length=1000)


class ExchangeContribution(Input):
    bank_id: str = Field(min_length=1, max_length=200)
    amount: str = Field(min_length=1, max_length=30)
    reference: str = Field(default="", max_length=160)
    paid_at: str = Field(min_length=1, max_length=40)
    existing_movement_id: str | None = Field(default=None, max_length=200)


class ExchangeCreate(Request):
    expected_session_scope: str = Field(min_length=64, max_length=64)
    order_number: str = Field(min_length=1, max_length=160)
    items: list[ReturnItem] = Field(min_length=1, max_length=1000)
    shipping_id: str = Field(min_length=1, max_length=200)
    shipping_quote_hash: str = Field(min_length=64, max_length=64)
    shipment_reference: str = Field(default="", max_length=160)
    contribution: ExchangeContribution | None = None


class ExchangeInvoiceLine(Input):
    item_id: str = Field(min_length=1, max_length=200)
    quantity: int = Field(gt=0, le=100000)
    net: str = Field(min_length=1, max_length=30)
    tax: str = Field(min_length=1, max_length=30)
    gross: str = Field(min_length=1, max_length=30)


class ExchangePurchase(Request):
    expected_session_scope: str = Field(min_length=64, max_length=64)
    action: Literal["purchase"]
    supplier_id: str = Field(min_length=1, max_length=200)
    invoice_number: str = Field(min_length=1, max_length=160)
    invoice_date: str = Field(min_length=10, max_length=10)
    lines: list[ExchangeInvoiceLine] = Field(min_length=1, max_length=1000)
    net: str = Field(min_length=1, max_length=30)
    tax: str = Field(min_length=1, max_length=30)
    gross: str = Field(min_length=1, max_length=30)


class ExchangePaid(Request):
    expected_session_scope: str = Field(min_length=64, max_length=64)
    action: Literal["contribution"]
    contribution: ExchangeContribution


class ExchangeShipped(Request):
    expected_session_scope: str = Field(min_length=64, max_length=64)
    action: Literal["shipping_completed"]
    shipment_reference: str = Field(min_length=1, max_length=160)


class SupplierAdjustmentLine(Input):
    purchase_line_key: str | None = Field(default=None, min_length=64, max_length=64)
    item_id: str = Field(min_length=1, max_length=200)
    variant_id: str | None = Field(default=None, min_length=1, max_length=200)
    kind: Literal["product", "component"]
    quantity: int = Field(gt=0, le=100000)


class ConfirmedPurchaseValues(Input):
    net: str = Field(pattern=r"^[0-9]{1,15}\.[0-9]{2}$")
    tax: str = Field(pattern=r"^[0-9]{1,15}\.[0-9]{2}$")
    gross: str = Field(pattern=r"^[0-9]{1,15}\.[0-9]{2}$")


class SupplierAdjustment(Request):
    physical_return_id: str | None = Field(default=None,pattern=r"^[a-f0-9]{64}$")
    confirmed_values: ConfirmedPurchaseValues | None = None
    expected_session_scope: str = Field(min_length=64, max_length=64)
    invoice_id: str = Field(min_length=1, max_length=200)
    kind: Literal["discount", "return"]
    accepted: bool
    reference: str = Field(min_length=1, max_length=160)
    business_date: str = Field(min_length=10, max_length=10)
    amount: str | None = Field(default=None, max_length=30)
    lines: list[SupplierAdjustmentLine] = Field(default_factory=list, max_length=1000)
    note: str = Field(default="", max_length=1000)


class SupplierReturn(Request):
    receipt_id: str = Field(min_length=1, max_length=300)
    evidence_receipt_id: str = Field(min_length=1, max_length=100)
    amount: str = Field(min_length=1, max_length=30)
    note: str = Field(min_length=3, max_length=1000)


class InventoryHistoricalPersonalization(Input):
    name: str = Field(min_length=1, max_length=100, strict=True)
    quantity: int = Field(gt=0, le=100000, strict=True)


class InventoryCustomizationValue(Input):
    option_id: str = Field(min_length=1, max_length=200, strict=True)
    value: str = Field(min_length=1, max_length=1000, strict=True)


class InventoryPersonalization(Input):
    quantity: int = Field(gt=0, le=100000, strict=True)
    values: list[InventoryCustomizationValue] = Field(min_length=1, max_length=100)


class PurchaseOptionSelection(Input):
    option_id: str = Field(min_length=1, max_length=200, strict=True)
    value_id: str = Field(min_length=1, max_length=200, strict=True)


class PurchaseConfiguration(Input):
    state: Literal['raw','ready']
    selections: list[PurchaseOptionSelection] = Field(default_factory=list, max_length=100)
    inputs: list[InventoryCustomizationValue] = Field(default_factory=list, max_length=100)
    deferred_option_ids: list[str] | None = Field(default=None, max_length=100)


class PurchaseLandedCosts(Input):
    shipping: str = Field(min_length=1, max_length=30)
    discount: str = Field(min_length=1, max_length=30)
    payment_fee: str = Field(min_length=1, max_length=30)


class InventoryLine(Input):
    supplier_product_url: str | None = Field(default=None, min_length=1, max_length=2048,
                                              exclude_if=lambda value: value is None)
    purchase_configuration: PurchaseConfiguration | None = None
    inventory_option_policy_revision: int | None = Field(default=None, ge=0, strict=True)
    location_id: str | None = Field(default=None, min_length=1, max_length=200)
    item_id: str = Field(min_length=1, max_length=200)
    variant_id: str | None = Field(default=None, min_length=1, max_length=200)
    kind: Literal['product', 'component']
    quantity: int = Field(gt=0, le=100000, strict=True)
    unit_price: str | None = Field(default=None, min_length=1, max_length=30, exclude_if=lambda value: value is None)
    line_total: str | None = Field(default=None, min_length=1, max_length=30, exclude_if=lambda value: value is None)
    tax: str = Field(min_length=1, max_length=30)
    personalizations: list[InventoryPersonalization | InventoryHistoricalPersonalization] = Field(default_factory=list, max_length=100)


class InventoryPurchase(Request):
    invoice_currency: Literal['SAR','USD'] | None = Field(default=None, exclude_if=lambda value: value is None)
    exchange_rate: str | None = Field(default=None, min_length=1, max_length=30, exclude_if=lambda value: value is None)
    landed_costs: PurchaseLandedCosts | None = Field(default=None, exclude_if=lambda value: value is None)
    receipt_tracking_version: Literal[1] | None = None
    expected_session_scope: str = Field(min_length=64, max_length=64)
    supplier_id: str = Field(min_length=1, max_length=200)
    invoice_number: str = Field(default='', max_length=160)
    supplier_invoice_number: str | None = Field(default=None, max_length=160)
    invoice_date: str = Field(min_length=10, max_length=10)
    lines: list[InventoryLine] = Field(min_length=1, max_length=1000)
    note: str = Field(default='', max_length=1000)


class InventoryPurchaseDraft(Input):
    draft_id: str = Field(pattern=r'^[A-Za-z0-9_-]{8,160}$')
    expected_revision: int = Field(ge=0, strict=True)
    invoice: InventoryPurchase


class InventoryPaymentAllocation(Request):
    expected_session_scope: str = Field(min_length=64, max_length=64)
    movement_id: str = Field(min_length=1, max_length=200)
    amount: str = Field(min_length=1, max_length=30)
    business_date: str = Field(min_length=10, max_length=10)


async def scope(db, principal, permission):
    # current_user may carry a merchant-shaped mobile principal. Always recover
    # and refresh the real actor; never inherit the merchant owner's role.
    identity = principal.get("_mobile_actor_id") or principal.get("id")
    actor = await db["users"].find_one({"id": identity}, {"_id": 0})
    if (not actor or actor.get("disabled") or actor.get("is_active") is False
            or actor.get("deleted_at")):
        fail("operational_actor_inactive", "الحساب غير مخول", 403)
    owner = actor["id"] if actor.get("role") == "owner" else actor.get("created_by")
    if not owner:
        fail("operational_owner_missing", "حساب الموظف غير مرتبط بالمالك", 403)
    owner_account = actor if actor["id"] == owner else await db["users"].find_one({"id": owner}, {"_id": 0})
    if (not owner_account or owner_account.get("role") != "owner" or owner_account.get("disabled")
            or owner_account.get("is_active") is False or owner_account.get("deleted_at")):
        fail("operational_owner_inactive", "حساب المالك غير متاح", 403)
    from operational_web_page_policy import request_modes, statement_access
    modes = request_modes(actor)
    if permission == "provider_statements" and actor.get("role") != "owner":
        if modes is None:
            fail("provider_statement_owner_required", "لا توجد صلاحية لكشوف المنصات", 403)
        await statement_access(db, owner, actor["id"])
    mobile = principal.get("_session_client") == "amasi_mobile"
    if permission == "workspace":
        # Membership only. The new workspace applies its own explicit resource
        # and operation policy; old native flags must not form a second screen.
        return actor, owner, "employee_app" if mobile else "mezan2"
    if permission == "courier_tariff_manage" and actor.get("role") != "owner":
        fail("courier_tariff_owner_required", "اعتماد تعرفة الشحن متاح للمالك فقط", 403)
    if permission == "bank_manage" and actor.get("role") != "owner":
        fail("operational_bank_owner_required", "إضافة حساب بنك أو شبكة متاحة للمالك فقط", 403)
    if permission == "ad_selection_manage" and actor.get("role") != "owner":
        fail("operational_ad_selection_owner_required", "اختيار الحسابات متاح للمالك فقط", 403)
    if permission in {"cash_manage", "beneficiary_manage", "external_manage"} and actor.get("role") != "owner":
        codes = {"cash_manage": "operational_cash_owner_required",
                 "beneficiary_manage": "operational_beneficiary_owner_required",
                 "external_manage": "operational_external_owner_required"}
        messages = {"cash_manage": "إضافة الصندوق متاحة للمالك فقط",
                    "beneficiary_manage": "إضافة مستفيد سحوبات متاحة للمالك فقط",
                    "external_manage": "إضافة شخص خارجي متاحة للمالك فقط"}
        fail(codes[permission], messages[permission], 403)
    if mobile and permission not in {"cash_manage", "beneficiary_manage", "bank_manage", "external_manage"}:
        access = await mobile_app_access_for_user(db, actor)
        granted = set(access.get("permissions") or []) if access.get("enabled") else set()
        required = {"view": {OPERATIONAL_APP_WRITE, OPERATIONAL_APP_READ},
                    "move": {OPERATIONAL_APP_WRITE}, "reports": {OPERATIONAL_APP_READ},
                    "provider_statements": {"app.page.provider_statements"}}.get(permission, set())
        if not granted.intersection(required):
            fail("operational_app_permission_required", "لا توجد صلاحية لهذه الوظيفة", 403)
    # Legacy handlers retain their owner behavior. The router gate below blocks
    # staff from their unscoped responses, regardless of old browser/native flags.
    return actor, owner, "employee_app" if mobile else "mezan2"


def make_operational_balance_router(db, current_user):
    async def bind_web_page(request: HttpRequest, user=Depends(current_user)):
        from operational_web_page_policy import bind_page_request
        with bind_page_request(user, request):
            yield

    async def native_gate(request: HttpRequest, user=Depends(current_user)):
        path = request.url.path.rstrip("/").split("/operational-balances", 1)[-1]
        actor, owner, _ = await scope(db, user, "workspace")
        if path == "/access" or path.startswith("/access/"):
            # Owner-only checks live on the administration routes. /current
            # remains available to a disabled staff policy to explain denial.
            return
        if user.get("_session_client") == "amasi_mobile" and path.startswith("/provider-statements"):
            allowed = (request.method == "GET" and (path == "/provider-statements/mobile" or
                re.fullmatch(r"/provider-statements/mobile/[a-f0-9]{64}/review", path))) or (
                request.method == "POST" and path == "/provider-statements/mobile/upload")
            if not allowed:
                fail("operational_app_route_not_allowed", "هذه الوظيفة غير متاحة في التطبيق", 403)
            await scope(db, user, "provider_statements")
            return
        if path == "/workspace" or path.startswith("/workspace/"):
            from operational_balance_access import load_access
            from operational_web_page_policy import SCOPE_REPORTS, request_modes
            if (request.method == "GET" and path.startswith("/workspace/specialist/") and
                    path.rsplit("/", 1)[-1] in SCOPE_REPORTS and request_modes(actor) is not None):
                # A page-only grant can see its own empty state. The handler checks the
                # financial scope again before reading any allocated account or opening.
                return
            (await load_access(db, actor, owner)).require_enabled()
            return
        if actor.get("role") != "owner":
            from operational_web_page_policy import request_modes
            modes = request_modes(actor)
            if path == "/inventory" and request.method == "GET" and (modes or {}).get("products.inventory"):
                # The inventory handler removes costs and verifies merchant membership.
                return
            if modes is not None and (path == "/provider-statements" or path.startswith("/provider-statements/")):
                await scope(db, user, "provider_statements")
                return
        if actor.get("role") != "owner":
            # Fail closed for every existing/attached aggregate, export, audit,
            # receipt and mutation route. Scoped staff use the safe workspace
            # adapter; adding an operation grant never reopens legacy APIs.
            fail("operational_workspace_route_required", "استخدم صفحة الأرصدة المخصصة لصلاحياتك", 403)
        if user.get("_session_client") != "amasi_mobile":
            return
        permission = None
        if request.method == "GET":
            if path == "/context" or path == "/inventory-catalog" or path.startswith("/entities/"):
                permission = "view"
            elif path in {"/inventory-purchases", "/inventory"}:
                permission = "reports"
            elif re.fullmatch(r"/(inventory-purchases|supplier-adjustments)/entry/[^/]+/.+", path):
                permission = "move"
            elif path in {"/reports", "/freshness", "/cost-exposure", "/suppliers", "/supplier-invoice-review", "/financial-position", "/movements", "/daily-financial-movements", "/obligations"} or re.fullmatch(r"/accounts/(bank|cash)/[^/]+", path):
                permission = "reports"
            elif path in {"/customer-returns", "/customer-exchanges"}:
                permission = "reports"
            elif re.fullmatch(r"/customer-(returns|exchanges)/(order|entry)/[^/]+", path) or re.fullmatch(r"/customer-returns/shipping-quote/(courier|store_driver)/[^/]+", path):
                permission = "move"
        elif request.method == "POST" and path == "/refresh":
            permission = "reports"
        elif request.method == "POST" and path in {"/delivery-after-start/preview", "/delivery-after-start/confirm"}:
            permission = "bank_manage"
        elif request.method == "POST" and path in {"/movements", "/inventory-purchases", "/supplier-adjustments"}:
            permission = "move"
        elif request.method == "POST" and (path in {"/customer-returns", "/customer-exchanges"}
                or re.fullmatch(r"/customer-returns/[^/]+/confirm",path)
                or re.fullmatch(r"/customer-exchanges/[^/]+/actions",path)):
            permission = "move"
        elif request.method == "POST" and path in {"/entities/cash", "/entities/owner_withdrawal", "/entities/bank", "/entities/external_person"}:
            permission = {"bank": "bank_manage", "cash": "cash_manage",
                          "owner_withdrawal": "beneficiary_manage",
                          "external_person": "external_manage"}[path.rsplit("/", 1)[-1]]
        if permission is None:
            fail("operational_app_route_not_allowed", "هذه الوظيفة غير متاحة في التطبيق", 403)
        await scope(db, user, permission)

    router = APIRouter(prefix="/operational-balances", tags=["Operational balances"],
                       dependencies=[Depends(bind_web_page), Depends(native_gate)])

    def guarded(permission):
        async def dependency(request: HttpRequest, user=Depends(current_user)):
            actor, owner, _ = await scope(db, user, permission)
            actor_id = actor["id"]
            bank_payload = await request.json() if permission == "move" and user.get("_session_client") == "amasi_mobile" else None
            async def verify():
                fresh_actor, fresh_owner, _ = await scope(db, user, permission)
                if fresh_actor["id"] != actor_id or fresh_owner != owner:
                    fail("operational_actor_scope_changed", "تغير ارتباط الحساب؛ أعد تسجيل الدخول", 403)
                if bank_payload is not None:
                    from operational_app_banks import require_assigned_bank
                    path=request.url.path
                    if path.rstrip('/').endswith(('/inventory-purchases','/supplier-adjustments')):
                        # A supplier invoice creates debt/quantity, never a bank movement.
                        pass
                    elif "/customer-returns" in path:
                        if bank_payload.get("status") in {"refunded", "salla_refund_confirmed"} and bank_payload.get("refund_source_type")=="bank":
                            await require_assigned_bank(db,owner,fresh_actor,{"source_account_type":"bank","bank_id":bank_payload.get("refund_source_id")})
                    elif "/customer-exchanges" in path:
                        contribution=bank_payload.get("contribution")
                        if isinstance(contribution,dict):
                            await require_assigned_bank(db,owner,fresh_actor,{"source_account_type":"bank","bank_id":contribution.get("bank_id")})
                    else:
                        await require_assigned_bank(db, owner, fresh_actor, bank_payload)
            token = AUTHORIZATION_GUARD.set(verify)
            try:
                yield user
            finally:
                AUTHORIZATION_GUARD.reset(token)
        return dependency

    manage_guard = guarded("manage")
    move_guard = guarded("move")

    @router.post('/courier-tariffs/aramex-order-status')
    async def aramex_order_status(payload: AramexOrderStatus, user=Depends(guarded('courier_tariff_manage'))):
        from operational_aramex_owner_reconciliation import reconcile_selected
        actor, owner, _ = await scope(db, user, 'courier_tariff_manage')
        if bool(payload.preview_hash) != bool(payload.request_id):
            fail('aramex_confirmation_invalid', 'مرجع الاعتماد مطلوب', 422)
        return await reconcile_selected(db, owner, actor['id'], payload.order_numbers, payload.expected_session_scope,
                                        preview_hash=payload.preview_hash, request_id=payload.request_id)

    @router.get('/courier-tariffs')
    async def courier_tariffs(request: HttpRequest, user=Depends(current_user)):
        async def read_page():
            _, owner, _ = await scope(db, user, 'courier_tariff_manage')
            from operational_courier_tariffs import catalog
            return await catalog(db, owner)

        return await run_visible_report_read(request, read_page)

    @router.post('/courier-tariffs')
    async def approve_courier_tariff(payload: CourierTariffApproval, user=Depends(guarded('courier_tariff_manage'))):
        actor, owner, _ = await scope(db, user, 'courier_tariff_manage')
        from operational_courier_tariffs import approve
        return await approve(db, owner, actor['id'], payload.model_dump())

    @router.get('/ad-account-selection')
    async def ad_selection(request: HttpRequest, user=Depends(current_user)):
        async def read_page():
            _, owner, _ = await scope(db, user, 'ad_selection_manage')
            from operational_ad_selection import catalog
            return await catalog(db, owner)

        return await run_visible_report_read(request, read_page)

    @router.post('/ad-account-selection')
    async def save_ad_selection(payload: AdCatalogSelection, user=Depends(guarded('ad_selection_manage'))):
        actor, owner, _ = await scope(db, user, 'ad_selection_manage')
        from operational_ad_selection import save
        return await save(db, owner, actor['id'], payload.model_dump())

    @router.get('/ad-funding-settings')
    async def ad_funding_settings(request: HttpRequest, user=Depends(current_user)):
        async def read_page():
            _, owner, _ = await scope(db, user, 'ad_selection_manage')
            from operational_ad_funding import catalog
            return await catalog(db, owner)

        return await run_visible_report_read(request, read_page)

    @router.post('/ad-funding-settings')
    async def save_ad_funding_settings(payload: AdFundingSettings, user=Depends(guarded('ad_selection_manage'))):
        actor, owner, _ = await scope(db, user, 'ad_selection_manage')
        from operational_ad_funding import save
        return await save(db, owner, actor['id'], payload.model_dump())

    @router.get('/customer-wallet/context')
    async def customer_wallet_context(request: HttpRequest, user=Depends(current_user)):
        async def read_page():
            actor, owner, _ = await scope(db, user, 'manage')
            from operational_customer_wallet import context
            return await context(db, owner, actor['id'])

        return await run_visible_report_read(request, read_page)

    @router.post('/customer-wallet/snapshot')
    async def customer_wallet_snapshot(payload: CustomerWalletSnapshot, user=Depends(manage_guard)):
        actor, owner, _ = await scope(db, user, 'manage')
        from operational_customer_wallet import save
        result = await save(db, owner, actor['id'], payload.model_dump())
        return {**result, 'session_scope': digest([owner, actor['id']])}

    @router.get('/supplier-adjustments/entry/{supplier_id}/{invoice_number:path}')
    async def supplier_adjustment_entry(request: HttpRequest, supplier_id:str, invoice_number:str, user=Depends(current_user)):
        async def read_page():
            _,owner,_=await scope(db,user,"move")
            from operational_supplier_adjustments import lookup
            return await prepare_in_thread(lookup, await read(db,owner), supplier_id, invoice_number)

        return await run_visible_report_read(request, read_page)

    @router.post('/supplier-adjustments')
    async def supplier_adjustment_create(payload:SupplierAdjustment,user=Depends(move_guard)):
        actor,owner,_=await scope(db,user,"move")
        from operational_supplier_adjustments import save_adjustment
        return await save_adjustment(db,owner,actor['id'],payload.model_dump(),source='employee_app' if user.get('_session_client')=='amasi_mobile' else 'mezan2')

    @router.get('/inventory-catalog')
    async def inventory_catalog(request: HttpRequest, configured: bool = False, user=Depends(current_user)):
        async def read_page():
            _, owner, _ = await scope(db, user, 'view')
            from operational_balance_inventory import catalog
            from operational_purchase_metadata import products, locations
            return {'items':await catalog(db,owner,components_only=configured), 'products':await products(db,owner,inventory_purchase=configured), 'locations':await locations(db,owner,with_occupancy=True)}

        return await run_visible_report_read(request, read_page)

    @router.get('/inventory-products/{product_id}/option-roles')
    async def inventory_option_roles(product_id: str, user=Depends(current_user)):
        from inventory_option_policy import get_policy
        return await get_policy(db, user, product_id)

    @router.put('/inventory-products/{product_id}/option-roles')
    async def update_inventory_option_roles(product_id: str, payload: InventoryOptionRoles, user=Depends(current_user)):
        from inventory_option_policy import save_policy
        return await save_policy(db, user, product_id, payload.model_dump())

    @router.get('/inventory-products/{product_id}/preparation')
    async def read_preparation_rules(product_id: str, user=Depends(current_user)):
        from option_preparation_policy import policy
        return await policy(db, user, product_id)

    @router.put('/inventory-products/{product_id}/preparation')
    async def write_preparation_rules(product_id: str, payload: PreparationRules, user=Depends(current_user)):
        from option_preparation_policy import policy
        return await policy(db, user, product_id, payload.model_dump())

    @router.get('/standalone-inventory/salla')
    async def salla_review(user=Depends(current_user)):
        from standalone_inventory_entry import opening_review
        return await opening_review(db, user)

    @router.post('/standalone-inventory/salla/check')
    async def check_opening_source(product: str, opening: str, user=Depends(current_user)):
        from standalone_inventory_entry import check_source
        return await check_source(db, user, product, opening)

    @router.post('/standalone-inventory/salla/decision')
    async def salla_decision(payload: OpeningDecision | PhysicalDecision, user=Depends(current_user)):
        if isinstance(payload, PhysicalDecision):
            from standalone_inventory_entry import classify_physical
            return await classify_physical(db, user, payload)
        from standalone_inventory_entry import decide
        return await decide(db, user, payload)

    @router.get('/standalone-inventory/context')
    async def standalone_inventory_context(user=Depends(current_user)):
        from standalone_inventory_entry import context
        return await context(db, user)

    @router.post('/standalone-inventory/control')
    async def standalone_inventory_control(payload: EntryControl, user=Depends(current_user)):
        from standalone_inventory_entry import set_control
        return await set_control(db, user, payload.model_dump())

    @router.post('/standalone-inventory/preview')
    async def standalone_inventory_preview(payload: StockOpeningRequest, user=Depends(current_user)):
        from standalone_inventory_entry import preview
        return await preview(db, user, payload.model_dump())

    @router.post('/standalone-inventory/save')
    async def standalone_inventory_save(payload: StockOpeningApproval, user=Depends(current_user)):
        from standalone_inventory_entry import save
        return await save(db, user, payload.model_dump())

    @router.get('/inventory-opening/context')
    async def inventory_opening_context(request: HttpRequest, user=Depends(current_user)):
        async def read_page():
            from operational_opening_inventory import context
            return await context(db, user)

        return await run_visible_report_read(request, read_page)

    @router.post('/inventory-opening/preview')
    async def inventory_opening_preview(request: HttpRequest, payload: StockOpeningRequest, user=Depends(current_user)):
        async def read_page():
            from operational_opening_inventory import preview
            return await preview(db, user, payload.model_dump())

        return await run_visible_report_read(request, read_page)

    @router.post('/inventory-opening/approve')
    async def inventory_opening_approve(payload: StockOpeningApproval, user=Depends(current_user)):
        from operational_opening_inventory import approve
        return await approve(db, user, payload.model_dump())

    @router.get('/inventory')
    async def inventory_availability(request: HttpRequest, user=Depends(current_user)):
        async def read_page():
            from operational_inventory_projection import projection
            from web_page_access import INVENTORY_PAGE, delegated_page_owner

            actor, owner, _ = await scope(db, user, 'reports')
            if actor.get("role") == "owner":
                return await projection(db, owner, include_salla=True)
            if await delegated_page_owner(db, actor, INVENTORY_PAGE) != owner:
                fail("web_page_permission_required", "لا توجد صلاحية لعرض المخزون", 403)
            result = await projection(db, owner)
            fresh_actor, fresh_owner, _ = await scope(db, user, 'reports')
            if fresh_owner != owner or await delegated_page_owner(db, fresh_actor, INVENTORY_PAGE) != owner:
                fail("operational_access_changed", "تغيرت صلاحياتك؛ أعد فتح الصفحة", 409)
            cost_fields = {'unit_cost', 'inventory_value', 'cost_basis', 'operational_unit_cost',
                           'operational_inventory_value', 'operational_currency'}
            def redact_costs():
                return {**result, 'items': [
                    {key: value for key, value in row.items() if key not in cost_fields}
                    for row in checked_rows(result['items'])]}
            return await prepare_in_thread(redact_costs)

        return await run_visible_report_read(request, read_page)

    @router.get('/inventory-purchases')
    async def inventory_purchases(request: HttpRequest, user=Depends(current_user)):
        async def read_page():
            _, owner, _ = await scope(db,user,'reports')
            from operational_balance_inventory import inventory_view
            from operational_inventory_purchase_receipts import enrich_purchases
            return await enrich_purchases(db,owner,await prepare_in_thread(inventory_view, await read(db,owner)))

        return await run_visible_report_read(request, read_page)

    @router.get('/inventory-purchases/entry/{supplier_id}/{invoice_number:path}')
    async def inventory_entry(request: HttpRequest, supplier_id:str, invoice_number:str, user=Depends(current_user)):
        async def read_page():
            _, owner, _ = await scope(db,user,'move')
            from operational_balance_inventory import purchase_view
            state=await read(db,owner)
            from operational_invoice_numbers import references
            def invoice_view():
                invoices=[p for p in checked_rows(state.get('inventory_purchases',[]))
                          if p['supplier_id']==supplier_id and invoice_number.strip() in references(p)]
                if len(invoices)!=1:
                    fail('inventory_invoice_missing','فاتورة الشراء غير موجودة',404)
                return purchase_view(state,invoices[0])
            from operational_inventory_purchase_receipts import enrich_purchase
            return await enrich_purchase(db,owner,await prepare_in_thread(invoice_view))

        return await run_visible_report_read(request, read_page)

    @router.post('/inventory-purchases')
    async def inventory_create(payload:InventoryPurchase,user=Depends(move_guard)):
        actor,owner,source=await scope(db,user,'move')
        from operational_balance_inventory import save_purchase
        from operational_inventory_purchase_receipts import enrich_purchase
        result = await save_purchase(db,owner,actor['id'],payload.model_dump(exclude_none=True),source=source)
        return await enrich_purchase(db,owner,result) if result.get('receipt_tracking_version') == 1 else result

    @router.get('/inventory-purchase-drafts')
    async def inventory_drafts(request: HttpRequest, offset: int = 0, limit: int = 50, user=Depends(current_user)):
        async def read_page():
            _, owner, _ = await scope(db,user,'move')
            if not 0 <= offset <= 10000 or not 1 <= limit <= 100:
                fail('inventory_purchase_draft_page_invalid', 'صفحة المسودات غير صالحة', 422)
            from operational_inventory_purchase_drafts import list_drafts
            return await list_drafts(db,owner,offset,limit)
        return await run_visible_report_read(request,read_page)

    @router.get('/inventory-purchase-drafts/{draft_id}')
    async def inventory_draft(draft_id: str, request: HttpRequest, user=Depends(current_user)):
        async def read_page():
            _, owner, _ = await scope(db,user,'move')
            from operational_inventory_purchase_drafts import load_draft
            return await load_draft(db,owner,draft_id)
        return await run_visible_report_read(request,read_page)

    @router.post('/inventory-purchase-drafts')
    async def inventory_draft_save(payload: InventoryPurchaseDraft, user=Depends(move_guard)):
        actor, owner, source = await scope(db,user,'move')
        from operational_inventory_purchase_drafts import save_draft
        return await save_draft(db,owner,actor['id'],payload.draft_id,payload.expected_revision,
                                payload.invoice.model_dump(exclude_none=True),source=source)

    @router.get('/inventory-purchase-payment-candidates')
    async def inventory_payment_candidates(request: HttpRequest, supplier_id: str, user=Depends(current_user)):
        from operational_inventory_payment_allocation import candidates
        return await run_visible_report_read(request,lambda:candidates(db,user,supplier_id=supplier_id))

    @router.get('/inventory-purchases/{invoice_id}/payment-candidates')
    async def inventory_invoice_payment_candidates(request: HttpRequest, invoice_id: str, user=Depends(current_user)):
        from operational_inventory_payment_allocation import candidates
        return await run_visible_report_read(request,lambda:candidates(db,user,invoice_id))

    @router.post('/inventory-purchases/{invoice_id}/allocate-payment')
    async def inventory_allocate_payment(invoice_id: str, payload: InventoryPaymentAllocation, user=Depends(current_user)):
        from operational_inventory_payment_allocation import allocate
        return await allocate(db,user,invoice_id,payload.model_dump())

    @router.get('/inventory-purchases/{invoice_id}/receiving-context')
    async def inventory_receiving_context(request: HttpRequest, invoice_id: str, user=Depends(current_user)):
        from operational_inventory_purchase_receipts import context as receiving_context
        return await run_visible_report_read(request,lambda:receiving_context(db,user,invoice_id))

    from operational_inventory_purchase_receipts import ReceiptRequest, ReceiptApproval

    @router.post('/inventory-purchases/{invoice_id}/receipts/preview')
    async def inventory_receiving_preview(invoice_id: str, payload: ReceiptRequest, user=Depends(current_user)):
        from operational_inventory_purchase_receipts import preview
        return await preview(db,user,invoice_id,payload.model_dump())

    @router.post('/inventory-purchases/{invoice_id}/receipts/save')
    async def inventory_receiving_save(invoice_id: str, payload: ReceiptApproval, user=Depends(current_user)):
        from operational_inventory_purchase_receipts import save
        return await save(db,user,invoice_id,payload.model_dump())

    from operational_inventory_purchase_returns import ReturnRequest, ReturnApproval, execute
    return_path = '/inventory-purchases/{invoice_id}/receipts/{receipt_id}/returns'

    @router.post(return_path + '/preview')
    async def return_preview(invoice_id: str, receipt_id: str, payload: ReturnRequest, user=Depends(current_user)):
        return await execute(db,user,invoice_id,receipt_id,payload.model_dump(),save=False)

    @router.post(return_path + '/save')
    async def return_save(invoice_id: str, receipt_id: str, payload: ReturnApproval, user=Depends(current_user)):
        return await execute(db,user,invoice_id,receipt_id,payload.model_dump(),save=True)

    def entry_case(case, kind):
        # Write-only users get the minimum case state required to enter/continue
        # an operation, not invoice/contribution histories or balance summaries.
        fields=("id","order_number","items","shipping","status","purchase_status")
        if kind=="returns":
            fields += ("case_type","note","amount","refund_source_type","refund_source_id","refund_source_name","financial_effect")
        if kind=="returns" and case.get("status")=="refunded" and case.get("shipping",{}).get("kind")!="none" and case.get("shipping",{}).get("status")!="completed":
            fields += ("amount","refund_source_type","refund_source_id","refund_reference","refunded_at")
        return {key:case[key] for key in fields if key in case}

    async def case_response(case,kind,user):
        if user.get("_session_client")!="amasi_mobile":return case
        try:await scope(db,user,"reports")
        except HTTPException as exc:
            if exc.status_code!=403:raise
            return entry_case(case,kind)
        return case

    @router.get("/customer-returns/entry/{order_number}")
    async def return_entry(request: HttpRequest, order_number:str,user=Depends(current_user)):
        async def read_page():
            _,owner,_=await scope(db,user,"move")
            from operational_customer_returns import order_view
            order=await order_view(db,owner,order_number)
            cases=(await read(db,owner)).get("customer_returns",[])
            return {"order":order,"items":[entry_case(c,"returns") for c in cases if c["order_number"]==order_number and (c["status"]=="pending" or (c.get("shipping",{}).get("kind")!="none" and c.get("shipping",{}).get("status")!="completed"))]}

        return await run_visible_report_read(request, read_page)

    @router.get("/customer-exchanges/entry/{order_number}")
    async def exchange_entry(request: HttpRequest, order_number:str,user=Depends(current_user)):
        async def read_page():
            _,owner,_=await scope(db,user,"move")
            from operational_balance_exchanges import exchange_order
            order=await exchange_order(db,owner,order_number)
            cases=(await read(db,owner)).get("customer_exchanges",[])
            return {"order":order,"items":[entry_case(c,"exchanges") for c in cases if c["order_number"]==order_number]}

        return await run_visible_report_read(request, read_page)
    async def entity_guard(request: HttpRequest, user=Depends(current_user)):
        from contextlib import asynccontextmanager
        kind = request.url.path.rstrip("/").split("/")[-1]
        permission = {"bank": "bank_manage", "cash": "cash_manage", "owner_withdrawal": "beneficiary_manage"}.get(kind, "manage")
        # The browser's existing external-person workflow remains unchanged.
        # Only the native app gets a strictly owner-only entity-creation route.
        if kind == "external_person" and user.get("_session_client") == "amasi_mobile":
            permission = "external_manage"
        async with asynccontextmanager(guarded(permission))(request, user) as checked:
            yield checked

    @router.get("/context")
    async def context(request: HttpRequest, user=Depends(current_user)):
        async def read_page():
            actor, owner, source = await scope(db, user, "view")
            from operational_financial_position_state import read_financial_position_state
            from fastapi import HTTPException as SnapshotHTTPException
            try:
                # Context needs current fields, never historical audit contents.
                state = await read_financial_position_state(db, owner)
            except SnapshotHTTPException as exc:
                if (exc.status_code == 503 and isinstance(exc.detail, dict)
                        and exc.detail.get("code") == "operational_financial_snapshot_invalid"):
                    # Retain this endpoint's existing current-corruption response.
                    fail("operational_audit_archive_invalid", "تعذر التحقق من اكتمال سجل التدقيق التشغيلي", 503)
                raise
            permissions = {}
            for key in ("view", "move", "manage", "reports"):
                try:
                    await scope(db, user, key)
                    permissions[key] = True
                except Exception as exc:
                    from fastapi import HTTPException
                    if not isinstance(exc, HTTPException):
                        raise
                    permissions[key] = False
            from operational_app_banks import assigned_banks
            banks = await assigned_banks(db, owner, actor) if source == "employee_app" else None
            return {"status": state["status"], "started_at": state["started_at"],
                    "operational_banks": banks,
                    "can_create_cash": actor.get("role") == "owner",
                    "can_create_external_person": actor.get("role") == "owner",
                    "can_select_ad_accounts": actor.get("role") == "owner" and source != "employee_app",
                    "can_configure_ad_funding": actor.get("role") == "owner" and source != "employee_app",
                    "can_manage_inventory_opening": actor.get("role") == "owner" and source != "employee_app",
                    "can_manage_salary_start": actor.get("role") == "owner" and source != "employee_app" and state["status"] == "active",
                    "can_create_owner_withdrawal": actor.get("role") == "owner",
                    "session_scope": digest([owner, actor["id"]]),
                    "opening_count": len(state["openings"]), "permissions": permissions,
                    "issues": state.get("engine", {}).get("issues", []) if permissions["reports"] else []}

        return await run_visible_report_read(request, read_page)

    @router.post('/pos-receivable-binding')
    async def bind_pos(payload: PosReceivableBinding, user=Depends(guarded('bank_manage'))):
        from operational_pos_identity import configure_pos
        actor, owner, _ = await scope(db, user, 'bank_manage')
        return await configure_pos(db, owner, actor['id'], payload.existing_id, payload.expected_session_scope)

    @router.get("/entities/{kind}")
    async def entities_route(request: HttpRequest, kind: PartyType, entry_only: bool = False, user=Depends(current_user)):
        async def read_page():
            actor, owner, source = await scope(db, user, "view")
            if entry_only:
                if kind not in {"supplier", "bank", "cash", "employee_custody"}:
                    fail("operational_entity_kind_invalid", "خيارات الإدخال غير متاحة لهذه الجهة", 422)
                await scope(db, user, "move")
            from operational_balance_sources import entities
            try:
                operational_state = await read(db, owner) if kind == 'ad_account' else None
                funding_options = {'operational_state': operational_state} if operational_state and operational_state.get('ad_funding') else {}
                rows = await entities(db, owner, kind, include_unready=source != "employee_app", **funding_options)
                if kind == 'ad_account':
                    from operational_ad_selection import catalog
                    selected = {r['id'] for r in (await catalog(db, owner))['items'] if r['selected']}
                    rows = [r for r in rows if r.get('integration_account_id') in selected]
                if source == "employee_app" and kind == "employee_custody":
                    from operational_app_banks import assigned_custody
                    own = await assigned_custody(db, owner, actor)
                    rows = [r for r in rows if r["id"] in own]
                if source == "employee_app" and kind in {"bank", "cash"}:
                    from operational_app_banks import assigned_banks
                    allowed = await assigned_banks(db, owner, actor)
                    rows = [r for r in rows if r["id"] in allowed["bank_ids" if kind == "bank" else "cash_ids"]]
                if not entry_only and kind in {"supplier", "employee_custody"}:
                    # Only entry-card balances; no history, audit, or report exposure.
                    projection = await prepare_in_thread(report, await read(db, owner))
                    balances = {(r["party_type"], r["party_id"], r["currency"]): r
                                for r in checked_rows(projection["parties"])}
                    fields = ("custody_remaining",) if kind == "employee_custody" else ("outstanding_payable", "outstanding_receivable")
                    rows = [{**r, **{field: balances.get((kind, r["id"], r["currency"]), {}).get(field, "0.00")
                                    for field in fields}} for r in rows]
                    if kind == "supplier":
                        rows = [{**r, "available_to_pay": format(max(Decimal(r["outstanding_payable"]) - Decimal(r["outstanding_receivable"]), Decimal(0)), ".2f")} for r in rows]
                if entry_only:
                    rows = [r for r in rows if r.get("ready") is not False
                            and r.get("settings_complete") is not False and r.get("currency") == "SAR"]
                return {"items": rows}
            except ValueError as exc:
                if str(exc) not in {"operational_source_rejected", "operational_source_scope_too_large",
                                    "operational_source_owner_mismatch", "shipping_setup_ambiguous",
                                    "operational_entity_kind_invalid", "operational_entity_identity_ambiguous",
                                    "operational_expense_identity_ambiguous", "operational_ad_funding_invalid"}:
                    raise
                fail("operational_entity_setup_incomplete", "إعداد الجهات غير مكتمل أو متعارض؛ يلزم مراجعة المصدر", 409)

        return await run_visible_report_read(request, read_page)

    @router.post("/entities/{kind}")
    async def add_entity(kind: Literal["bank", "cash", "external_person", "operating_expense", "owner_withdrawal"], payload: AddEntity, user=Depends(entity_guard)):
        entity_permission = {"bank": "bank_manage", "cash": "cash_manage",
                             "owner_withdrawal": "beneficiary_manage"}.get(kind, "manage")
        if kind == "external_person" and user.get("_session_client") == "amasi_mobile":
            entity_permission = "external_manage"
        actor, owner, _ = await scope(db, user, entity_permission)
        state = await read(db, owner)
        if state["status"] not in {"draft", "active"}:
            fail("operational_setup_closed", "النظام مغلق للقراءة؛ لا يمكن إضافة جهة")
        from operational_balance_service import accounting_inactive
        await accounting_inactive(db, owner)
        identity = str(uuid5(NAMESPACE_URL, f"operational:{owner}:{kind}:{payload.request_id}"))
        collection = {"bank": "mz2_operational_bank_accounts", "cash": "mz2_financial_accounts", "external_person": "mz2_external_persons_v2",
                      "operating_expense": "expense_categories", "owner_withdrawal": "mz2_operational_owner_beneficiaries_v2"}[kind]
        if kind == "operating_expense":
            identity = "op_expense_" + identity.replace("-", "")
        stamp = now()
        if kind != "external_person" and (payload.phone or payload.notes or payload.person_type != "person"):
            fail("operational_entity_fields_invalid", "هذه الحقول متاحة للجهات الخارجية فقط", 422)
        normalized_external_name = re.sub(r"\s+", " ", payload.name).casefold() if kind == "external_person" else None
        # Do not invalidate in-flight retries from older mobile/browser clients
        # when optional fields are omitted.
        request_body = payload.model_dump(exclude={"phone", "notes", "person_type"})
        if kind == "external_person" and (payload.phone or payload.notes or payload.person_type != "person"):
            request_body.update(phone=payload.phone, notes=payload.notes, person_type=payload.person_type)
        row = {"_id": identity, "id": identity, "user_id": owner, "name": payload.name,
               "display_name": payload.name, "currency": payload.currency, "status": "active", "version": 1,
               "created_at": stamp, "created_by": actor["id"], "updated_at": stamp, "updated_by": actor["id"],
               "operational_request_hash": digest(request_body),
               "audit": [{"action": "create", "actor_id": actor["id"], "at": stamp}]}
        if kind == "bank":
            row.update(account_type="bank", source="operational_balance")
        elif kind == "cash":
            # The canonical collection has a unique (user_id, idempotency_key)
            # index. Existing rows can already occupy the missing-key slot.
            row.update(account_type="cash", external_ref=None, idempotency_key=f"operational-cash:{identity}")
        elif kind == "external_person":
            row.update(kind="external_person", name_lower=normalized_external_name,
                       reference="", person_type=payload.person_type, phone=payload.phone, notes=payload.notes)
        elif kind == "owner_withdrawal":
            row.update(kind="owner_withdrawal", source="operational_balance")
        else:
            # Native MZ2 daily-movement category identity is code, not an
            # accounting account or the separate legacy category tree.
            row.update(code=identity, source="operational_balance")
        existing = await db[collection].find_one({"user_id": owner, "id": identity})
        if not existing and kind == "external_person":
            same_name = await db[collection].find_one(
                {"user_id": owner, "name_lower": normalized_external_name}, {"id": 1})
            if same_name:
                fail("operational_external_name_duplicate", "اسم الجهة الخارجية موجود مسبقًا", 409)
        if not existing:
            try:
                await check_authorization()
                await accounting_inactive(db, owner)
                if (await read(db, owner))["status"] not in {"draft", "active"}:
                    fail("operational_setup_closed", "النظام مغلق للقراءة؛ لا يمكن إضافة جهة")
                await db[collection].insert_one(row)
                existing = row
            except DuplicateKeyError:
                existing = await db[collection].find_one({"user_id": owner, "id": identity})
                if not existing and kind == "external_person":
                    fail("operational_external_name_duplicate", "اسم الجهة الخارجية موجود مسبقًا", 409)
        if not existing or existing.get("operational_request_hash") != row["operational_request_hash"]:
            fail("operational_entity_conflict", "الجهة أو رقم العملية مستخدم من قبل")
        return {"id": ("operational-bank:" + identity) if kind == "bank" else identity, "name": existing["name"], "currency": existing["currency"], "kind": kind}

    @router.get("/salary-start/context")
    async def salary_start_context(request: HttpRequest, user=Depends(current_user)):
        async def read_page():
            actor, owner, _ = await scope(db, user, "manage")
            from operational_salary_start import read_context
            return await read_context(db, owner, actor["id"])

        return await run_visible_report_read(request, read_page)

    @router.post("/salary-start/preview")
    async def salary_start_preview(request: HttpRequest, payload: SalaryStartPreview, user=Depends(current_user)):
        async def read_page():
            actor, owner, _ = await scope(db, user, "manage")
            from operational_salary_start import preview
            return await preview(db, owner, actor["id"], payload.first_day)

        return await run_visible_report_read(request, read_page)

    @router.post("/salary-start/approve")
    async def salary_start_approve(payload: SalaryStartApproval, user=Depends(manage_guard)):
        actor, owner, _ = await scope(db, user, "manage")
        from operational_salary_start import approve
        return await approve(db, owner, actor["id"], payload.model_dump())

    @router.post("/openings")
    async def opening(payload: Opening, user=Depends(manage_guard)):
        actor, owner, _ = await scope(db, user, "manage")
        return await save_opening(db, owner, actor["id"], payload.model_dump())

    @router.post("/finish")
    async def finish(payload: Finish, user=Depends(manage_guard)):
        actor, owner, _ = await scope(db, user, "manage")
        return await save_opening(db, owner, actor["id"], payload.model_dump(), finish=True)

    @router.post("/receipts")
    async def upload(file: UploadFile = File(...), user=Depends(move_guard)):
        actor, owner, source = await scope(db, user, "move")
        from operational_balance_service import active_gate
        await active_gate(db, owner, await read(db, owner))
        content = await file.read(5 * 1024 * 1024 + 1)
        types = {"image/png": b"\x89PNG\r\n\x1a\n", "image/jpeg": b"\xff\xd8\xff", "application/pdf": b"%PDF-"}
        if len(content) > 5 * 1024 * 1024 or file.content_type not in types or not content.startswith(types[file.content_type]):
            fail("operational_receipt_invalid", "أرفق صورة أو PDF صالحًا بحجم لا يتجاوز 5 ميجابايت", 422)
        hashed = sha256(content).hexdigest()
        identity = digest([owner, hashed])
        row = {"_id": identity, "owner_id": owner, "sha256": hashed, "content": content,
               "name": (file.filename or "receipt")[:180], "mime": file.content_type,
               "actor_id": actor["id"], "source": source, "created_at": now()}
        await check_authorization()
        await db[RECEIPTS].update_one({"_id": identity, "owner_id": owner}, {"$setOnInsert": row}, upsert=True)
        return {"id": identity, "name": row["name"]}

    @router.get("/receipts/{receipt_id}")
    async def receipt(receipt_id: str, user=Depends(current_user)):
        actor, owner, source = await scope(db, user, "view")
        query = {"_id": receipt_id, "owner_id": owner}
        row = await db[RECEIPTS].find_one(query)
        if not row:
            fail("operational_receipt_missing", "الإيصال غير متاح", 404)
        return Response(bytes(row["content"]), media_type=row["mime"], headers={
            "Content-Disposition": 'attachment; filename="receipt"', "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store"})

    @router.post("/movements")
    async def movement(payload: Movement, user=Depends(move_guard)):
        actor, owner, source = await scope(db, user, "move")
        if source == "employee_app" and payload.kind == "correction":
            fail("operational_app_route_not_allowed", "تصحيح الأرصدة غير متاح في التطبيق", 403)
        data = payload.model_dump()
        if payload.business_date is None:
            data.pop("business_date")
        # Preserve existing request hashes for in-flight pre-FX mobile movements.
        for field in ("bank_currency", "bank_amount", "bank_fee_amount", "external_operation", "bank_arrival_confirmed", "fee_reference"):
            if data[field] is None:
                data.pop(field)
        if source == "employee_app":
            from operational_app_banks import require_assigned_bank
            await require_assigned_bank(db, owner, actor, data)
        from operational_balance_service import movement_source, prepaid_shipping_cash
        operation = None
        if (payload.kind == "transfer" and payload.party_type == "cash"
                and prepaid_shipping_cash(await read_view(db, {"_id": owner, "owner_id": owner}, {"courier_tariffs": 1}) or {}, payload.party_id)):
            account = await movement_source(db, owner, data, payload.currency)
            if account:
                operation = "accounts.transfer"
                resources = [("cash", payload.party_id), (account["kind"], account["id"])]
        elif payload.party_type == "pos_receivable" and payload.kind != "correction":
            operation = "provider.settle"
            resources = [("pos_receivable", payload.party_id), ("bank", payload.bank_id)]
        on_account = (not payload.allocations and not payload.external_operation
                      and payload.kind in {"payment", "collection", "refund", "transfer", "correction", "wallet_funding"})
        if operation:
            from operational_balance_access import guard_access
            async with guard_access(db, actor, owner, operation, resources):
                result = await create_movement(db, owner, actor["id"], data, source=source, on_account=on_account)
        else:
            result = await create_movement(db, owner, actor["id"], data, source=source, on_account=on_account)
        if source == "employee_app" and result.get("external_balance_snapshot") is not None:
            # Reporting permission is independent from recording a movement.
            # Recheck it AFTER the commit; redact only balances on revocation,
            # while preserving the acknowledgement of the committed operation.
            same_scope = False
            try:
                readable_actor, readable_owner, _ = await scope(db, user, "reports")
                same_scope = readable_actor["id"] == actor["id"] and readable_owner == owner
            except HTTPException:
                pass
            if not same_scope:
                result = {key: value for key, value in result.items() if key != "external_balance_snapshot"}
        return result

    @router.get("/movements")
    async def movements(request: HttpRequest, user=Depends(current_user)):
        async def read_page():
            actor, owner, source = await scope(db, user, "reports")
            from operational_financial_activity import account_scope, scoped_legacy_movements, require_browser_activity_permission
            if source != "employee_app":
                require_browser_activity_permission(actor, "accounting.movements.view")
            allowed = await account_scope(db, owner, actor)
            state = await read(db, owner)
            latest_actor, latest_owner, latest_source = await scope(db, user, "reports")
            if latest_owner != owner or latest_actor["id"] != actor["id"]:
                fail("operational_actor_scope_changed", "تغير نطاق الجلسة؛ أعد فتح الصفحة", 409)
            if latest_source != "employee_app":
                require_browser_activity_permission(latest_actor, "accounting.movements.view")
            allowed = await account_scope(db, owner, latest_actor)
            items = await prepare_in_thread(scoped_legacy_movements, state, allowed)
            return {"items": list(reversed(items))}

        return await run_visible_report_read(request, read_page)

    @router.get("/customer-returns/order/{order_number}")
    async def return_order(request: HttpRequest, order_number: str, user=Depends(current_user)):
        async def read_page():
            _, owner, _ = await scope(db, user, "view")
            from operational_customer_returns import order_view
            return await order_view(db, owner, order_number)

        return await run_visible_report_read(request, read_page)

    @router.get("/customer-exchanges/order/{order_number}")
    async def exchange_order_view(request: HttpRequest, order_number: str, user=Depends(current_user)):
        async def read_page():
            _, owner, _ = await scope(db, user, "view")
            from operational_balance_exchanges import exchange_order
            return await exchange_order(db, owner, order_number)

        return await run_visible_report_read(request, read_page)

    @router.get("/customer-exchanges")
    async def exchange_list(request: HttpRequest, user=Depends(current_user)):
        async def read_page():
            _, owner, _ = await scope(db, user, "view")
            return {"items": list(reversed((await read(db, owner)).get("customer_exchanges", [])))}

        return await run_visible_report_read(request, read_page)

    @router.post("/customer-exchanges")
    async def exchange_create(payload: ExchangeCreate, user=Depends(move_guard)):
        actor, owner, source = await scope(db, user, "move")
        from operational_balance_exchanges import save_exchange
        return await case_response(await save_exchange(db, owner, actor["id"], payload.model_dump(), source=source),"exchanges",user)

    @router.post("/customer-exchanges/{case_id}/actions")
    async def exchange_action(case_id: str, payload: ExchangePurchase | ExchangePaid | ExchangeShipped, user=Depends(move_guard)):
        actor, owner, source = await scope(db, user, "move")
        from operational_balance_exchanges import save_exchange
        return await case_response(await save_exchange(db, owner, actor["id"], payload.model_dump(), case_id=case_id, source=source),"exchanges",user)

    @router.get("/customer-returns")
    async def customer_returns(request: HttpRequest, user=Depends(current_user)):
        async def read_page():
            _, owner, _ = await scope(db, user, "view")
            return {"items": list(reversed((await read(db, owner)).get("customer_returns", [])))}

        return await run_visible_report_read(request, read_page)

    @router.get("/customer-returns/shipping-quote/{kind}/{identity}")
    async def return_shipping_quote(request: HttpRequest, kind: Literal["courier", "store_driver"], identity: str, order_number: str, user=Depends(current_user)):
        async def read_page():
            _, owner, _ = await scope(db, user, "view")
            from operational_customer_returns import shipping_quote
            quote = await shipping_quote(db, owner, kind, identity, now(), order_number)
            return {**quote, "quote_hash": digest(quote)}

        return await run_visible_report_read(request, read_page)

    @router.post("/customer-returns")
    async def create_customer_return(payload: CustomerReturn, user=Depends(move_guard)):
        actor, owner, source = await scope(db, user, "move")
        from operational_customer_returns import save_case
        return await case_response(await save_case(db, owner, actor["id"], payload.model_dump(), source=source),"returns",user)

    @router.post("/customer-returns/{case_id}/confirm")
    async def confirm_customer_return(case_id: str, payload: CustomerReturn, user=Depends(move_guard)):
        actor, owner, source = await scope(db, user, "move")
        from operational_customer_returns import save_case
        return await case_response(await save_case(db, owner, actor["id"], payload.model_dump(), case_id=case_id, source=source),"returns",user)

    @router.get("/obligations")
    async def allocation_choices(request: HttpRequest, party_type: PartyType, party_id: str, user=Depends(current_user)):
        async def choice_scope():
            actor, owner, source = await scope(db, user, "view")
            if source == "employee_app" and actor.get("role") != "owner" and party_type == "employee":
                await scope(db, user, "reports")
            return actor["id"], owner

        def choices(state):
            from operational_financial_activity_runtime import preparation_checkpoint
            result = report(state)
            fields = ("id", "kind", "party_type", "party_id", "currency", "direction", "outstanding", "expected",
                      "available_to_pay", "pending_confirmation", "label", "business_date")
            items = []
            for obligation in result["obligations"]:
                preparation_checkpoint()
                if obligation.get("party_type") == party_type and obligation.get("party_id") == party_id:
                    safe = {key: obligation[key] for key in fields if key in obligation}
                    safe["label"] = obligation.get("label") or "مستحق تشغيلي"
                    items.append(safe)
            return {"items": items}

        async def read_page():
            actor, owner = await choice_scope()
            result = await prepare_in_thread(choices, await read(db, owner))
            if await choice_scope() != (actor, owner):
                fail("operational_actor_scope_changed", "تغير نطاق الجلسة؛ أعد فتح الصفحة", 409)
            return result

        return await run_visible_report_read(request, read_page)

    @router.get("/accounts/{kind}/{identity}")
    async def account_read(request: HttpRequest, kind: Literal["bank", "cash"], identity: str, currency: str = "SAR", user=Depends(current_user)):
        async def read_page():
            actor, owner, source = await scope(db, user, "reports")
            account = await entity(db, owner, kind, identity, currency)
            # reports_read retains tenant reporting scope. Account assignments constrain
            # writes, not reports-only users (who deliberately have no write assignments).
            from operational_balance_service import account_statement
            return await prepare_in_thread(account_statement, await read(db, owner), account)

        return await run_visible_report_read(request, read_page)

    @router.get("/reports")
    async def reports(request: HttpRequest, user=Depends(current_user), position_amounts: bool = False):
        async def read_page():
            actor, owner, _ = await scope(db, user, "reports")
            from operational_balance_completeness import annotate_report_coverage
            from operational_financial_order_labels import attach_order_numbers
            from operational_financial_position_state import read_financial_position_state
            # This report excludes audit and write histories. Keep full packet
            # and manifest checks without materializing discarded audit pages.
            state = await read_financial_position_state(db, owner)
            result = await prepare_in_thread(lambda: annotate_report_coverage(report(
                state, provider_balances_sar=True, provider_balances_net=True, ad_balances_sar=True)))
            if position_amounts:
                from operational_financial_position_core import position_balance
                for party in result["parties"]:
                    party["position_balance"] = position_balance(party, party["party_type"])
            result = await attach_order_numbers(db, owner, result)
            latest_actor, latest_owner, _ = await scope(db, user, "reports")
            if (latest_owner, latest_actor["id"]) != (owner, actor["id"]):
                fail("operational_actor_scope_changed", "تغير ارتباط الحساب؛ أعد تسجيل الدخول", 403)
            result["session_scope"] = digest([owner, actor["id"]])
            return result
        return await run_visible_report_read(request, read_page)

    @router.get("/cost-exposure")
    async def cost_exposure(request: HttpRequest, user=Depends(current_user)):
        async def read_page():
            actor, owner, _ = await scope(db, user, "reports")
            from operational_open_cost_exposure import project
            result = await project(db, owner, await read(db, owner))
            latest_actor, latest_owner, _ = await scope(db, user, "reports")
            if (latest_owner, latest_actor["id"]) != (owner, actor["id"]):
                fail("operational_actor_scope_changed", "تغير ارتباط الحساب؛ أعد تسجيل الدخول", 403)
            return result
        return await run_visible_report_read(request, read_page)

    @router.get("/suppliers")
    async def supplier_accounts(request: HttpRequest, user=Depends(current_user)):
        async def read_page():
            actor, owner, _ = await scope(db, user, "reports")
            from fulfillment_v2_routes import _actor_context, _require_permission
            from operational_balance_service import accounting_inactive
            from operational_supplier_workspace import supplier_workspace
            supplier_context = await _actor_context(db, actor)
            _require_permission(supplier_context, "suppliers.read")
            if supplier_context["merchant_id"] != owner:
                fail("operational_actor_scope_changed", "تغير ارتباط الحساب؛ أعد تسجيل الدخول", 403)
            state = await read(db, owner)
            if state["status"] == "active":
                try:
                    await accounting_inactive(db, owner)
                except HTTPException as exc:
                    if not isinstance(exc.detail, dict) or exc.detail.get("code") != "operational_accounting_active":
                        raise
                    # The saved operational snapshot is not the active
                    # accounting authority.
                    state = {**state, "status": "accounting_active"}
            result = await prepare_in_thread(supplier_workspace, state)
            can_record = False
            if result["active"]:
                try:
                    await scope(db, user, "move")
                    can_record = True
                except HTTPException:
                    pass
            result.update(session_scope=digest([owner, actor["id"]]),
                          permissions={"record_movements": can_record})
            fresh_actor, fresh_owner, _ = await scope(db, user, "reports")
            fresh_context = await _actor_context(db, fresh_actor)
            _require_permission(fresh_context, "suppliers.read")
            if (fresh_owner, fresh_actor["id"], fresh_context["merchant_id"]) != (owner, actor["id"], owner):
                fail("operational_actor_scope_changed", "تغير ارتباط الحساب؛ أعد تسجيل الدخول", 403)
            return result
        return await run_visible_report_read(request, read_page)

    @router.post("/historical-shipping-fees/preview")
    async def historical_shipping_preview(request: HttpRequest, payload: HistoricalShippingPreview, user=Depends(current_user)):
        async def read_page():
            actor, owner, _ = await scope(db, user, "bank_manage")
            from operational_historical_shipping_service import preview
            result = await preview(db, owner, actor["id"], payload.order_number)
            latest_actor, latest_owner, _ = await scope(db, user, "bank_manage")
            if (latest_owner, latest_actor["id"]) != (owner, actor["id"]):
                fail("operational_actor_scope_changed", "تغير ارتباط الحساب؛ أعد فتح الصفحة", 403)
            return result

        return await run_visible_report_read(request, read_page)

    @router.post("/historical-shipping-fees/approve")
    async def historical_shipping_approve(payload: HistoricalShippingApproval, user=Depends(guarded("bank_manage"))):
        actor, owner, _ = await scope(db, user, "bank_manage")
        from operational_historical_shipping_service import approve
        return await approve(db, owner, actor["id"], payload.model_dump())


    @router.get('/provider-history-reviews')
    async def provider_history_candidates(request: HttpRequest, user=Depends(current_user)):
        async def read_page():
            actor, owner, _ = await scope(db, user, 'bank_manage')
            from operational_provider_history_service import candidates
            result = await candidates(db, owner, actor['id'])
            latest_actor, latest_owner, _ = await scope(db, user, 'bank_manage')
            if (latest_owner, latest_actor['id']) != (owner, actor['id']):
                fail("operational_actor_scope_changed", "تغير ارتباط الحساب؛ أعد فتح الصفحة", 403)
            return result

        return await run_visible_report_read(request, read_page)

    @router.post('/provider-history-reviews/approve')
    async def provider_history_approve(payload: ProviderHistoryApproval, user=Depends(guarded('bank_manage'))):
        actor, owner, _ = await scope(db, user, 'bank_manage')
        from operational_provider_history_service import approve
        return await approve(db, owner, actor['id'], payload.model_dump())

    @router.get('/native-purchase-links/{invoice_id}/candidates')
    async def native_purchase_candidates(request: HttpRequest, invoice_id: str, user=Depends(current_user)):
        async def read_page():
            actor, owner, _ = await scope(db, user, 'bank_manage')
            from operational_native_purchase_link_service import candidates
            return await candidates(db, owner, actor['id'], invoice_id)
        return await run_visible_report_read(request, read_page)

    @router.post('/native-purchase-links/preview')
    async def native_purchase_preview(request: HttpRequest, payload: NativePurchaseSelection, user=Depends(current_user)):
        async def read_page():
            actor, owner, _ = await scope(db, user, 'bank_manage')
            from operational_native_purchase_link_service import preview
            return await preview(db, owner, actor['id'], payload.model_dump())
        return await run_visible_report_read(request, read_page)

    @router.post('/native-purchase-links/approve')
    async def native_purchase_approve(payload: NativePurchaseApproval, user=Depends(guarded('bank_manage'))):
        actor, owner, _ = await scope(db, user, 'bank_manage')
        from operational_native_purchase_link_service import approve
        return await approve(db, owner, actor['id'], payload.model_dump())

    async def supplier_report_actor(user, owner_only):
        from fulfillment_v2_routes import _actor_context, _require_permission
        actor, owner, _ = await scope(db, user, "reports")
        if owner_only and actor["id"] != owner:
            fail("supplier_review_owner_required", "معاينة التصحيح متاحة للمالك فقط", 403)
        context = await _actor_context(db, actor)
        _require_permission(context, "suppliers.read")
        if context["merchant_id"] != owner:
            fail("operational_actor_scope_changed", "تغير ارتباط الحساب؛ أعد تسجيل الدخول", 403)
        return actor["id"], owner

    async def read_supplier_review(user, *, owner_only=False, **options):
        from operational_balance_service import accounting_inactive
        from operational_supplier_invoice_preview import supplier_invoice_preview
        actor_id, owner = await supplier_report_actor(user, owner_only)
        result = await supplier_invoice_preview(db, owner, **options)
        # Recheck the actual actor after the snapshot read, including supplier access.
        if await supplier_report_actor(user, owner_only) != (actor_id, owner):
            fail("operational_actor_scope_changed", "تغير ارتباط الحساب؛ أعد تسجيل الدخول", 403)
        await accounting_inactive(db, owner)
        result["session_scope"] = digest([owner, actor_id])
        return result

    @router.get("/supplier-invoice-review")
    async def supplier_invoice_review(request: HttpRequest, user=Depends(current_user), receiving_only: bool = False):
        async def read_page():
            return await read_supplier_review(user, **({"receiving_only": True} if receiving_only else {}))
        return await run_visible_report_read(request, read_page)

    @router.get("/supplier-invoice-review/receiving/{invoice_id}/correction-preview")
    async def receiving_correction_preview(request: HttpRequest, invoice_id: str, expected_as_of: str, expected_revision: int,
                                          user=Depends(current_user)):
        async def read_page():
            return await read_supplier_review(user, owner_only=True, invoice_id=invoice_id,
                                              expected_as_of=expected_as_of, expected_revision=expected_revision)
        return await run_visible_report_read(request, read_page)

    @router.get("/financial-position")
    async def financial_position(request: HttpRequest, user=Depends(current_user),
            view: FinancialPositionView = "all",
            expected_revision: int | None = Query(default=None, ge=0),
            expected_as_of: str | None = Query(default=None, min_length=1, max_length=64),
            expected_started_at: str | None = Query(default=None, min_length=1, max_length=64)):
        async def read_page():
            from operational_financial_report_read import read_financial_position
            return await read_financial_position(db, user, scope=scope, view=view,
                expected_revision=expected_revision, expected_as_of=expected_as_of,
                expected_started_at=expected_started_at)
        return await run_visible_report_read(request, read_page)

    @router.post('/supplier-invoice-review/receiving/currency-repair')
    async def repair_receipt_currency(payload: ReceiptCurrencyRepair, user=Depends(manage_guard)):
        from operational_receipt_currency_repair_service import correct
        actor, owner, _ = await scope(db, user, 'manage')
        return await correct(db, owner, actor['id'], payload.model_dump())

    @router.get("/audit")
    async def audit_route(request: HttpRequest, user=Depends(current_user)):
        async def read_page():
            _, owner, _ = await scope(db, user, "reports")
            state = await read(db, owner)
            return {"items": list(reversed(state["audit"] + state.get("engine", {}).get("audit", [])))}

        return await run_visible_report_read(request, read_page)

    @router.post("/freeze")
    async def freeze_route(payload: Freeze, user=Depends(manage_guard)):
        actor, owner, _ = await scope(db, user, "manage")
        try:
            await refresh(db, owner)
        except HTTPException as exc:
            if not isinstance(exc.detail, dict) or exc.detail.get("code") != "operational_accounting_active":
                raise
            # Accounting activation blocks new operational calculation, but must
            # not block freezing the last verified operational snapshot.
        return await freeze(db, owner, actor["id"], payload.model_dump())

    @router.post("/supplier-returns")
    async def supplier_return_route(payload: SupplierReturn, user=Depends(manage_guard)):
        actor, owner, _ = await scope(db, user, "manage")
        return await supplier_return(db, owner, actor["id"], payload.model_dump())

    from operational_financial_activity_routes import attach_financial_activity_routes
    attach_financial_activity_routes(router, db, current_user, scope)
    from operational_completed_shipping_routes import attach_completed_shipping_routes
    attach_completed_shipping_routes(router, db, current_user, scope, guarded)
    from operational_delivery_confirmation_routes import attach_delivery_confirmation_routes
    attach_delivery_confirmation_routes(router, db, current_user, scope, guarded)
    from operational_driver_adoption_routes import attach_driver_adoption_routes
    attach_driver_adoption_routes(router, db, current_user, scope, guarded)
    from operational_delivery_executor_review_routes import attach_executor_review_routes
    attach_executor_review_routes(router, db, current_user, scope, guarded)
    from operational_cancelled_delivery_routes import attach_cancelled_delivery_routes
    attach_cancelled_delivery_routes(router, db, current_user, scope, guarded)
    from operational_demand_refresh_routes import attach_demand_refresh_routes
    attach_demand_refresh_routes(router, db, current_user, scope)
    from operational_ad_correction_routes import attach_ad_correction_routes
    attach_ad_correction_routes(router, db, current_user, scope)
    from operational_balance_freshness_routes import attach_freshness_routes
    attach_freshness_routes(router, db, current_user, scope)
    from operational_balance_automation_routes import attach_automation_routes
    attach_automation_routes(router, db, current_user, scope)
    from operational_balance_recovery_routes import attach_recovery_routes
    attach_recovery_routes(router, db, current_user, scope)
    from operational_provider_statement_routes import attach_provider_statement_routes
    attach_provider_statement_routes(router, db, current_user, scope, guarded)
    # Read-only owner monitoring routes, isolated from reporting and posting.
    from operational_monitoring_routes import attach_monitoring_routes
    attach_monitoring_routes(router, db, current_user, scope)
    from operational_balance_access_routes import install_access_routes
    install_access_routes(router, db, current_user, scope)
    from operational_balance_workspace import install_workspace_routes
    install_workspace_routes(router, db, current_user, scope)
    from operational_workspace_refunds import install_refund_routes
    install_refund_routes(router, db, current_user, scope)
    from operational_workspace_customer_collections import install_customer_collection_routes
    install_customer_collection_routes(router, db, current_user, scope)
    from operational_workspace_pending import install_pending_command_routes
    install_pending_command_routes(router, db, current_user, scope)
    from operational_completed_payment_recovery_routes import attach_completed_payment_recovery
    attach_completed_payment_recovery(router, db, current_user, scope)
    from operational_payment_integrity_routes import attach_payment_integrity_routes
    attach_payment_integrity_routes(router, db, current_user, scope)
    from operational_salla_schedule_health_routes import attach_salla_schedule_diagnostics
    attach_salla_schedule_diagnostics(router, db, current_user, scope)
    from operational_payment_native_capture_routes import attach_native_capture_preview
    attach_native_capture_preview(router, db, current_user, scope)
    return router
