from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import unicodedata

import fitz
import pytest
from fastapi import HTTPException

from supplier_dispatch_pdf import (
    _assert_saved_customer_options_preserved,
    build_supplier_dispatch_pdf,
)
from preparation_piece_operations import PIECES
from reviewed_preparation_batches import BATCHES


def _source():
    return {
        "order_number": "279700001",
        "order_item_id": "item-1",
        "file_spec_fields": [
            {"spec_key": "size", "name": "المقاس", "value": "42"},
            {"spec_key": "color", "name": "اللون", "value": "أخضر"},
            {"spec_key": "name", "name": "الاسم", "value": "محمد"},
            {"spec_key": "text", "name": "العبارة", "value": "دام عزك"},
        ],
    }


def _piece():
    return {"piece_id": "piece-1", "order_item_id": "item-1"}


def test_supplier_guard_accepts_complete_saved_customer_options():
    line = SimpleNamespace(
        customer_name="محمد",
        size="42",
        color="أخضر",
        note="دام عزك",
        product_options={"العبارة": "دام عزك"},
    )
    _assert_saved_customer_options_preserved(_source(), line, piece=_piece())


def test_supplier_guard_allows_products_without_saved_customer_options():
    source = {"order_number": "279700002", "order_item_id": "item-2", "file_spec_fields": []}
    line = SimpleNamespace(customer_name=None, size=None, color=None, note=None, product_options={})
    _assert_saved_customer_options_preserved(source, line, piece={"piece_id": "piece-2"})


def test_supplier_guard_blocks_partial_supplier_pdf():
    line = SimpleNamespace(
        customer_name="محمد",
        size=None,
        color="أخضر",
        note=None,
        product_options={},
    )
    with pytest.raises(HTTPException) as exc:
        _assert_saved_customer_options_preserved(_source(), line, piece=_piece())

    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "supplier_dispatch_customer_options_incomplete"
    assert "size" in exc.value.detail["missing_fields"]
    assert "note" in exc.value.detail["missing_fields"]


@pytest.mark.asyncio
async def test_supplier_pdf_prints_all_saved_fields_in_salla_order_without_ellipsis():
    fields = [
        {"name": "العبارة خارج الفنجان", "value": "Samaher"},
        {"name": "العبارة داخل الفنجان على الجانب", "value":
         "ألا ياغزال في عيونك سهوم الموت وفي مبسمك جنة وفي شوفتك راحه"},
        {"name": "العبارة داخل الفنجان في الأسفل", "value": "من بعدك ياغزال"},
    ]
    db = {PIECES: MagicMock(), BATCHES: MagicMock()}
    db[PIECES].find.return_value.to_list = AsyncMock(return_value=[{
        "user_id": "merchant", "piece_id": "piece-one", "batch_id": "batch-one",
        "order_item_id": "item-one", "unit_index": 1,
    }])
    db[BATCHES].find.return_value.to_list = AsyncMock(return_value=[{
        "user_id": "merchant", "id": "batch-one", "lines": [{
            "order_number": "288180853", "order_item_id": "item-one", "unit_index": 1,
            "file_spec_fields": fields, "order_date": "2026-09-23",
        }],
    }])
    pdf = await build_supplier_dispatch_pdf(db, user_id="merchant", dispatch={
        "piece_ids": ["piece-one"], "supplier_name": "المورد",
        "sent_by_name": "الموظف", "file_number": "SUP-96",
    })
    with fitz.open(stream=pdf, filetype="pdf") as document:
        page = document[0]
        printed = unicodedata.normalize("NFKC", page.get_text())
        assert [printed.index(field["name"]) for field in fields] == sorted(
            printed.index(field["name"]) for field in fields
        )
        assert "Samaher" in printed
        assert "ألا ياغزال في عيونك سهوم الموت" in printed.replace("\n", " ")
        assert "وفي مبسمك جنة وفي شوفتك راحه" in printed.replace("\n", " ")
        assert "من بعدك ياغزال" in printed.replace("\n", " ")
        assert "…" not in printed and "..." not in printed
        assert len(page.get_images(full=True)) >= 1
        assert max(block[3] for block in page.get_text("blocks")) < page.rect.height / 3


@pytest.mark.asyncio
async def test_reprint_nine_pieces_uses_frozen_options_without_reassignment(monkeypatch):
    from copy import deepcopy
    import supplier_dispatch_pdf as supplier_pdf

    source = _source()
    source.update(size="old", color="old", customer_name="old", note="old",
                  product_options={"النوع": "old"})
    source["file_spec_fields"].append({"name": "النوع", "value": "custom"})
    pieces = [dict(_piece(), piece_id=f"piece-{i}", batch_id="batch",
                   unit_index=i) for i in range(1, 10)]
    from preparation_pdf_unit_card_expansion import split_quantity_card_note
    rows = [dict(source, unit_index=i, unit_indices=[i], source_line_quantity=9,
                 note="دام عزك | " + split_quantity_card_note(9, i))
            for i in range(1, 10)]
    batch = {"user_id": "merchant", "id": "batch", "lines": rows}
    dispatch = {"piece_ids": [p["piece_id"] for p in pieces]}
    original = deepcopy((batch, pieces, dispatch))
    db = {PIECES: MagicMock(), BATCHES: MagicMock()}
    db[PIECES].find.return_value.to_list = AsyncMock(return_value=pieces)
    db[BATCHES].find.return_value.to_list = AsyncMock(return_value=[batch])
    render = MagicMock(return_value=b"pdf")
    monkeypatch.setattr(supplier_pdf, "generate_amasi_product_file_pdf", render)
    await build_supplier_dispatch_pdf(db, user_id="merchant", dispatch=dispatch)
    lines = render.call_args.args[0]
    assert len(lines) == len({line.barcode_payload for line in lines}) == 9
    for i, line in enumerate(lines, 1):
        assert line.preparation_note == split_quantity_card_note(9, i)
        assert (line.size, line.color, line.customer_name, line.note) == (
            "42", "أخضر", "محمد", "دام عزك")
        assert line.product_options["النوع"] == "custom"
    assert original == (batch, pieces, dispatch)
    for collection in db.values():
        assert all(call[0] == "find" for call in collection.method_calls)
