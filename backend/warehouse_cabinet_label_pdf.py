"""Read-only A4 cabinet label packs; slot barcodes encode stored scanner identities."""
from __future__ import annotations

import io
import re
from typing import Any

from reportlab.graphics.barcode.code128 import Code128
from reportlab.graphics.barcode.code39 import Standard39
from reportlab.lib.colors import HexColor, black
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen.canvas import Canvas

from fulfillment_batch_pdf import _ar, _register_font
from warehouse_location_labels import location_label_fields

_MAX_LOCATIONS = 5000
_CODE39 = re.compile(r"[A-Z0-9 .$/+%\-]+")
_PRINTABLE = re.compile(r"[\x20-\x7e]+")


def _positive(value: Any) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError("invalid cabinet coordinates")
    return value


def _identity(value: Any) -> str:
    if not isinstance(value, str) or value != value.strip() or not _PRINTABLE.fullmatch(value):
        raise ValueError("missing or malformed stored label identity")
    return value


def _slot_rows(cabinet: dict, locations: list[dict]) -> list[tuple[str, str]]:
    length = _positive(cabinet.get("length"))
    width = _positive(cabinet.get("width"))
    total = _positive(cabinet.get("total_locations"))
    if total != length * width or total > _MAX_LOCATIONS or len(locations) != total:
        raise ValueError("incomplete cabinet locations")
    mode = cabinet.get("location_numbering") or "legacy"
    seen_ids, seen_codes, seen_display = set(), set(), set()
    labels = []
    for number, location in enumerate(locations, 1):
        if (location.get("number") != number or location.get("row") != (number - 1)//width+1
                or location.get("column") != (number - 1)%width+1):
            raise ValueError("inconsistent cabinet coordinates")
        location_id = _identity(location.get("id"))
        # Older native location rows may not have barcode_value; their stored
        # location code is the scanner identity. Never reconstruct either value.
        barcode_value = location.get("barcode_value")
        code = _identity(location.get("code") if barcode_value in (None, "") else barcode_value)
        display = location.get("display_code")
        if display in (None, ""):
            if mode == "legacy":
                display = f"{number:03d}"
            else:
                display = location_label_fields(
                    {"location_numbering": mode}, _positive(cabinet.get("cabinet_number")), location,
                ).get("display_code")
        display = _identity(display)
        if location_id in seen_ids or code in seen_codes or display in seen_display:
            raise ValueError("duplicate cabinet label identity")
        seen_ids.add(location_id)
        seen_codes.add(code)
        seen_display.add(display)
        labels.append((display, code))
    return labels


def _barcode(code: str):
    # Generated codes are Code39, with no appended check digit (the scanner
    # must return the exact persisted string). Legacy ASCII codes containing
    # underscores cannot be represented by plain Code39; Code128 preserves them
    # losslessly instead of silently dropping a character.
    barcode_type = Standard39 if _CODE39.fullmatch(code) else Code128
    options = {"checksum": False, "stop": True, "ratio": 3} if barcode_type is Standard39 else {}
    barcode = barcode_type(code, barWidth=0.5*mm, barHeight=34*mm, quiet=True, **options)
    available = 165*mm
    if barcode.width > available:
        # Fixed quiet zone means width doesn't scale linearly with barWidth.
        barcode = barcode_type(code, barWidth=0.33*mm, barHeight=34*mm, quiet=True, **options)
    if barcode.width > available:
        barcode = barcode_type(code, barWidth=0.25*mm, barHeight=34*mm, quiet=True, **options)
    if barcode.width > available or barcode.validated != code:
        raise ValueError("scanner identity cannot fit the existing physical label")
    return barcode


def render_cabinet_label_pack(branch: dict, section: dict, cabinet: dict, locations: list[dict]) -> bytes:
    """Render one A4 portrait page per cabinet, column/legacy row, and slot."""
    labels = _slot_rows(cabinet, locations)
    cabinet_number = str(cabinet.get("cabinet_number") or cabinet.get("code") or "")
    if not cabinet_number:
        raise ValueError("missing cabinet number")
    base_code = _identity(branch.get("code")) + "-" + _identity(cabinet.get("code"))
    section_number = section.get("section_number") or section.get("room_number")
    branch_label = " — ".join(str(value) for value in (branch.get("name"), branch.get("city"),
        f"قسم {section_number}" if section_number else None, section.get("name")) if value)
    regular, bold = _register_font()
    output = io.BytesIO()
    page = Canvas(output, pagesize=A4, pageCompression=1)
    page.setTitle(f"MEZAN OS - {base_code} - Cabinet labels")
    page.setAuthor("MEZAN OS")
    width, height = A4
    purple = HexColor("#5B21B6")
    dark = HexColor("#0F172A")

    def centered(text: str, y: float, font: str, size: int, *, arabic: bool = True) -> None:
        text = _ar(text) if arabic else text
        max_width = 170*mm
        measured = pdfmetrics.stringWidth(text, font, size)
        if measured > max_width:
            size = size*max_width/measured
        page.setFont(font, size)
        page.drawCentredString(width/2, y, text)

    def label(eyebrow: str, value: str, code: str, *, scan: bool = False) -> None:
        barcode = _barcode(code) if scan else None
        page.setStrokeColor(purple)
        page.setLineWidth(8*mm)
        page.rect(4*mm, 4*mm, width-8*mm, height-8*mm, stroke=1, fill=0)
        page.setFillColor(purple)
        centered("MEZAN OS", height-22*mm, "Helvetica-Bold", 20, arabic=False)
        page.setFillColor(dark)
        centered(eyebrow, height-76*mm, bold, 26)
        centered(value, height-126*mm, bold, 96)
        centered(branch_label, height-153*mm, regular, 18)
        if scan:
            centered("امسح الباركود قبل وضع المنتج", height-165*mm, regular, 18)
            page.setFillColor(black)
            barcode.drawOn(page, (width-barcode.width)/2, 65*mm)
        centered(code, (49 if scan else 103)*mm, "Courier-Bold", 22, arabic=False)
        page.showPage()

    label("رقم الدولاب", cabinet_number, base_code)
    compact = cabinet.get("location_numbering") == "cabinet-row-slot"
    count = cabinet["length"] if compact else cabinet["width"]
    for number in range(1, count+1):
        label(f"الدولاب {cabinet_number}", f"{'صف' if compact else 'عمود'} {number}", f"{base_code}-C{number:02d}")
    for display, code in labels:
        label(f"الدولاب {cabinet_number} — الخانة", display, code, scan=True)
    page.save()
    return output.getvalue()
