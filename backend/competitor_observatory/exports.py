"""Bounded, formula-safe Excel and font-embedded Arabic PDF reports."""
from __future__ import annotations

from html import escape
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit
from datetime import datetime
from zoneinfo import ZoneInfo

MAX_EXPORT_ROWS = 5000
_COLUMNS = [
    ("title", "المنتج"), ("rank", "الترتيب الحالي"), ("previous_rank", "الترتيب السابق"),
    ("delta_rank", "فرق المراكز"), ("price", "السعر"), ("currency", "العملة"),
    ("price_delta", "تغير السعر"), ("availability", "التوفر المرصود"), ("rating", "التقييم"),
    ("rating_count", "عدد التقييمات"), ("rating_delta", "تغير التقييم"),
    ("rating_count_delta", "تغير العدد"), ("first_seen_at", "أول ظهور مرصود"),
    ("source_id", "القائمة"), ("url", "رابط المنتج"),
    ("store_name", "المتجر"), ("scope", "نطاق القائمة"),
]
_NOTE = "حركة الترتيب ليست عدد المبيعات. أول ظهور مرصود لا يعني منتجاً جديداً في السوق. الغياب لا يثبت نفاد المخزون."


def _rows(report):
    rows = report.get("products") or []
    if len(rows) > MAX_EXPORT_ROWS or report.get("has_more") or report.get("total", len(rows)) > MAX_EXPORT_ROWS:
        raise ValueError("export_limit_exceeded")
    return rows


def _safe_cell(value):
    if value is None:
        return None
    if isinstance(value, (int, float, bool)):
        return value
    text = str(value)
    # Scraped text may contain spreadsheet formula prefixes, even after spaces.
    if text.lstrip().startswith(("=", "+", "-", "@", "\t", "\r", "\n")):
        text = "'" + text
    return "".join(c for c in text[:32000] if c in "\t\n\r" or ord(c) >= 32)


def _public_link(value):
    try:
        parsed = urlsplit(str(value or ""))
        return str(value) if parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password else None
    except ValueError:
        return None


def make_xlsx(report: dict) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "مرصد المنتجات"
    ws.sheet_view.rightToLeft = True
    ws.append([label for _, label in _COLUMNS])
    for cell in ws[1]:
        cell.fill = PatternFill("solid", fgColor="123F35")
        cell.font = Font(color="FFFFFF", bold=True)
        cell.alignment = Alignment(horizontal="right")
    for product in _rows(report):
        ws.append([_safe_cell(product.get(key)) for key, _ in _COLUMNS])
        link = _public_link(product.get("url"))
        if link:
            url_column = next(index for index, (key, _) in enumerate(_COLUMNS, 1) if key == "url")
            ws.cell(ws.max_row, url_column).hyperlink = link
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    for column in ws.columns:
        ws.column_dimensions[column[0].column_letter].width = 24
    ws.column_dimensions["A"].width = 42
    meta = wb.create_sheet("سياق المقارنة")
    meta.sheet_view.rightToLeft = True
    comparison = report.get("comparison") or {}
    for label, key in [("وقت اللقطة الحالية", "current_at"), ("وقت لقطة المقارنة", "baseline_at"),
                       ("نمط المقارنة", "mode"), ("الفجوة بالساعات", "gap_hours"), ("لقطة أساس فقط", "baseline_only")]:
        meta.append([label, _safe_cell(comparison.get(key))])
    meta.append(["توضيح", _NOTE])
    meta.append(["القيم الخالية", "غير معلوم؛ لا تعني صفراً أو نفاد المخزون"])
    for compared in report.get("comparisons") or []:
        meta.append(["مقارنة القائمة", _safe_cell(compared.get("source_id")),
                     _safe_cell(compared.get("current_at")), _safe_cell(compared.get("baseline_at")),
                     _safe_cell(compared.get("gap_hours")), _safe_cell(compared.get("missing_reason"))])
    meta.column_dimensions["A"].width = 26
    meta.column_dimensions["B"].width = 80
    stream = BytesIO()
    wb.save(stream)
    return stream.getvalue()


def make_pdf(report: dict) -> bytes:
    from arabic_reshaper import reshape
    from bidi.algorithm import get_display
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, LongTable, TableStyle

    rows = _rows(report)
    font_path = Path(__file__).resolve().parents[1] / "fonts" / "NotoSansArabic-SemiBold.ttf"
    font_name = "ObservatoryNotoArabic"
    if font_name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(font_name, str(font_path)))
    style = ParagraphStyle("observatory_arabic", fontName=font_name, fontSize=8, leading=13, alignment=TA_RIGHT)
    title_style = ParagraphStyle("observatory_title", parent=style, fontSize=18, leading=26, textColor=colors.HexColor("#123f35"))

    def ar(value):
        text = "غير معلوم" if value is None else str(value)
        visual = get_display(reshape(text)).replace("\u200e", "").replace("\u200f", "")
        return escape(visual)

    def paragraph(value, selected_style=style):
        return Paragraph(ar(value), selected_style)

    out = BytesIO()
    doc = SimpleDocTemplate(out, pagesize=landscape(A4), rightMargin=25, leftMargin=25,
                           topMargin=26, bottomMargin=30, title="مرصد المنافسين والمنتجات الرابحة", author="AMASI")
    def clock(value):
        if not value:
            return "غير متاح"
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return "\u200e" + parsed.astimezone(ZoneInfo("Asia/Riyadh")).strftime("%Y/%m/%d %H:%M") + "\u200e"

    comparison = report.get("comparison") or {}
    comparisons = report.get("comparisons") or [comparison]
    sources = {source.get("id"): source for source in report.get("sources") or []}
    story = [paragraph("مرصد المنافسين والمنتجات الرابحة", title_style), Spacer(1, 10),
             paragraph(_NOTE), paragraph("جميع الأوقات بتوقيت الرياض"), Spacer(1, 5)]
    for compared in comparisons:
        source = sources.get(compared.get("source_id"), {})
        if source:
            story.append(paragraph(f"{source.get('store_name') or ''} — {source.get('scope') or ''}"))
        baseline = clock(compared.get("baseline_at")) if compared.get("baseline_at") else (
            "لقطة أساس فقط" if compared.get("baseline_only") else "لا توجد لقطة مقارنة مؤهلة")
        story.extend([
            paragraph(f"اللقطة الحالية: {clock(compared.get('current_at'))}   |   المقارنة: {baseline}"),
            paragraph(f"الفجوة بالساعات: {compared.get('gap_hours') if compared.get('gap_hours') is not None else 'غير معلوم'}"),
        ])
    story.append(Spacer(1, 12))
    # Physical column order is reversed so the Arabic product name is on the right.
    keys = [("rating_count", "عدد التقييمات"), ("rating", "التقييم"), ("price_delta", "تغير السعر"),
            ("price", "السعر"), ("delta_rank", "فرق المراكز"), ("previous_rank", "السابق"),
            ("rank", "الحالي"), ("title", "المنتج")]
    data = [[paragraph(label) for _, label in keys]]
    for row in rows:
        cells = [paragraph(row.get(key)) for key, _ in keys]
        cells[3] = paragraph(f"{row['price']} {row.get('currency') or 'عملة غير معلومة'}" if row.get("price") is not None else None)
        link = _public_link(row.get("url"))
        title = paragraph(str(row.get("title") or "")[:400])
        if link:
            title = Paragraph(f'<link href="{escape(link, quote=True)}" color="#16634d">{ar(str(row.get("title") or "")[:400])}</link>', style)
        source = sources.get(row.get("source_id"), {})
        availability = {"available": "متوفر", "in_stock": "متوفر", "unavailable": "غير متوفر", "out_of_stock": "غير متوفر"}.get(row.get("availability"), "غير معلوم")
        rating_delta = row.get("rating_delta") if row.get("rating_delta") is not None else "غير معلوم"
        count_delta = row.get("rating_count_delta") if row.get("rating_count_delta") is not None else "غير معلوم"
        cells[-1] = [title,
            paragraph(f"{row.get('store_name') or source.get('store_name') or 'متجر غير معلوم'} · {row.get('scope') or source.get('scope') or row.get('source_id') or 'قائمة غير معلومة'}"),
            paragraph(f"التوفر: {availability} | تغير التقييم: {rating_delta} | تغير عدد التقييمات: {count_delta}"),
        ]
        data.append(cells)
    table = LongTable(data, colWidths=[65, 48, 65, 55, 60, 60, 60, 277], repeatRows=1, hAlign="RIGHT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e6f2ed")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f6f8f7")]),
        ("VALIGN", (0, 0), (-1, -1), "TOP"), ("ALIGN", (0, 0), (-1, -1), "RIGHT"),
        ("LINEBELOW", (0, 0), (-1, 0), 0.6, colors.HexColor("#b9d6c9")),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8), ("TOPPADDING", (0, 0), (-1, -1), 8),
    ]))
    story.append(table)

    def footer(canvas, document):
        canvas.setFont(font_name, 8)
        canvas.drawRightString(815, 16, get_display(reshape(f"ميزان AMASI — صفحة {document.page}")))

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return out.getvalue()
