"""A dated courier PDF: canonical money, independently dated delivery metadata."""
from collections import OrderedDict
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from threading import Lock
from zoneinfo import ZoneInfo
import re
from fastapi import HTTPException

from operational_balance_store import fail
from operational_financial_activity_runtime import preparation_checkpoint

RIYADH = ZoneInfo('Asia/Riyadh')
LIMIT = 20000
_FONT_LOCK = Lock()
_FONTS_READY = False


def decimal(value):
    try:
        if value is None or isinstance(value, bool):
            raise ValueError()
        result = Decimal(str(value))
        if not result.is_finite() or result != result.quantize(Decimal('.01')):
            raise ValueError()
        return result
    except (ValueError, TypeError, ArithmeticError):
        fail('operational_driver_statement_incomplete', 'تعذر إعداد كشف مطابق للمبالغ المسجلة؛ راجع الحساب', 409)


def clock(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError('dated_delivery_required')
    return value.astimezone(RIYADH)


async def delivery_metadata(db, owner, driver, date_from, date_to, generated_at):
    """Convert both ISO offsets and BSON clocks before the inclusive local-day filter."""
    from operational_workspace_projection import strict_day
    first, last = strict_day(date_from), strict_day(date_to)
    start = datetime.combine(first, time.min, RIYADH).astimezone(timezone.utc)
    end = datetime.combine(last + timedelta(days=1), time.min, RIYADH).astimezone(timezone.utc)
    rows = await db['store_delivery_assignments'].aggregate([
        {'$match': {'user_id': owner, 'driver_id': driver, 'active': True, 'status': 'delivered'}},
        {'$set': {'_delivery_at': {'$convert': {'input': '$delivered_at', 'to': 'date', 'onError': None, 'onNull': None}}}},
        {'$match': {'_delivery_at': {'$gte': start, '$lt': end, '$lte': clock(generated_at).astimezone(timezone.utc)}}},
        {'$sort': {'_delivery_at': 1, 'id': 1}}, {'$limit': LIMIT + 1},
        {'$project': {'_id': 0, 'id': 1, 'order_id': 1, 'order_number': 1,
                      'delivery_fee_snapshot': 1, '_delivery_at': 1}},
    ]).to_list(LIMIT + 1)
    if len(rows) > LIMIT:
        fail('operational_driver_statement_too_large', 'الفترة كبيرة؛ اختر فترة أقصر لطباعة كشف كامل', 422)
    result = []
    for row in rows:
        preparation_checkpoint()
        at = row['_delivery_at']
        # Mongo's BSON date is UTC even when the client returns it naive.
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        result.append({'id': row.get('id'), 'order_id': str(row.get('order_id') or ''),
            'order_number': str(row.get('order_number') or ''), 'delivered_at': at.isoformat(),
            'business_date': at.astimezone(RIYADH).date().isoformat(),
            'fee_snapshot': row.get('delivery_fee_snapshot')})
    return result


def statement_model(period, deliveries):
    if period.get('scope') != 'all' or not period.get('can_print'):
        fail('operational_driver_statement_incomplete', 'يتطلب الكشف الكامل صلاحية الرصيد وجميع الحركات والطباعة', 403)
    if period.get('balance_status') != 'available' or period['resource']['currency'] != 'SAR':
        fail('operational_driver_statement_incomplete', 'تعذر مطابقة الرصيد المسجل لإعداد كشف كامل', 409)
    opening, closing = decimal(period['opening_balance']), decimal(period['closing_balance'])
    rows, grouped, infos = [], {}, []
    fees = cash = paid = remitted = pending = approved = other_credit = other_debit = Decimal(0)
    booked_orders = set()
    for index, item in enumerate(period['items']):
        preparation_checkpoint()
        amount = decimal(item['amount'])
        if amount < 0:
            fail('operational_driver_statement_incomplete', 'مبلغ حركة غير مطابق', 409)
        reason, number, day = item.get('reason'), str(item.get('order_number') or ''), item['business_date']
        if item.get('informational'):
            infos.append(item)
            if reason == 'driver_payment_review':
                approved += amount
            continue
        if item['side'] not in {'for_party', 'for_us'}:
            fail('operational_driver_statement_incomplete', 'اتجاه حركة غير مطابق', 409)
        delivery = bool(number and reason in {'shipping', 'cod', 'driver_review_responsibility'})
        key = (number, day) if delivery else None
        row = grouped.get(key) if delivery else None
        if row is None:
            row = {'business_date': day, 'at': item.get('recorded_at') or '', 'order_number': number,
                'label': 'توصيلة' if delivery else (
                    {'payment': 'دفعة للموصل', 'collection': 'توريد من الموصل', 'correction': 'تصحيح موثّق'}.get(reason, 'حركة مسجلة')
                    if (item.get('description') or item.get('label') or reason) == reason
                    else item.get('description') or item.get('label') or 'حركة مسجلة'),
                'credit': Decimal(0), 'debit': Decimal(0), 'notes': [], 'delivery': delivery,
                'sequence': index, 'pending': False, 'unbooked': False}
            rows.append(row)
            if delivery:
                grouped[key] = row
        row['credit' if item['side'] == 'for_party' else 'debit'] += amount
        if item.get('note'):
            row['notes'].append(str(item['note']))
        if reason == 'shipping' and item['side'] == 'for_party':
            fees += amount; booked_orders.add(number)
        elif reason == 'cod' and item['side'] == 'for_us':
            cash += amount; row['notes'].append('نقد حصّله من العميل ' + format(amount, ',.2f'))
        elif reason == 'driver_review_responsibility' and item['side'] == 'for_us':
            pending += amount; row['pending'] = True
            row['notes'].append('تحصيل غير نقدي معلّق عليه حتى اعتماد الإيصال: ' + format(amount, ',.2f'))
        elif reason == 'payment' and item['side'] == 'for_us':
            paid += amount
        elif reason == 'collection' and item['side'] == 'for_party':
            remitted += amount
        elif item['side'] == 'for_party':
            other_credit += amount
        else:
            other_debit += amount
    by_order = {}
    for row in rows:
        if row['delivery']:
            by_order.setdefault(row['order_number'], row)
    native_fees, unknown_fees, seen = Decimal(0), 0, set()
    for delivery in deliveries:
        preparation_checkpoint()
        identity = delivery.get('id') or (delivery['order_number'], delivery['delivered_at'])
        if identity in seen:
            fail('operational_driver_statement_incomplete', 'توصيلة مكررة في مصدر الكشف', 409)
        seen.add(identity)
        try:
            snapshot = decimal(delivery['fee_snapshot'])
        except HTTPException:
            snapshot = None; unknown_fees += 1
        if snapshot is not None and snapshot < 0:
            snapshot = None; unknown_fees += 1
        if snapshot is not None:
            native_fees += snapshot
        number = delivery['order_number']
        row = by_order.get(number)
        if row is None:
            row = {'business_date': delivery['business_date'], 'at': delivery['delivered_at'],
                'order_number': number, 'label': 'توصيلة', 'credit': Decimal(0), 'debit': Decimal(0),
                'notes': [], 'delivery': True, 'sequence': len(period['items']) + len(rows),
                'pending': False, 'unbooked': True}
            rows.append(row); by_order[number] = row
        if number not in booked_orders:
            value = format(snapshot, ',.2f') if snapshot is not None else 'غير موثقة'
            row['notes'].append('أجرة سجل التوصيلة ' + value + ' لا تظهر كأجرة في حركات الفترة؛ طابق التوقيت والرصيد المرحّل.')
            row['unbooked'] = True
        if delivery['business_date'] != row['business_date']:
            row['notes'].append('تاريخ التسليم الفعلي ' + delivery['business_date'])
    for item in infos:
        row = by_order.get(str(item.get('order_number') or ''))
        note = (item.get('description') or item.get('label') or 'إثبات تحصيل غير نقدي') + ' ' + format(decimal(item['amount']), ',.2f')
        if row is not None:
            row['notes'].append(note + '، بتاريخ ' + item['business_date'] + '؛ لا يضاف إلى النقد عليه.')
        else:
            rows.append({'business_date': item['business_date'], 'at': item.get('recorded_at') or '',
                'order_number': str(item.get('order_number') or ''), 'label': 'إثبات تحصيل',
                'credit': Decimal(0), 'debit': Decimal(0), 'notes': [note], 'delivery': False,
                'sequence': len(rows), 'pending': False, 'unbooked': False})
    rows.sort(key=lambda row: (row['business_date'], row['at'], row['sequence']))
    balance = opening
    for index, row in enumerate(rows, 1):
        balance += row['credit'] - row['debit']
        row.update(index=index, balance_for=max(balance, 0), balance_against=max(-balance, 0))
        row['notes'] = list(OrderedDict.fromkeys(row['notes']))
    credit, debit = (sum((r[key] for r in rows), Decimal(0)) for key in ('credit', 'debit'))
    if (balance != closing or credit != decimal(period['totals']['for_party'])
            or debit != decimal(period['totals']['for_us'])):
        fail('operational_driver_statement_incomplete', 'تفاصيل الكشف لا تطابق الرصيد المسجل؛ راجع المصدر', 409)
    previous_day = (datetime.fromisoformat(period['date_from']).date() - timedelta(days=1)).isoformat()
    opening_row = {'index': '-', 'business_date': previous_day, 'at': '', 'order_number': '',
        'label': 'رصيد سابق', 'credit': Decimal(0), 'debit': Decimal(0),
        'balance_for': max(opening, 0), 'balance_against': max(-opening, 0),
        'notes': ['الرصيد المعتمد حتى نهاية اليوم السابق لبداية الفترة؛ لا يضاف إلى حركة الفترة.'],
        'delivery': False, 'pending': False, 'unbooked': False, 'opening': True}
    return {'period': period, 'rows': rows, 'opening_row': opening_row, 'opening': opening, 'closing': closing,
        'fees': fees, 'cash': cash, 'paid': paid, 'remitted': remitted, 'pending': pending,
        'approved': approved, 'delivery_count': len(deliveries), 'native_fees': native_fees,
        'booked_count': len(booked_orders), 'unknown_fees': unknown_fees,
        'other_credit': other_credit, 'other_debit': other_debit}


def render_pdf(period, deliveries, *, as_of=None):
    import arabic_reshaper
    from bidi.algorithm import get_display
    from reportlab.pdfgen import canvas
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.lib.pagesizes import landscape, A4
    from reportlab.lib.colors import HexColor, white
    global _FONTS_READY
    model = statement_model(period, deliveries)
    with _FONT_LOCK:
        if not _FONTS_READY:
            fonts = Path(__file__).parent / 'fonts'
            for name, file in [('CourierStatement', 'NotoSansArabic-SemiBold.ttf'), ('CourierStatementBold', 'NotoSansArabic-Bold.ttf')]:
                pdfmetrics.registerFont(TTFont(name, str(fonts / file)))
            _FONTS_READY = True
    width, height = landscape(A4); margin = 28
    primary, ink, muted, pale, rule = map(HexColor, ['#613541', '#252525', '#666666', '#F4E9EC', '#DED6D9'])
    def shape(value):
        value = re.sub(r'[A-Za-z0-9][A-Za-z0-9,.:/\-]*', lambda m: '\u202a' + m.group(0) + '\u202c', str(value))
        return get_display(arabic_reshaper.reshape(value))
    def text(value, x, y, size=9, bold=False, color=ink, align='right'):
        doc.setFillColor(color); doc.setFont('CourierStatementBold' if bold else 'CourierStatement', size)
        getattr(doc, {'right': 'drawRightString', 'left': 'drawString', 'center': 'drawCentredString'}[align])(x, y, shape(value))
    def wrap(value, size, available):
        lines, current = [], ''
        for word in str(value).split():
            trial = (current + ' ' + word).strip()
            if current and pdfmetrics.stringWidth(shape(trial), 'CourierStatement', size) > available:
                lines.append(current); current = word
            else: current = trial
            while pdfmetrics.stringWidth(shape(current), 'CourierStatement', size) > available:
                cut = 1
                while cut < len(current) and pdfmetrics.stringWidth(shape(current[:cut + 1]), 'CourierStatement', size) <= available:
                    cut += 1
                lines.append(current[:cut]); current = current[cut:]
        return lines + ([current] if current else [])
    columns = [('ملاحظات', 220), ('رصيد عليه', 70), ('رصيد له', 65), ('عليه', 65), ('له', 65),
               ('رقم الطلب', 85), ('الحركة', 75), ('تاريخ الحركة', 100), ('م', 40)]
    chunks, chunk, used = [], [], 0
    # Opening is a brought-forward row, not another credit/debit transaction.
    # Empty statements retain their compact one-page opening/closing summary.
    print_rows = [model['opening_row'], *model['rows']] if model['rows'] else []
    for row in print_rows:
        preparation_checkpoint()
        lines = wrap(' • '.join(row['notes']), 8.3, 208)
        label_lines = wrap(row['label'], 8.4, 63)
        row.update(note_lines=lines, label_lines=label_lines, height=max(18, 11 * max(len(lines), len(label_lines)) + 6))
        if row['height'] > height - 150:
            fail('operational_driver_statement_note_too_long', 'ملاحظة حركة طويلة جدًا لصف واحد؛ راجع تفصيلها قبل الطباعة', 409)
        if chunk and used + row['height'] > height - 150:
            chunks.append(chunk); chunk, used = [], 0
        chunk.append(row); used += row['height']
    if chunk: chunks.append(chunk)
    pages = 1 + len(chunks)
    output = BytesIO(); doc = canvas.Canvas(output, pagesize=(width, height), pageCompression=1)
    name = period['resource']['name']; dates = period['date_from'] + ' إلى ' + period['date_to']
    doc.setTitle('كشف حساب الموصل ' + name); doc.setAuthor('ميزان')
    def footer(page):
        doc.setStrokeColor(rule); doc.line(margin, 28, width - margin, 28)
        for index, line in enumerate(wrap('ميزان • ' + name + ' • من ' + dates + ' • بتوقيت الرياض', 8, width - 2 * margin - 55)):
            text(line, width - margin, 15 - index * 10, 8, color=muted)
        text(str(page) + ' / ' + str(pages), margin, 15, 8, color=muted, align='left')
    text('كشف حساب الموصل ' + name, width - margin, height - 44, 22, True, primary)
    text('من ' + dates + '، شامل يوم البداية والنهاية، بتوقيت الرياض', width - margin, height - 69, 11, color=muted)
    doc.setFillColor(pale); doc.roundRect(margin, height - 166, width - 2 * margin, 76, 10, fill=1, stroke=0)
    text('الرصيد المسجّل في نهاية الفترة', width - margin - 16, height - 112, 11, True, primary)
    text('عليه ' + format(max(-model['closing'], 0), ',.2f') + ' ر.س', width - margin - 16, height - 146, 23, True, primary)
    text('له ' + format(max(model['closing'], 0), ',.2f') + ' ر.س', margin + 18, height - 145, 15, True, primary, 'left')
    text('تفصيل الحساب (ر.س)', width - margin, height - 197, 12, True, primary)
    summaries = [('افتتاحي الفترة المرحّل', model['opening']), ('أجور التوصيل المحتسبة في الفترة', model['fees']),
                 ('نقد حصّله من العملاء', model['cash']), ('دفعات صُرفت للموصل', model['paid']),
                 ('مبالغ وردت من الموصل', model['remitted']), ('تحصيل غير نقدي معلّق عليه', model['pending'])]
    if model['other_credit']:
        summaries.append(('تصحيحات وحركات أخرى له', model['other_credit']))
    if model['other_debit']:
        summaries.append(('تصحيحات وحركات أخرى عليه', model['other_debit']))
    y = height - 222
    for index, (label, value) in enumerate(summaries):
        if index % 2 == 0:
            doc.setFillColor(HexColor('#F8F6F7')); doc.rect(width - 405, y - 6, 377, 23, fill=1, stroke=0)
        text(label, width - margin - 7, y + 1, 10); text(format(value, ',.2f'), width - 390, y + 1, 10, align='left'); y -= 25
    text('بنود للمطابقة قبل التصفية', width - 445, height - 197, 12, True, primary)
    notes = ['عدد التواصيل المسلّمة المؤرخة خلال الفترة ' + str(model['delivery_count']) + '. أجرة سجل التواصيل ' + format(model['native_fees'], ',.2f') + ' ريال.',
             'الأجرة المحتسبة بالحساب تؤخذ من الحركات المسجلة فقط. فرق سجل التوصيل يحتاج مطابقة التوقيت والأرصدة المرحّلة.',
             'التحصيل غير النقدي المعلّق يبقى على الموصل حتى اعتماد الإيصال. التحصيل المعتمد للمؤسسة لا يضاف إلى النقد عليه.',
             'تحصيلات غير نقدية معتمدة ظاهرة في الفترة: ' + format(model['approved'], ',.2f') + ' ريال.']
    if model['unknown_fees']:
        notes.append('توجد ' + str(model['unknown_fees']) + ' توصيلة بلا أجرة سجل موثقة؛ راجع مصدرها.')
    y = height - 221
    for note in notes:
        for line in wrap(note, 9.5, width - 445 - margin):
            text(line, width - 445, y, 9.5); y -= 14
        y -= 9
    y = 171; doc.setStrokeColor(rule); doc.line(margin, y + 15, width - margin, y + 15)
    footnotes = ['الرصيد المتتابع محسوب بتاريخ الحركة، مع جمع أجرة وتحصيل التوصيلة في صف واحد. التسجيل بأثر سابق قد يختلف عن الرصيد الذي ظهر وقت الإدخال.',
                 'افتتاحي الفترة يشمل الرصيد المعتمد والحركات السابقة لها. تُحفظ تسوية أو ترحيل ما قبل بداية الحساب دون إعادة احتسابه.',
                 'لا توجد حركات مالية في الفترة المختارة.' if not model['rows'] else 'تظهر الملاحظات بجانب التوصيلة أو الحركة ذات العلاقة؛ المبالغ بالريال السعودي.',
                 'أُعدّ الكشف ' + clock(period['generated_at']).strftime('%Y-%m-%d %H:%M:%S') + ' بتوقيت الرياض.']
    if as_of:
        footnotes.append('آخر تحديث مالي محفوظ: ' + clock(as_of).strftime('%Y-%m-%d %H:%M:%S') + ' بتوقيت الرياض.')
    for note in footnotes:
        for line in wrap(note, 9, width - 2 * margin):
            text(line, width - margin, y, 9, color=muted); y -= 13
        y -= 5
    footer(1); doc.showPage()
    prior = model['opening']
    for page, rows in enumerate(chunks, 2):
        preparation_checkpoint()
        text('تفاصيل كشف ' + name, width - margin, height - 33, 15, True, primary)
        text('له = مستحق للموصل، عليه = مستحق للمتجر. المبالغ بالريال السعودي.', width - margin, height - 53, 9, color=muted)
        text('رصيد أول الصفحة: له ' + format(max(prior, 0), ',.2f') + '، عليه ' + format(max(-prior, 0), ',.2f'), margin, height - 53, 9, color=muted, align='left')
        top = height - 70; doc.setFillColor(primary); doc.rect(margin, top - 24, width - 2 * margin, 24, fill=1, stroke=0)
        x = margin
        for heading, span in columns:
            text(heading, x + span / 2, top - 16, 9, True, white, 'center'); x += span
        y = top - 24
        for row in rows:
            preparation_checkpoint(); span = row['height']
            color = HexColor('#FFF4CE') if row['pending'] or row['unbooked'] else (pale if not row['delivery'] else HexColor('#FAF8F9') if row['index'] % 2 == 0 else white)
            doc.setFillColor(color); doc.rect(margin, y - span, width - 2 * margin, span, fill=1, stroke=0)
            values = [None, row['balance_against'], row['balance_for'], row['debit'], row['credit'], row['order_number'] or '-', row['label'], row['business_date'], row['index']]
            x = margin
            for index, (value, (_, cell_width)) in enumerate(zip(values, columns)):
                if index == 0:
                    for line_no, line in enumerate(row['note_lines']): text(line, x + cell_width - 6, y - 12 - line_no * 11, 8.3)
                elif index == 6:
                    for line_no, line in enumerate(row['label_lines']): text(line, x + cell_width - 6, y - 12 - line_no * 11, 8.4)
                else:
                    if isinstance(value, Decimal): value = format(value, ',.2f') if value else '-'
                    text(value, x + cell_width - 6, y - 12, 8.4)
                x += cell_width
            y -= span
        prior = rows[-1]['balance_for'] - rows[-1]['balance_against']
        doc.setStrokeColor(rule); doc.line(margin, y - 7, width - margin, y - 7)
        text('رصيد نهاية الصفحة: له ' + format(max(prior, 0), ',.2f') + '، عليه ' + format(max(-prior, 0), ',.2f'), width - margin, y - 23, 10, True, primary)
        footer(page); doc.showPage()
    doc.save(); return output.getvalue()
