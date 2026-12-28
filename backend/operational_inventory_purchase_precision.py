"""Purchase-only decimal arithmetic; the operational ledger remains in SAR cents."""
from decimal import Decimal, ROUND_HALF_UP, localcontext
import re

from operational_balance_service import money, fmt
from operational_balance_store import fail

CENT = Decimal('.01')
MICRO = Decimal('.000001')
ZERO_COSTS = {'shipping': '0.00', 'discount': '0.00', 'payment_fee': '0.00'}


def positive_decimal(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,12}(?:\.[0-9]{1,6})?', value):
        fail('inventory_purchase_precision_invalid', 'أدخل مبلغًا موجبًا بدقة لا تتجاوز ست منازل عشرية', 422)
    amount = Decimal(value)
    if amount <= 0:
        fail('inventory_purchase_precision_invalid', 'أدخل مبلغًا موجبًا', 422)
    return amount


def source_currency(payload):
    currency = payload.get('invoice_currency') or 'SAR'
    raw = payload.get('exchange_rate')
    if currency not in {'SAR', 'USD'}:
        fail('inventory_purchase_currency_invalid', 'عملة فاتورة الشراء يجب أن تكون الريال أو الدولار', 422)
    if currency == 'USD' and raw is None:
        fail('inventory_purchase_rate_required', 'أدخل سعر الصرف الفعلي (ريال لكل دولار)', 422)
    rate = positive_decimal(raw) if raw is not None else Decimal(1)
    if currency == 'SAR' and rate != 1:
        fail('inventory_purchase_rate_invalid', 'سعر صرف الريال يجب أن يساوي 1', 422)
    return currency, rate


def precise(payload):
    return (payload.get('invoice_currency') == 'USD' or payload.get('exchange_rate') is not None
            or any(line.get('line_total') is not None or
                   len(str(line.get('unit_price', '')).partition('.')[2]) > 2
                   for line in payload['lines']))


def sar(value, rate, *, zero=False):
    # Multiplication uses the complete decimal amount, never a rounded unit.
    with localcontext() as ctx:
        ctx.prec = 50
        return money((value * rate).quantize(CENT, rounding=ROUND_HALF_UP), zero=zero)


def six(value):
    return format(value.quantize(MICRO, rounding=ROUND_HALF_UP), '.6f')


def price_line(line, quantity, rate, *, exact):
    price, total = line.get('unit_price'), line.get('line_total')
    if (price is None) == (total is None):
        fail('inventory_purchase_price_basis_required', 'أدخل سعر الوحدة أو إجمالي البند فقط', 422)
    if not exact:
        unit = money(price)
        return fmt(unit), money(unit * quantity), money(line['tax'], zero=True), {}
    with localcontext() as ctx:
        ctx.prec = 50
        basis = 'line_total' if total is not None else 'unit_price'
        source_net = positive_decimal(total) if total is not None else positive_decimal(price) * quantity
        if source_net > Decimal('999999999999.999999'):
            fail('inventory_purchase_precision_invalid', 'إجمالي البند أكبر من الحد المسموح', 422)
        source_tax = money(line['tax'], zero=True)
        source_unit = source_net / quantity
        net = sar(source_net, rate)
        tax = sar(source_tax, rate, zero=True)
        return six(source_unit * rate), net, tax, {
            'price_basis': basis,
            'source_unit_price': six(source_unit),
            'source_line_total': six(source_net),
            'source_tax': fmt(source_tax),
        }


def convert_costs(costs, rate):
    source = {key: money(costs[key], zero=True) for key in ZERO_COSTS}
    return ({key: fmt(sar(amount, rate, zero=True)) for key, amount in source.items()},
            {key: fmt(amount) for key, amount in source.items()})
