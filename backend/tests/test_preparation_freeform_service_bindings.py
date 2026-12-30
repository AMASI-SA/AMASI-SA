"""Free-form option services must survive stock-service materialization."""
from copy import deepcopy
from datetime import datetime, timezone

from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient
import pytest

import preparation_piece_operations as pieces
from preparation_piece_line_services import _line_service_context_for_batch


CONTEXTS = (pieces._service_context_for_batch, _line_service_context_for_batch)
OWNER = "freeform-owner"
PRODUCT = "freeform-product"


async def fixture(value_id, fields):
    db = AsyncMongoMockClient().freeform_preparation
    await db["mezan_products_v2"].insert_one({
        "user_id": OWNER, "salla_product_id": PRODUCT,
        "options": [{"id": "name-option", "name": "الاسم", "type": "text", "required": True, "values": []}],
        "mezan_inventory_option_policy": {"revision": 1, "roles": {"name-option": "customization"}},
    })
    await db[pieces.RESOURCES].insert_one({
        "user_id": OWNER, "id": "engraving", "kind": "service",
        "name": "خدمة اسم تجريبية", "unit_cost": 5,
    })
    await db[pieces.BINDINGS].insert_one({
        "user_id": OWNER, "salla_product_id": PRODUCT, "id": "name-binding",
        "option_id": "name-option", "option_name": "الاسم",
        "value_id": value_id, "value_name": "الاسم" if value_id == "__option__" else "عند تعبئة الحقل",
        "mode": "resource", "resource_id": "engraving", "quantity": 1,
    })
    batch = {"id": "test-batch", "lines": [{
        "order_number": "test-order", "order_item_id": "test-line", "product_id": PRODUCT,
        "quantity": 1, "unit_indices": [1], "stock_service_only": True,
        "cabinet_number": "test-cabinet", "file_spec_fields": fields,
    }]}
    return db, batch


@pytest.mark.asyncio
@pytest.mark.parametrize("context", CONTEXTS, ids=("base", "line"))
@pytest.mark.parametrize("value_id", ("__option__", "filled"), ids=("legacy-presence", "filled"))
@pytest.mark.parametrize("stock_service_only", (False, True), ids=("regular", "stock-service"))
async def test_filled_name_materializes_one_piece_without_changing_costs(context, value_id, stock_service_only):
    db, batch = await fixture(value_id, [{"name": "الاسم", "value": "اسم تجريبي"}])
    batch["lines"][0]["stock_service_only"] = stock_service_only
    before_batch = deepcopy(batch)
    before_bindings = await db[pieces.BINDINGS].find({}, {"_id": 0}).to_list(10)
    before_resources = await db[pieces.RESOURCES].find({}, {"_id": 0}).to_list(10)
    plans = await context(db, user_id=OWNER, batch=batch)
    plan = next(iter(plans.values()))
    documents = pieces.build_piece_documents(
        user_id=OWNER, batch=batch,
        registry={"file_number": "PF-TEST", "responsible_employee_id": "preparation-employee"},
        services_by_product={PRODUCT: plan}, assigned_at=datetime.now(timezone.utc),
    )
    assert len(documents) == 1
    piece = documents[0]
    assert bool(piece.get("stock_service_only")) is stock_service_only
    assert piece["responsible_employee_id"] == "preparation-employee"
    if stock_service_only:
        assert piece["cabinet_number"] == "test-cabinet"
    else:
        assert "cabinet_number" not in piece
    assert [row["service_id"] for row in piece["services"]] == ["engraving"]
    assert piece["services"][0]["reference_unit_cost"] == 5
    assert piece["services"][0]["condition"]["value_id"] == value_id
    assert piece["specifications_snapshot"] == batch["lines"][0]["file_spec_fields"]
    assert batch == before_batch
    assert await db[pieces.BINDINGS].find({}, {"_id": 0}).to_list(10) == before_bindings
    assert await db[pieces.RESOURCES].find({}, {"_id": 0}).to_list(10) == before_resources
    assert await db[pieces.PIECES].count_documents({}) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("value_id", ("__option__", "filled"))
async def test_original_name_controls_service_without_crossing_order_lines(value_id):
    db, batch = await fixture(value_id, [{"name": "تعليمات الطباعة", "value": "صياغة مختلفة"}])
    first = batch["lines"][0]
    first["service_spec_fields"] = [{"name": "الاسم", "value": "اسم تجريبي"}]
    batch["lines"].append({**first, "order_item_id": "another-line",
        "service_spec_fields": [{"name": "ملاحظات", "value": "نص مختلف"}],
        "file_spec_fields": [{"name": "الاسم", "value": "عنوان عرض فقط"}]})
    before = deepcopy(batch)
    plans = list((await _line_service_context_for_batch(db, user_id=OWNER, batch=batch)).values())
    assert [row["service_id"] for row in plans[0]["services"]] == ["engraving"]
    assert plans[1]["services"] == []
    assert batch == before


@pytest.mark.asyncio
@pytest.mark.parametrize("value_id", ("__option__", "filled"))
async def test_empty_original_snapshot_does_not_select_a_service_from_pdf_wording(value_id):
    db, batch = await fixture(value_id, [{"name": "الاسم", "value": "عنوان للطباعة فقط"}])
    batch["lines"][0]["service_spec_fields"] = []
    plans = await _line_service_context_for_batch(db, user_id=OWNER, batch=batch)
    assert next(iter(plans.values()))["services"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("value_id", ("__option__", "filled"))
async def test_freeform_informational_option_still_has_no_preparation_service(value_id):
    db, batch = await fixture(value_id, [{"name": "الاسم", "value": "اسم تجريبي"}])
    await db["mezan_products_v2"].update_one({}, {"$set": {
        "mezan_inventory_option_policy.roles.name-option": "informational",
    }})
    plans = await _line_service_context_for_batch(db, user_id=OWNER, batch=batch)
    assert next(iter(plans.values()))["services"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("value_id", ("__option__", "filled"))
@pytest.mark.parametrize("fields", ([], [{"name": "الاسم", "value": "  "}], [{"name": "ملاحظات", "value": "اسم تجريبي"}]))
async def test_absent_or_empty_name_does_not_invent_a_service(value_id, fields):
    db, batch = await fixture(value_id, fields)
    plans = await _line_service_context_for_batch(db, user_id=OWNER, batch=batch)
    plan = next(iter(plans.values()))
    assert plan["services"] == []
    with pytest.raises(HTTPException) as error:
        pieces.build_piece_documents(
            user_id=OWNER, batch=batch,
            registry={"file_number": "PF-TEST", "responsible_employee_id": "preparation-employee"},
            services_by_product={PRODUCT: plan}, assigned_at=datetime.now(timezone.utc),
        )
    assert error.value.detail["code"] == "stock_service_link_required"
