"""Stock-only extension. The assignment renderer and its inputs stay unchanged."""
import io

import pymupdf
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen import canvas

from preparation_pdf import _ar, _register_font
from preparation_pdf_amasi_a4_layout import (
    AMASI_MAROON, CARDS_PER_PAGE, _card_origin, generate_amasi_product_file_pdf,
)


def render_stock_pdf(cards, cabinets, *, file_number, file_date):
    if len(cards) != len(cabinets) or any(not str(code or "").strip() for code in cabinets):
        raise ValueError("stock_cabinet_missing")
    original = generate_amasi_product_file_pdf(cards, file_number=file_number, file_date=file_date)
    _, bold = _register_font()
    with pymupdf.open(stream=original, filetype="pdf") as document:
        for page in document:
            width, height = page.rect.width, page.rect.height
            buffer = io.BytesIO()
            labels = canvas.Canvas(buffer, pagesize=(width, height))
            labels.setStrokeColor(AMASI_MAROON)
            labels.setLineWidth(.8)
            start = page.number * CARDS_PER_PAGE
            for index, code in enumerate(cabinets[start:start + CARDS_PER_PAGE]):
                x, y, w, h = _card_origin(index, width, height)
                # Only the gap below the serial and above the photo/QR.
                center = x + w / 2
                bottom = y + h - 7 * mm
                text = _ar("رقم الدولاب " + str(code))
                size = min(8.8, 46 * mm / pdfmetrics.stringWidth(text, bold, 1))
                if size < 5:
                    raise ValueError("stock_cabinet_too_long")
                labels.roundRect(center-24*mm, bottom, 48*mm, 4.1*mm, mm, fill=0)
                labels.setFont(bold, size)
                labels.drawCentredString(center, bottom + 1.3*mm, text)
            labels.showPage()
            labels.save()
            with pymupdf.open(stream=buffer.getvalue(), filetype="pdf") as overlay:
                page.show_pdf_page(page.rect, overlay, 0)
        return document.tobytes(garbage=3, deflate=True)
