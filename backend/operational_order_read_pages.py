"""Attempt-local, bounded replay of a single owned financial order cursor.

Only the requesting calculation owns the anonymous encrypted file and its
ephemeral key. Neither a path, a reusable cache nor a financial checkpoint is
published. Every pass sees exactly the bytes the cursor originally supplied.
"""
import asyncio
from array import array
from bisect import bisect_right
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
import os
import tempfile
import zlib


_SCOPE = ContextVar('operational_order_page_scope', default=None)
PAGE_ROWS = 100
PAGE_BYTES = 512 * 1024
MAX_BSON_BYTES = 16 * 1024 * 1024
MAX_STORED_BYTES = 256 * 1024 * 1024
MAX_INPUT_BYTES = 2 * 1024 * 1024 * 1024
MAX_PAGES = 2048
AUTHORITY_BATCH_BYTES = 8 * 1024 * 1024
# An optional local lookup view may fall back to the original spool. It never
# limits the admitted financial cohort or keeps the complete decoded orders.
LOOKUP_INPUT_BYTES = 32 * 1024 * 1024
LOOKUP_STORED_BYTES = 8 * 1024 * 1024


@contextmanager
def order_page_scope():
    with ExitStack() as scope:
        token = _SCOPE.set(scope)
        try:
            yield
        finally:
            _SCOPE.reset(token)


def order_page_sink(cursor, owner):
    from bson.codec_options import CodecOptions
    from motor.core import AgnosticBaseCursor
    scope = _SCOPE.get()
    if scope is None or not isinstance(cursor, AgnosticBaseCursor):
        return None
    options = getattr(getattr(cursor, 'collection', None), 'codec_options', None)
    if not isinstance(options, CodecOptions):
        # Offline adapters that only emulate a cursor retain their capped path.
        return None
    cursor.batch_size(PAGE_ROWS)
    pages = OrderPages(owner, options)
    scope.callback(pages.close)
    return pages


class OrderPages:
    def __init__(self, owner, options=None):
        self.owner, self.options = owner, options
        self.starts, self.offsets = [], []
        self.row_bytes = array("I")
        self.rows = self.size = self.raw_size = self.pending_count = 0
        self.pending = bytearray()
        self.file = self.cipher = None
        self.sealed = False
        self.last_page = (None, None)
        self.derived_pages = []

    def __len__(self):
        return self.rows

    async def append(self, row):
        data = self._encode_row(row)
        if self.pending_count and (self.pending_count >= PAGE_ROWS or len(self.pending) + len(data) > PAGE_BYTES):
            # The cursor consumer is shielded and joined on cancellation, so
            # the file cannot be closed while the one owned write is running.
            await asyncio.to_thread(self._flush)
        self._retain(data)

    def _encode_row(self, row):
        if self.sealed or not isinstance(row, dict) or row.get('user_id') != self.owner:
            raise ValueError('operational_source_owner_mismatch')
        from bson import BSON
        data = BSON.encode(row, codec_options=self.options) if self.options else BSON.encode(row)
        if len(data) > MAX_BSON_BYTES or self.raw_size + len(data) > MAX_INPUT_BYTES:
            raise ValueError('operational_source_scope_too_large')
        return data

    def append_in_worker(self, row):
        """Build a derived view only in the joined source-preparation worker."""
        data = self._encode_row(row)
        if self.raw_size + len(data) > LOOKUP_INPUT_BYTES:
            raise ValueError('operational_lookup_view_capacity')
        if self.pending_count and (self.pending_count >= PAGE_ROWS or len(self.pending) + len(data) > PAGE_BYTES):
            self._flush()
            if self.size > LOOKUP_STORED_BYTES:
                raise ValueError('operational_lookup_view_capacity')
        self._retain(data)

    def _retain(self, data):
        self.pending.extend(data)
        self.row_bytes.append(len(data))
        self.rows += 1
        self.raw_size += len(data)
        self.pending_count += 1

    def _flush(self):
        if not self.pending_count:
            return
        if len(self.starts) >= MAX_PAGES:
            raise ValueError('operational_source_scope_too_large')
        if self.file is None:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            self.file = tempfile.TemporaryFile(mode='w+b', buffering=0)
            self.cipher = AESGCM(AESGCM.generate_key(bit_length=256))
        index = len(self.starts)
        payload = self.cipher.encrypt(index.to_bytes(12, 'big'), zlib.compress(self.pending, level=1), None)
        if self.size + len(payload) > MAX_STORED_BYTES:
            raise ValueError('operational_source_scope_too_large')
        if self.file.write(payload) != len(payload):
            raise ValueError('operational_source_read_invalid')
        self.offsets.append((self.size, len(payload)))
        self.starts.append(self.rows - self.pending_count)
        self.size += len(payload)
        self.pending_count = 0
        self.pending.clear()

    def finish(self):
        # Small cohorts retain the ordinary list contract and need no file.
        if self.file is None:
            result = self._decode(self.pending)
            self.pending.clear()
            self.sealed = True
            return result
        self._flush()
        self.sealed = True
        return self

    def _decode(self, data):
        from bson import decode_all
        return decode_all(data, codec_options=self.options) if self.options else decode_all(data)

    def _page(self, index):
        if not self.sealed or self.file is None:
            raise ValueError('operational_source_read_invalid')
        offset, length = self.offsets[index]
        block = os.pread(self.file.fileno(), length, offset)
        compressed = self.cipher.decrypt(index.to_bytes(12, 'big'), block, None)
        return self._decode(zlib.decompress(compressed))

    def __iter__(self):
        from operational_demand_refresh import calculation_checkpoint
        for p in range(len(self.starts)):
            calculation_checkpoint()
            yield from self._page(p)

    def get_rows(self, indices):
        """Read each touched page once, including when order numbers are unordered."""
        groups = {}
        for ix in indices:
            if not 0 <= ix < len(self):
                raise ValueError('operational_source_read_invalid')
            page = bisect_right(self.starts, ix) - 1
            groups.setdefault(page, []).append(ix)
        for page, selected in groups.items():
            if self.last_page[0] != page:
                self.last_page = (page, self._page(page))
            rows = self.last_page[1]
            for ix in selected:
                yield ix, rows[ix - self.starts[page]]

    def close(self):
        for view in self.derived_pages:
            view.close()
        self.derived_pages.clear()
        if self.file is not None:
            self.file.close()
        self.file = self.cipher = None
        self.last_page = (None, None)
        del self.row_bytes[:]
        self.pending.clear()


def native_order(row):
    return (row.get('raw_by_source') or {}).get('salla_direct')


def native_orders(rows):
    for source in rows:
        raw = native_order(source)
        if isinstance(raw, dict):
            yield raw


# Only the shipment/history candidate and transaction-query builders use this
# view. Full payment, item, freshness and financial validation reads the original
# spool. Preserve whole referenced containers, including malformed values.
_LOOKUP_NATIVE_FIELDS = (
    'id', 'reference_id', 'order_number', 'date', 'created_at', 'order_date', 'status',
    'payment', 'payment_method', 'payment_methods', 'shipping', 'shipments', 'shipment',
    'payment_actions', 'payment_status', 'payment_collection_status', 'paid_amount',
    'remaining_amount', 'has_remaining_amount', 'refunded_amount', 'is_pending_payment',
    'total', 'total_amount', 'amounts', 'currency',
    'salla_shipping_current', 'salla_shipment_id', 'tracking_number', 'tracking_id',
    'shipping_number', 'awb', 'tracking', 'shipping_company_code', 'shipping_company',
    'shipping_status', 'shipment_status',
)


def _lookup_source(source, raw):
    result = {key: source[key] for key in ('user_id', 'salla_shipping_current', 'salla_first_delivered')
              if key in source}
    result['raw_by_source'] = {'salla_direct': {
        key: raw[key] for key in _LOOKUP_NATIVE_FIELDS if key in raw
    } if isinstance(raw, dict) else raw}
    return result


class RawOrders:
    """Reiterable view; retain global identity counts without retaining order payloads."""
    def __init__(self, pages, *, prepare_lookups=False):
        from collections import Counter
        self.pages = pages
        self.by_number, self.ids, self.numbers = {}, Counter(), Counter()
        self.lookup_rows = pages
        lookup = None
        if prepare_lookups:
            lookup = OrderPages(pages.owner, pages.options)
            pages.derived_pages.append(lookup)
        for ix, source in enumerate(pages):
            raw = native_order(source)
            if lookup is not None:
                try:
                    lookup.append_in_worker(_lookup_source(source, raw))
                except ValueError as error:
                    if str(error) not in {'operational_lookup_view_capacity', 'operational_source_scope_too_large'}:
                        raise
                    lookup.close()
                    pages.derived_pages.remove(lookup)
                    lookup = None
            if isinstance(raw, dict):
                number = str(raw.get('reference_id') or raw.get('order_number') or '')
                self.ids[str(raw.get('id') or '')] += 1
                self.numbers[number] += 1
                if number:
                    if self.numbers[number] == 1:
                        self.by_number[number] = ix
                    else:
                        self.by_number.pop(number, None)
        if lookup is not None:
            try:
                result = lookup.finish()
                if lookup.size <= LOOKUP_STORED_BYTES:
                    self.lookup_rows = result
            except ValueError as error:
                if str(error) != 'operational_source_scope_too_large':
                    raise
            if self.lookup_rows is pages:
                lookup.close()
                pages.derived_pages.remove(lookup)

    def __iter__(self):
        yield from native_orders(self.pages)


class BundleOrders:
    def __init__(self, raw, normalize):
        self.raw, self.normalize = raw, normalize

    def __bool__(self):
        return bool(self.raw.by_number)

    def __iter__(self):
        for raw in self.raw:
            number = str(raw.get('reference_id') or raw.get('order_number') or '')
            if number in self.raw.by_number:
                yield self.normalize(raw)

    def number_batches(self, numbers, max_count):
        # Keep the original key order while limiting how much native data is
        # normalized at once. One valid BSON order may exceed this soft size.
        keys, size = [], 0
        for number in numbers:
            item_bytes = self.raw.pages.row_bytes[self.raw.by_number[number]]
            if keys and (len(keys) >= max_count or size + item_bytes > AUTHORITY_BATCH_BYTES):
                yield keys
                keys, size = [], 0
            keys.append(number)
            size += item_bytes
        if keys:
            yield keys

    def batch(self, numbers):
        indices = [self.raw.by_number[number] for number in numbers]
        result = {}
        for _, source in self.raw.pages.get_rows(indices):
            order = self.normalize(native_order(source))
            result[order['order_number']] = order
        return result
