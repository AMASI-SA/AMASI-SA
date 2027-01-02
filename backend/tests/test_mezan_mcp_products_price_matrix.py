"""Private characterization only; not part of the future two-path patch."""
import json
import math

import pytest
from fastapi import HTTPException

from tests.test_mezan_mcp_products_write import h, seed, OWNER, PRODUCTS, control, bridge


CASES = [
    ("missing", "OMIT", {"amount": 279}, {"sale_price": 239}),
    ("null", None, {"amount": 279}, {"sale_price": 239}),
    ("empty", "", {"amount": 279}, {"sale_price": 239}),
    ("invalid", "not-a-price", {"amount": 279}, {"sale_price": 239}),
    ("bool-regular-true", True, 279, {"sale_price": 0.5}),
    ("bool-regular-false", False, 279, {"sale_price": 1}),
    ("nonfinite-regular-nan", float("nan"), 279, {"sale_price": 239}),
    ("nonfinite-regular-inf", float("inf"), 279, {"sale_price": 239}),
    ("null-regular-bool-price", None, True, {"sale_price": 0.5}),
    ("null-regular-bool-amount", None, {"amount": True}, {"sale_price": 0.5}),
    ("null-regular-nan-price", None, float("nan"), {"sale_price": 239}),
    ("null-regular-inf-price", None, float("inf"), {"sale_price": 239}),
    ("unknown", None, None, {"sale_price": 239}),
    ("zero-discount", 279, 279, {"sale_price": 0}),
    ("equal", 279, 279, {"sale_price": 279}),
    ("greater", 279, 279, {"sale_price": 280}),
    ("explicit-price", None, None, {"price": 279, "sale_price": 239}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("label,regular,price,changes", CASES, ids=[row[0] for row in CASES])
async def test_private_preview_boundary_observation_keeps_provider_and_catalogue_untouched(h, tmp_path, label, regular, price, changes):
    db, provider = h
    await seed(db, provider)
    if regular == "OMIT":
        provider.products["123"].pop("regular_price", None)
    else:
        provider.products["123"]["regular_price"] = regular
    provider.products["123"]["price"] = price
    before = await db[PRODUCTS].find_one({"user_id": OWNER["id"]})
    native_price = control._price_snapshot(provider.products["123"])["price"]
    if isinstance(native_price, float) and not math.isfinite(native_price):
        native_price = "nan" if math.isnan(native_price) else "infinity"
    record = {"case": label, "native_price_observation": native_price,
              "classification": "Characterization only, not approval of native parser malformed-value behavior"}
    try:
        result = await bridge.preview(db, OWNER, {"action": "update", "product_id": "123",
            "idempotency_key": "matrix-" + label, "changes": changes})
        record.update(outcome=result["status"], provider_write_attempted=result["provider_write_attempted"])
    except (HTTPException, ValueError, OverflowError) as error:
        record.update(outcome=type(error).__name__)
        if isinstance(error, HTTPException):
            record.update(status=error.status_code, code=error.detail.get("code") if isinstance(error.detail, dict) else None)
    record["native_draft_count"] = await db[control.DRAFTS].count_documents({"user_id": OWNER["id"]})
    assert not provider.writes
    assert await db[PRODUCTS].find_one({"user_id": OWNER["id"]}) == before
    record["provider_mutations"] = 0
    record["catalogue_unchanged"] = True
    (tmp_path / "price-observation.json").write_text(json.dumps(record, allow_nan=False, indent=2) + "\n", encoding="utf-8")
