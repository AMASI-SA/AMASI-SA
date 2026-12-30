from io import BytesIO

import pytest
from openpyxl import load_workbook

from competitor_observatory.exports import make_pdf, make_xlsx


def report():
    return {"products": [{"title": "سلسال تجريبي", "rank": 64, "previous_rank": 863, "delta_rank": 799,
                          "price": 45.5, "currency": "SAR", "rating": None, "rating_count": None,
                          "availability": None, "url": "https://catalog.example/products/p1"}],
            "comparison": {"current_at": "2026-12-30T12:00:00+00:00", "baseline_at": "2026-12-29T20:00:00+00:00",
                           "gap_hours": 16, "mode": "previous", "baseline_only": False}}


def test_xlsx_preserves_arabic_unknowns_and_rank_arithmetic():
    data = make_xlsx(report())
    wb = load_workbook(BytesIO(data))
    ws = wb["مرصد المنتجات"]
    assert ws.sheet_view.rightToLeft
    assert ws["A2"].value == "سلسال تجريبي"
    assert ws["B2"].value == 64 and ws["C2"].value == 863 and ws["D2"].value == 799
    assert ws["I2"].value is None and ws["J2"].value is None
    assert ws["O2"].hyperlink.target == "https://catalog.example/products/p1"
    assert wb["سياق المقارنة"]["B4"].value == 16


def test_export_rows_keep_independent_source_context_and_currency():
    data = report()
    data["products"][0].update(source_id="list-one", store_name="متجر اصطناعي", scope="قائمة أولى", rating_delta=.3, rating_count_delta=2)
    data["products"].append({**data["products"][0], "source_id": "list-two", "scope": "قائمة ثانية", "rank": 1, "currency": "USD"})
    ws = load_workbook(BytesIO(make_xlsx(data)))["مرصد المنتجات"]
    assert ws["N2"].value == "list-one" and ws["N3"].value == "list-two"
    assert ws["Q2"].value == "قائمة أولى" and ws["Q3"].value == "قائمة ثانية"
    assert ws["F2"].value == "SAR" and ws["F3"].value == "USD"
    pdf = make_pdf(data)
    assert pdf.startswith(b"%PDF-")  # Per-row context is also checked in rendered review evidence.


@pytest.mark.parametrize("title", ["=HYPERLINK(\"https://catalog.example\")", "+1+1", "-1+1", "@SUM(1,2)", "   =1+1", "\x00=1+1"])
def test_scraped_titles_cannot_become_excel_formulas(title):
    data = report()
    data["products"][0]["title"] = title
    cell = load_workbook(BytesIO(make_xlsx(data)))["مرصد المنتجات"]["A2"]
    assert cell.data_type != "f"
    assert cell.value.startswith("'")


def test_export_refuses_silent_truncation():
    data = report()
    data["total"] = 5001
    for writer in [make_xlsx, make_pdf]:
        with pytest.raises(ValueError, match="export_limit_exceeded"):
            writer(data)


def test_pdf_embeds_arabic_font_and_direct_product_link():
    data = make_pdf(report())
    assert data.startswith(b"%PDF-")
    assert b"NotoSansArabic" in data
    assert b"https://catalog.example/products/p1" in data
    assert b"/Type /Page" in data


def test_embedded_font_covers_shaped_arabic_report_labels():
    from pathlib import Path
    from arabic_reshaper import reshape
    from reportlab.pdfbase.ttfonts import TTFont
    from competitor_observatory.exports import _NOTE

    font = TTFont("ObservedFontCoverage", str(Path(__file__).parents[1] / "fonts/NotoSansArabic-SemiBold.ttf"))
    text = _NOTE + "مرصد المنافسين والمنتجات الرابحة التقييم المنتج الحالي السابق عدد التقييمات"
    assert all(ord(character) in font.face.charWidths for character in reshape(text))


def test_non_https_product_url_is_never_an_export_hyperlink():
    data = report()
    data["products"][0]["url"] = "javascript:alert(1)"
    assert load_workbook(BytesIO(make_xlsx(data)))["مرصد المنتجات"]["O2"].hyperlink is None
    assert b"javascript:" not in make_pdf(data)
