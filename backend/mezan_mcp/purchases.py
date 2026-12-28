"""Owner-bound MCP facade over the native inventory purchase lifecycle."""
from __future__ import annotations
from datetime import date
import json
import os
from typing import Literal
from zoneinfo import ZoneInfo
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from .google_ads import BINDINGS, binding_id
from .security import Principal

READ_SCOPE = "mezan:purchases:read"
WRITE_SCOPE = "mezan:purchases:write"
CONTEXT = "mezan_inventory_purchase_context"
SUPPLIER_PREVIEW = "mezan_inventory_supplier_preview"
SUPPLIER_EXECUTE = "mezan_inventory_supplier_execute"
PREVIEW = "mezan_inventory_purchase_preview"
EXECUTE = "mezan_inventory_purchase_execute"
PAYMENT_CONTEXT = "mezan_inventory_purchase_payment_context"
PAYMENT_PREVIEW = "mezan_inventory_purchase_payment_preview"
PAYMENT_EXECUTE = "mezan_inventory_purchase_payment_execute"
WRITE_NAMES = frozenset({SUPPLIER_EXECUTE, EXECUTE, PAYMENT_EXECUTE})
NAMES = WRITE_NAMES | {CONTEXT, SUPPLIER_PREVIEW, PREVIEW, PAYMENT_CONTEXT, PAYMENT_PREVIEW}


def fail(code, status=409):
    raise HTTPException(status, {"code": "purchases_mcp_" + code})


def enabled():
    return os.environ.get("MEZAN_MCP_PURCHASES_READ_ENABLED", "").lower() == "true"


def write_enabled():
    return enabled() and os.environ.get("MEZAN_MCP_PURCHASES_WRITE_ENABLED", "").lower() == "true"


def operator_owner_binding(issuer, subject, tenant_id):
    raw = os.environ.get("MEZAN_MCP_PURCHASES_OWNER_BINDING", "")
    if not raw:
        return None
    keys = {"schema_version", "issuer", "subject", "tenant_id", "actor_id",
            "enabled", "purchases_read_enabled", "purchases_write_enabled"}
    try:
        if len(raw) > 4096:
            raise ValueError()
        value = json.loads(raw)
        if (not isinstance(value, dict) or set(value) != keys
                or type(value["schema_version"]) is not int or value["schema_version"] != 1
                or any(type(value[k]) is not bool for k in ("enabled", "purchases_read_enabled", "purchases_write_enabled"))
                or any(not isinstance(value[k], str) or not value[k] or len(value[k]) > 512 or value[k] != value[k].strip()
                       for k in ("issuer", "subject", "tenant_id", "actor_id"))
                or value["actor_id"] != value["tenant_id"]):
            raise ValueError()
    except (TypeError, ValueError):
        fail("binding_config_invalid", 403)
    return value if (value["issuer"], value["subject"], value["tenant_id"]) == (issuer, subject, tenant_id) else None


async def resolve_actor(db, principal: Principal, *, write=False):
    if not enabled() or READ_SCOPE not in principal.scopes:
        fail("read_scope_required", 403)
    if write and (not write_enabled() or WRITE_SCOPE not in principal.scopes):
        fail("write_scope_required", 403)
    issuer = os.environ.get("MEZAN_MCP_OAUTH_ISSUER", "").strip()
    if not issuer:
        fail("binding_required", 403)
    binding = await db[BINDINGS].find_one({"_id": binding_id(issuer, principal.subject, principal.tenant_id)},
        {"issuer": 1, "subject": 1, "tenant_id": 1, "actor_id": 1, "enabled": 1,
         "purchases_read_enabled": 1, "purchases_write_enabled": 1})
    if binding is None:
        binding = operator_owner_binding(issuer, principal.subject, principal.tenant_id)
    if (not binding or binding.get("enabled") is not True or binding.get("purchases_read_enabled") is not True
            or (binding.get("issuer"), binding.get("subject"), binding.get("tenant_id")) !=
            (issuer, principal.subject, principal.tenant_id) or binding.get("actor_id") != principal.tenant_id):
        fail("binding_required", 403)
    if write and binding.get("purchases_write_enabled") is not True:
        fail("write_binding_required", 403)
    actor = await db.users.find_one({"id": binding["actor_id"]}, {"_id": 0, "id": 1, "role": 1,
                      "disabled": 1, "is_active": 1, "deleted_at": 1})
    if (not actor or actor.get("role") != "owner" or actor.get("disabled")
            or actor.get("is_active") is False or actor.get("deleted_at")):
        fail("active_owner_required", 403)
    return actor


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Context(Input):
    section: Literal["suppliers", "supplier_categories", "payment_accounts", "products", "locations", "status"] = "status"
    query: str = Field(default="", max_length=200)
    offset: int = Field(default=0, ge=0, le=100000)
    limit: int = Field(default=25, ge=1, le=50)


class Supplier(Input):
    company_name: str = Field(min_length=1, max_length=120)
    category_ids: list[str] = Field(min_length=1, max_length=50)


class Selection(Input):
    option_id: str = Field(min_length=1, max_length=200)
    value_id: str = Field(min_length=1, max_length=200)


class Customization(Input):
    option_id: str = Field(min_length=1, max_length=200)
    value: str = Field(min_length=1, max_length=1000)


class Configuration(Input):
    state: Literal["raw", "ready"]
    selections: list[Selection] = Field(default_factory=list, max_length=100)
    inputs: list[Customization] = Field(default_factory=list, max_length=100)
    deferred_option_ids: list[str] = Field(max_length=100)


class Line(Input):
    item_id: str = Field(min_length=1, max_length=200)
    kind: Literal["product", "component"] = "product"
    purchase_configuration: Configuration
    inventory_option_policy_revision: int = Field(ge=0)
    location_id: str | None = Field(default=None, min_length=1, max_length=200)
    quantity: int = Field(gt=0, le=100000)
    unit_price: str | None = Field(default=None, min_length=1, max_length=30)
    line_total: str | None = Field(default=None, min_length=1, max_length=30)
    tax: str = Field(min_length=1, max_length=30)
    supplier_product_url: str | None = Field(default=None, max_length=2000)


class LandedCosts(Input):
    shipping: str = Field(default="0.00", min_length=1, max_length=30)
    discount: str = Field(default="0.00", min_length=1, max_length=30)
    payment_fee: str = Field(default="0.00", min_length=1, max_length=30)


class Purchase(Input):
    invoice_currency: Literal["SAR", "USD"] | None = None
    exchange_rate: str | None = Field(default=None, min_length=1, max_length=30)
    idempotency_key: str = Field(pattern=r"^[A-Za-z0-9_-]{8,128}$")
    supplier_id: str = Field(min_length=1, max_length=200)
    supplier_invoice_number: str = Field(min_length=1, max_length=160)
    invoice_date: str = Field(min_length=10, max_length=10)
    lines: list[Line] = Field(min_length=1, max_length=100)
    landed_costs: LandedCosts | None = None


class Confirmation(Input):
    confirmation_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirmed: Literal[True]

    @field_validator("confirmed", mode="before")
    @classmethod
    def explicit_confirmation(cls, value):
        if value is not True:
            raise ValueError("explicit_confirmation_required")
        return value


class SupplierExecute(Supplier, Confirmation):
    pass


class PurchaseExecute(Purchase, Confirmation):
    pass


class PaymentContext(Input):
    invoice_id: str = Field(min_length=1, max_length=200)
    offset: int = Field(default=0, ge=0, le=1000)
    limit: int = Field(default=25, ge=1, le=50)


class Payment(Input):
    invoice_id: str = Field(min_length=1, max_length=200)
    business_date: str = Field(min_length=10, max_length=10)
    amount: str = Field(min_length=1, max_length=30)
    mode: Literal["allocate_existing", "record_already_paid"]
    movement_id: str | None = Field(default=None, min_length=1, max_length=200)
    source_account_type: Literal["bank", "cash", "employee_custody"] | None = None
    source_account_id: str | None = Field(default=None, min_length=1, max_length=200)
    reference: str | None = Field(default=None, min_length=1, max_length=160)


class PaymentExecute(Payment, Confirmation):
    pass


MODELS = {CONTEXT: Context, SUPPLIER_PREVIEW: Supplier, SUPPLIER_EXECUTE: SupplierExecute,
          PREVIEW: Purchase, EXECUTE: PurchaseExecute, PAYMENT_CONTEXT: PaymentContext,
          PAYMENT_PREVIEW: Payment, PAYMENT_EXECUTE: PaymentExecute}


def descriptors(factory):
    if not enabled():
        return []
    definitions = {
        CONTEXT: ("Purchase selections", "Read exact native supplier, category, payment-account, product configurations and warehouse-location IDs. Choose section and paginate. For products pass the exact SKU or Mezan ID, including hidden products. Inventory costs are native item costs; do not invent GL account IDs. For new products use the existing product preview/execute with hidden visibility."),
        SUPPLIER_PREVIEW: ("Preview inventory supplier", "Check the active native supplier or preview a new one with existing supplier-category IDs. Read only. If an existing company matches, reuse its supplier ID."),
        SUPPLIER_EXECUTE: ("Confirm inventory supplier", "Create the exact reviewed supplier, or return the already-existing matching supplier. Use the supplied preview digest and explicit user confirmation."),
        PREVIEW: ("Preview inventory invoice", "Read-only native validation and landed-cost allocation. Submit one line per exact size/color configuration, including deferred_option_ids (empty when none), unit price before landed adjustments, total line tax in SAR and optional HTTPS supplier product URL. Supplier invoice/order reference is mandatory. Shipping, discount and payment fee are invoice-inclusive. No purchase, payment, receipt or available stock change."),
        EXECUTE: ("Record inventory invoice", "Save the exact previewed invoice with matching digest and explicit user confirmation. Use the same idempotency key for an identical request; supplier invoice reference is unique. Records native operational invoice only, not supplier order, payment or receipt."),
        PAYMENT_CONTEXT: ("Find recorded payment", "Read unallocated recorded supplier payments for an exact saved inventory invoice. Prefer linking a payment that already exists. No writes."),
        PAYMENT_PREVIEW: ("Preview purchase payment record", "Read-only. To allocate an existing movement choose allocate_existing and its exact movement_id; to record a payment already made outside Mezan use record_already_paid, native source account ID and actual reference. No new payment or bank transfer. Amount in SAR. Business date is allocation date for allocate_existing, actual payment date otherwise."),
        PAYMENT_EXECUTE: ("Confirm purchase payment record", "With explicit user confirmation record only a payment already made, or allocate an existing movement. No bank API, supplier payment, purchase order or physical receipt. Repeat identical request/digest to reconcile; never use a different reference to retry."),
    }
    result = []
    for name, (title, description) in definitions.items():
        write = name in WRITE_NAMES
        if write and not write_enabled():
            continue
        tool = factory(name, title, description)
        tool["inputSchema"] = MODELS[name].model_json_schema()
        scopes = [os.environ.get("MEZAN_MCP_REQUIRED_SCOPE", "mezan:read"), READ_SCOPE] + ([WRITE_SCOPE] if write else [])
        security = [{"type": "oauth2", "scopes": scopes}]
        tool["securitySchemes"] = security
        tool["_meta"]["securitySchemes"] = security
        tool["annotations"].update(readOnlyHint=not write, destructiveHint=write, idempotentHint=True)
        result.append(tool)
    return result


def fields(row, *names):
    return {key: row[key] for key in names if key in row}


def page(rows, command):
    query = command.query.casefold() if isinstance(command, Context) else ""
    if query:
        rows = [row for row in rows if any(query in str(row.get(key, "")).casefold()
                    for key in ("id", "name", "sku", "code", "reference"))]
    rows = sorted(rows, key=lambda row: (str(row.get("name", "")), str(row.get("id", ""))))
    stop = command.offset + command.limit
    return {"items": rows[command.offset:stop], "total": len(rows),
            "next_offset": stop if stop < len(rows) else None}


def supplier_output(row):
    return fields(row, "id", "company_name", "status", "category_ids")


def purchase_output(row):
    result = fields(row, "id", "invoice_id", "obligation_id", "supplier_id", "supplier_name",
                    "invoice_number", "supplier_invoice_number", "invoice_date", "currency",
                    "invoice_currency", "exchange_rate", "source_landed_costs",
                    "net", "tax", "gross", "settled", "outstanding", "credit", "adjusted_gross",
                    "receipt_tracking_version", "physical_stock_status", "landed_costs", "merchandise_net", "receipt_basis")
    result["lines"] = [fields(line, "item_id", "kind", "name", "sku", "quantity", "unit", "unit_price",
                              "net", "tax", "gross", "landed_cost_allocation", "merchandise_net",
                              "price_basis", "source_unit_price", "source_line_total", "source_tax",
                              "landed_unit_cost", "purchase_line_key", "location_id", "location_name",
                              "inventory_option_policy_revision", "returned_quantity", "remaining_quantity",
                              "supplier_product_url", "physical_stock_status") |
                      {"purchase_configuration": fields(line.get("purchase_configuration") or {}, "state", "selections", "deferred_option_ids"),
                       "purchase_option_labels": [fields(label, "option_id", "name", "value_id", "value_name")
                          for label in line.get("purchase_option_labels", []) if label.get("value_id")]}
                       for line in row.get("lines", [])]
    return result


async def context(db, owner, command):
    from operational_balance_sources import entities
    from operational_balance_store import read
    from operational_balance_service import active_gate
    from operational_purchase_metadata import products, locations
    from operational_balance_inventory import catalog
    from component_category_policy import COMPONENT_CATEGORIES
    state = await read(db, owner)
    if command.section == "status":
        blocker = None
        try:
            await active_gate(db, owner, state)
        except HTTPException as exc:
            blocker = (exc.detail or {}).get("code", "operational_inactive") if isinstance(exc.detail, dict) else "operational_inactive"
        return {"status": state["status"], "invoice_recording_ready": blocker is None,
                "blocker": blocker, "write_tools_enabled": write_enabled(), "currency": "SAR",
                "supplier_payable": "native_supplier_identity", "inventory_cost": "native_purchase_line",
                "physical_receipt_separate": True, "new_product_visibility": "hidden",
                "new_product_tools": ["mezan_product_preview", "mezan_product_execute"]}
    if command.section in {"suppliers", "payment_accounts"}:
        kinds = ["supplier"] if command.section == "suppliers" else ["bank", "cash", "employee_custody"]
        result, errors = [], {}
        for kind in kinds:
            try:
                for row in await entities(db, owner, kind, include_unready=True, operational_state=state):
                    result.append(fields(row, "id", "name", "currency", "kind", "setup_issue") | {"ready": row.get("ready") is not False})
            except (ValueError, HTTPException):
                errors[kind] = "native_entity_context_unavailable"
        return {**page(result, command), "unavailable_sections": errors}
    if command.section == "supplier_categories":
        from operational_balance_sources import usable
        stored = await db[COMPONENT_CATEGORIES].find({"user_id": owner}, {"_id": 0, "id": 1, "name": 1, "status": 1,
                    "archived": 1, "deleted_at": 1, "active": 1, "is_active": 1}).to_list(20001)
        if len(stored) > 20000 or len({r.get("id") for r in stored}) != len(stored):
            fail("category_context_ambiguous")
        return page([fields(r, "id", "name") for r in stored if usable(r) and not r.get("archived") and not r.get("deleted_at")], command)
    if command.section == "locations":
        return page([fields(r, "id", "name", "code", "warehouse_id", "warehouse_name") for r in await locations(db, owner)], command)
    if not command.query:
        fail("product_query_required", 422)
    all_products = await products(db, owner, inventory_purchase=True)
    all_products += await catalog(db, owner, components_only=True)
    result = page(all_products, command)
    result["items"] = [fields(row, "id", "kind", "name", "sku", "unit", "salla_hidden",
                     "options", "configuration_issues", "selection_combinations",
                     "conditional_rules_verified", "configuration_contract_version",
                     "physical_option_ids", "inventory_option_policy_revision") for row in result["items"]]
    return result


async def supplier(db, actor, command, *, execute=False, authorize=None):
    from mezan_supplier_management_routes import (MEZAN_SUPPLIERS_V2, MezanSupplierWriteRequest,
        _normalized, create_native_supplier)
    from fulfillment_v2_routes import _actor_context
    from supplier_category_service_policy import supplier_category_selection
    from operational_balance_store import digest
    native = MezanSupplierWriteRequest(company_name=command.company_name, category_ids=command.category_ids)
    owner = actor["id"]
    await supplier_category_selection(db, user_id=owner, category_ids=native.category_ids, service_ids=[])
    stored = await db[MEZAN_SUPPLIERS_V2].find({"user_id": owner}, {"_id": 0, "id": 1, "company_name": 1,
            "_lc_company_name": 1, "status": 1, "category_ids": 1}).to_list(20001)
    if len(stored) > 20000:
        fail("supplier_context_incomplete")
    normalized = _normalized(native.company_name)
    rows = [row for row in stored if row.get("_lc_company_name") == normalized
            or _normalized(row.get("company_name")) == normalized]
    if len(rows) > 1:
        fail("supplier_identity_ambiguous")
    existing = rows[0] if rows else None
    if existing and (not existing.get("id") or not existing.get("company_name")):
        fail("supplier_identity_ambiguous")
    if existing and existing.get("status") != "active":
        fail("supplier_inactive")
    planned = digest(["purchase-supplier-create-v1", owner, native.model_dump()])
    existing_digest = digest(["purchase-supplier-reuse-v1", owner, supplier_output(existing)]) if existing else None
    if not execute:
        return {"action": "reuse" if existing else "create", "supplier": supplier_output(existing) if existing else
                {"company_name": native.company_name, "category_ids": native.category_ids},
                "confirmation_digest": existing_digest or planned, "writes": False}
    if existing:
        if command.confirmation_digest == existing_digest or (command.confirmation_digest == planned
                and set(existing.get("category_ids") or []) == set(native.category_ids)):
            await authorize()
            return {"action": "reuse", "supplier": supplier_output(existing)}
        fail("confirmation_changed")
    if command.confirmation_digest != planned:
        fail("confirmation_changed")
    try:
        result = await create_native_supplier(db, await _actor_context(db, actor), native, authorize=authorize)
    except HTTPException as exc:
        if not isinstance(exc.detail, dict) or exc.detail.get("code") != "supplier_company_name_exists":
            raise
        # No second insert on an uncertain conflict; ask for fresh readback.
        fail("supplier_already_exists")
    return {"action": "created", "supplier": supplier_output(result["supplier"])}


def purchase_payload(owner, command):
    from operational_balance_routes import InventoryPurchase
    from operational_balance_store import digest
    values = command.model_dump(exclude={"idempotency_key", "confirmed", "confirmation_digest"}, exclude_none=True)
    native = InventoryPurchase.model_validate({**values, "request_id": "mcp-purchase-" + digest([owner, command.idempotency_key]),
                        "expected_session_scope": digest([owner, owner]), "receipt_tracking_version": 1})
    return native.model_dump(exclude_none=True)


async def invoice(db, actor, command, *, execute=False):
    from operational_balance_inventory import preview_purchase, purchase_confirmation_digest, save_purchase
    owner = actor["id"]
    payload = purchase_payload(owner, command)
    if execute:
        result = await save_purchase(db, owner, owner, payload, confirmation_digest=command.confirmation_digest)
        return {"invoice": purchase_output(result), "payment_recorded": False, "physical_receipt_recorded": False}
    result = await preview_purchase(db, owner, owner, payload)
    return {"invoice": purchase_output(result), "confirmation_digest": purchase_confirmation_digest(result),
            "writes": False, "payment_recorded": False, "physical_receipt_recorded": False}


async def payment_context(db, actor, command):
    from operational_inventory_payment_allocation import candidates
    result = await candidates(db, actor, command.invoice_id)
    items = [fields(row, "id", "amount", "allocated", "available", "currency", "business_date",
                    "reference", "bank_id", "bank_kind", "bank_name") for row in result["items"]]
    return {**page(items, command), "truncated": result["truncated"],
            "invoice": purchase_output(result["invoice"]), "cash_effect": "0.00"}


async def payment(db, actor, command, *, execute=False):
    from operational_balance_store import digest, read, replay, now
    from operational_balance_service import active_gate, entity, money, fmt, create_movement
    from operational_balance_sources import instant
    from operational_inventory_payment_allocation import _invoice, candidates, allocate
    from operational_supplier_adjustments import invoice_view
    owner = actor["id"]
    state = await read(db, owner)
    native_invoice = _invoice(state, command.invoice_id)
    amount = fmt(money(command.amount))
    view = invoice_view(state, "inventory", native_invoice)
    receipt = {"invoice_id": command.invoice_id, "amount": amount, "business_date": command.business_date,
               "mode": command.mode}
    if command.mode == "allocate_existing":
        if not command.movement_id or any((command.source_account_id, command.source_account_type, command.reference)):
            fail("allocation_fields_invalid", 422)
        request = {"request_id": "mcp-allocate-" + digest([owner, command.invoice_id, command.movement_id]),
                   "expected_session_scope": digest([owner, owner]), "movement_id": command.movement_id,
                   "amount": amount, "business_date": command.business_date}
        action, replay_payload = "inventory_payment_allocation:" + owner, {**request, "invoice_id": command.invoice_id}
        receipt["movement_id"] = command.movement_id
    else:
        if command.movement_id or not all((command.source_account_id, command.source_account_type, command.reference)):
            fail("payment_evidence_required", 422)
        from operational_balance_routes import Movement
        request = Movement.model_validate({"request_id": "mcp-record-payment-" + digest([owner, command.source_account_id, command.reference]),
            "expected_session_scope": digest([owner, owner]), "direction": "outgoing", "party_type": "supplier",
            "party_id": native_invoice["supplier_id"], "bank_id": command.source_account_id,
            "source_account_type": command.source_account_type, "amount": amount, "currency": "SAR",
            "business_date": command.business_date, "kind": "payment", "reference": command.reference,
            "allocations": [{"obligation_id": native_invoice["obligation_id"], "amount": amount}]}).model_dump()
        for field in ("bank_currency", "bank_amount", "bank_fee_amount", "external_operation", "bank_arrival_confirmed", "fee_reference"):
            if request[field] is None:
                request.pop(field)
        action, replay_payload = "movement:" + owner, request
        receipt.update(source_account_id=command.source_account_id, source_account_type=command.source_account_type, reference=command.reference)
    confirmation = digest(["mcp-purchase-payment-v1", owner, command.invoice_id, action, request])
    prior = replay(state, action, replay_payload)
    if prior is not None and prior.get("_operational_rejected"):
        raise HTTPException(prior["status"], prior["detail"])
    if prior is None:
        await active_gate(db, owner, state)
        if money(amount) > money(view["outstanding"], zero=True):
            fail("payment_exceeds_invoice", 422)
        try:
            day = date.fromisoformat(command.business_date)
            lower = instant(state["started_at"]).astimezone(ZoneInfo("Asia/Riyadh")).date()
            if command.mode == "allocate_existing":
                lower = max(lower, date.fromisoformat(native_invoice["invoice_date"]))
            if day.isoformat() != command.business_date or not lower <= day <= instant(now()).astimezone(ZoneInfo("Asia/Riyadh")).date():
                raise ValueError()
        except (TypeError, ValueError):
            fail("payment_date_invalid", 422)
        if command.mode == "allocate_existing":
            available = await candidates(db, actor, command.invoice_id)
            found = [row for row in available["items"] if row["id"] == command.movement_id]
            if len(found) != 1 or money(amount) > money(found[0]["available"]) or day < date.fromisoformat(found[0]["business_date"]):
                fail("payment_movement_unavailable")
        else:
            await entity(db, owner, command.source_account_type, command.source_account_id, "SAR")
            if any(row.get("bank_id") == command.source_account_id and str(row.get("reference") or "").strip() == command.reference for row in state["movements"]):
                fail("payment_reference_already_recorded")
    if execute:
        if command.confirmation_digest != confirmation:
            fail("confirmation_changed")
        # Native CAS validates amount, account and allocations. It does not
        # communicate with a bank/supplier or create a physical receipt.
        result = await allocate(db, actor, command.invoice_id, request) if command.mode == "allocate_existing" else await create_movement(db, owner, owner, request)
        return {"payment": fields(result, "id", "movement_id", "invoice_id", "allocated_amount", "amount",
                                  "available", "business_date", "financial_effect", "cash_effect"),
                "invoice_id": command.invoice_id, "bank_transfer_executed": False, "physical_receipt_recorded": False}
    return {"payment": receipt, "invoice": purchase_output(view), "already_recorded": prior is not None,
            "confirmation_digest": confirmation, "writes": False, "bank_transfer_executed": False}


async def invoke(db, name, principal, arguments):
    from operational_balance_store import AUTHORIZATION_GUARD
    actor = await resolve_actor(db, principal, write=name in WRITE_NAMES)
    command = MODELS[name].model_validate(arguments)

    async def authorize():
        await resolve_actor(db, principal, write=True)

    token = AUTHORIZATION_GUARD.set(authorize) if name in WRITE_NAMES else None
    try:
        if name == CONTEXT:
            result = await context(db, actor["id"], command)
        elif name in {SUPPLIER_PREVIEW, SUPPLIER_EXECUTE}:
            result = await supplier(db, actor, command, execute=name == SUPPLIER_EXECUTE, authorize=authorize)
        elif name in {PREVIEW, EXECUTE}:
            result = await invoice(db, actor, command, execute=name == EXECUTE)
        elif name == PAYMENT_CONTEXT:
            result = await payment_context(db, actor, command)
        else:
            result = await payment(db, actor, command, execute=name == PAYMENT_EXECUTE)
        if len(json.dumps(result, ensure_ascii=False, default=str).encode()) > 1024 * 1024:
            fail("response_limit", 422)
        await resolve_actor(db, principal, write=name in WRITE_NAMES)
        return result
    finally:
        if token is not None:
            AUTHORIZATION_GUARD.reset(token)
