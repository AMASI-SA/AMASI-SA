"""Synthetic read-only cabinet label endpoint and actual vector PDF contracts."""
import copy
import re

import httpx
import pymupdf
import pytest
from fastapi import FastAPI, Request
from reportlab.lib.units import mm

from warehouse_cabinet_label_pdf import _barcode, render_cabinet_label_pack
from warehouse_location_routes import CABINETS, LOCATIONS, WAREHOUSES
from warehouse_room_routes import ROOMS, make_warehouse_room_router
from web_page_access import FIELD, WAREHOUSES_PAGE, enforce_web_catalog_access


class ReadCollection:
    """Deliberately no writer methods: read route may not mutate any data."""
    def __init__(self, rows):
        self.rows = rows

    def find(self, query, projection):
        def matches(row):
            return all((key in row) == value["$exists"] if isinstance(value, dict)
                       else row.get(key) == value for key, value in query.items())
        selected = []
        for row in self.rows:
            if matches(row):
                if any(projection.values()):
                    selected.append({key: copy.deepcopy(value) for key, value in row.items() if projection.get(key)})
                else:
                    selected.append(copy.deepcopy(row))
        return ReadCursor(selected)

    async def find_one(self, query, projection):
        rows = await self.find(query, projection).to_list(length=1)
        return rows[0] if rows else None


class ReadCursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, key, direction):
        self.rows.sort(key=lambda row: row[key], reverse=direction == -1)
        return self

    async def to_list(self, length):
        return self.rows[:length]


class ReadDB(dict):
    def __getitem__(self, name):
        return ReadCollection(super().__getitem__(name))

    __getattr__ = __getitem__


@pytest.fixture
def records():
    owner = "owner-1"
    branch = {"id": "branch-1", "code": "WH01", "name": "فرع الرياض", "city": "الرياض", "user_id": owner, "status": "active"}
    section = {"id": "section-1", "section_number": 1, "name": "التخزين", "warehouse_id": branch["id"], "user_id": owner, "status": "active"}
    cabinet = {"id": "cabinet-1", "code": "S01-C12", "cabinet_number": 12, "length": 2, "width": 3,
               "total_locations": 6, "location_numbering": "cabinet-column-row", "user_id": owner,
               "warehouse_id": branch["id"], "room_id": section["id"], "status": "active"}
    rows = [
        {"id": f"loc-{i}", "number": i+1, "row": i//3+1, "column": i%3+1,
         "code": f"STORED-CODE-{i+1}", "barcode_value": f"REAL-SCAN-{i+1}", "user_id": owner,
         "warehouse_id": branch["id"], "cabinet_id": cabinet["id"], "state": "disabled" if i==2 else "empty",
         "occupancy": {"secret": "MUST-NOT-APPEAR"}}
        for i in range(6)
    ]
    rows[3]["display_code"] = "12-1-2"
    del rows[4]["barcode_value"]  # Legacy exact stored code, not generated.
    rows[5]["barcode_value"] = "LEGACY_UNDERSCORE"
    return branch, section, cabinet, rows


def _code39_rendered(page):
    """Decode actual PDF bar/space widths, independently of the PDF generator."""
    patterns = {
        "nwnnwnwnn":"*", "nnnwwnwnn":"0", "wnnwnnnnw":"1", "nnwwnnnnw":"2",
        "wnwwnnnnn":"3", "nnnwwnnnw":"4", "wnnwwnnnn":"5", "nnwwwnnnn":"6",
        "nnnwnnwnw":"7", "wnnwnnwnn":"8", "nnwwnnwnn":"9", "wnnnnwnnw":"A",
        "nnwnnwnnw":"B", "wnwnnwnnn":"C", "nnnnwwnnw":"D", "wnnnwwnnn":"E",
        "nnwnwwnnn":"F", "nnnnnwwnw":"G", "wnnnnwwnn":"H", "nnwnnwwnn":"I",
        "nnnnwwwnn":"J", "wnnnnnnww":"K", "nnwnnnnww":"L", "wnwnnnnwn":"M",
        "nnnnwnnww":"N", "wnnnwnnwn":"O", "nnwnwnnwn":"P", "nnnnnnwww":"Q",
        "wnnnnnwwn":"R", "nnwnnnwwn":"S", "nnnnwnwwn":"T", "wwnnnnnnw":"U",
        "nwwnnnnnw":"V", "wwwnnnnnn":"W", "nwnnwnnnw":"X", "wwnnwnnnn":"Y",
        "nwwnwnnnn":"Z", "nwnnnnwnw":"-", "wwnnnnwnn":".", "nwwnnnwnn":" ",
    }
    bars = sorted((d["rect"] for d in page.get_drawings() if d["fill"] == (0.0,0.0,0.0)), key=lambda r: r.x0)
    assert bars and all(abs(rect.height-34*mm) < .01 for rect in bars)
    assert bars[-1].x1-bars[0].x0 < 165*mm
    # Quiet zones inside the printed page, beyond the native barcode.
    assert bars[0].x0 - 8*mm >= 10*mm and page.rect.width - 8*mm - bars[-1].x1 >= 10*mm
    widths = []
    for index, bar in enumerate(bars):
        if index:
            widths.append(bar.x0-bars[index-1].x1)
        widths.append(bar.width)
    narrow = min(widths)
    units = "".join("w" if width > narrow*2 else "n" for width in widths)
    assert all(abs(width - (3 if unit=="w" else 1)*narrow) < .01 for width, unit in zip(widths,units))
    decoded = []
    for pos in range(0,len(units),10):
        decoded.append(patterns[units[pos:pos+9]])
        if pos+9 < len(units):
            assert units[pos+9] == "n"  # Inter-character gap.
    value = "".join(decoded)
    assert value[0] == value[-1] == "*"
    return value[1:-1]


def test_complete_a4_pack_and_native_scanner_identity(records):
    branch, section, cabinet, rows = records
    document = pymupdf.open(stream=render_cabinet_label_pack(branch, section, cabinet, rows), filetype="pdf")
    assert len(document) == 1 + cabinet["width"] + cabinet["total_locations"]
    assert all(abs(page.rect.width-210*mm) < .01 and abs(page.rect.height-297*mm) < .01 for page in document)
    assert "WH01-S01-C12" in document[0].get_text()
    assert all(f"WH01-S01-C12-C{i:02d}" in document[i].get_text() for i in range(1,4))
    expected_displays = ["12-1-1", "12-2-1", "12-3-1", "12-1-2", "12-2-2", "12-3-2"]
    for index, row in enumerate(rows):
        page = document[4+index]
        value = row.get("barcode_value", row["code"])
        assert expected_displays[index] in page.get_text()
        assert value in page.get_text()
        assert "MUST-NOT-APPEAR" not in page.get_text()
        if index < 5:
            assert _code39_rendered(page) == value
        else:
            barcode = _barcode(value)
            assert barcode.validated == value
            assert type(barcode).__name__ == "Code128"
            bars = [item["rect"] for item in page.get_drawings() if item["fill"] == (0.0,0.0,0.0)]
            assert bars and all(abs(bar.height - 34*mm) < .01 for bar in bars)


@pytest.mark.parametrize("mode,first_label,headers", [("cabinet-row-slot","12-1-1",2),("legacy","001",3)])
def test_legacy_visible_numbering_keeps_original_scanner_value(records, mode, first_label, headers):
    branch, section, cabinet, rows = records
    cabinet["location_numbering"] = mode
    for row in rows:
        row.pop("display_code", None)
    doc = pymupdf.open(stream=render_cabinet_label_pack(branch, section, cabinet, rows), filetype="pdf")
    assert len(doc) == 1 + headers + len(rows)
    slot = doc[1+headers]
    assert first_label in slot.get_text().splitlines()
    assert _code39_rendered(slot) == rows[0]["barcode_value"]


@pytest.mark.parametrize("corruption", ["missing", "duplicate_scanner", "invalid", "coordinate", "duplicate_display"])
def test_invalid_or_incomplete_labels_fail_closed(records, corruption):
    branch, section, cabinet, rows = records
    if corruption == "missing":
        rows.pop()
    elif corruption == "duplicate_scanner":
        rows[1]["barcode_value"] = rows[0]["barcode_value"]
    elif corruption == "invalid":
        rows[1]["barcode_value"] = "الباركود"
    elif corruption == "coordinate":
        rows[1]["row"] = 5
    else:
        rows[1]["display_code"] = "12-1-1"
    with pytest.raises(ValueError):
        render_cabinet_label_pack(branch, section, cabinet, rows)


@pytest.mark.asyncio
async def test_pdf_endpoint_owner_bound_delegate_read_only_and_no_writes(records):
    branch, section, cabinet, rows = records
    owner = {"id": "owner-1", "role": "owner"}
    delegate = {"id": "staff-1", "created_by": owner["id"], "role": "staff",
                FIELD: {"owner_id": owner["id"], "grants": [{"id": WAREHOUSES_PAGE, "mode": "read"}]}}
    denied = {**delegate, FIELD: {"owner_id": owner["id"], "grants": []}}
    foreign = {"id": "owner-2", "role": "owner"}
    users = {"owner": owner, "delegate": delegate, "denied": denied, "foreign": foreign}
    db = ReadDB({WAREHOUSES:[branch], ROOMS:[section], CABINETS:[cabinet], LOCATIONS:rows, "users":[owner,foreign]})
    original = copy.deepcopy(dict(db))
    app = FastAPI()
    async def current_user(request: Request):
        user = users[request.headers.get("x-test-actor", "owner")]
        enforce_web_catalog_access(user, request.url.path, request.method, request.query_params)
        return user
    app.include_router(make_warehouse_room_router(db, current_user), prefix="/api")
    path = "/api/warehouse-locations-v2/cabinets/cabinet-1/labels.pdf"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for actor in ["owner","delegate"]:
            result = await client.get(path, headers={"x-test-actor":actor})
            assert result.status_code == 200, result.text
            assert result.headers["content-type"] == "application/pdf"
            assert result.headers["cache-control"] == "private, no-store"
            assert result.headers["content-disposition"] == 'attachment; filename="warehouse-cabinet-WH01-S01-C12.pdf"'
            doc = pymupdf.open(stream=result.content, filetype="pdf")
            assert len(doc)==10 and _code39_rendered(doc[4])=="REAL-SCAN-1"
        assert (await client.get(path,headers={"x-test-actor":"foreign"})).status_code == 404
        assert (await client.get(path,headers={"x-test-actor":"denied"})).status_code == 403
        assert dict(db) == original
        rows.pop()
        result = await client.get(path)
        assert result.status_code == 409
        assert result.json()["detail"]["code"] == "warehouse_label_pack_incomplete"
