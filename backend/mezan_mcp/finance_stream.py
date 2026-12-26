"""Read an immutable native BSON record page without hydrating its whole root.

The native manifest and every visited index/leaf retain their owner, content,
length and offset checks. Unvisited leaves are explicitly not verified. The
same request byte/page/time limits apply, including decoded (not compressed)
leaf bytes. No indexes, caches, financial records or source data are written.
"""
from collections import OrderedDict
import base64
import hashlib
import hmac
import json
import os
import struct

from bson import BSON
from bson.errors import InvalidBSON

from operational_balance_archive import ArchiveError
from operational_state_pages import (
    _decode_leaf, _marked, _reference, _valid_reference, storage_fields, validate_document,
)
from operational_financial_activity_runtime import prepare_in_thread
from . import finance_read as reads


def cursor_key():
    secret = os.environ.get('JWT_SECRET','')
    if len(secret) < 32:
        reads.fail('record_cursor_key_unavailable',503)
    return secret.encode()


def cursor_context(owner,stored,path,root):
    from .finance_projection import alias
    return {'v':1,'owner':alias(owner,'native-record-cursor'),'revision':stored['revision'],
            'path':path,'root':root['id']}


def encode_cursor(context,index,position):
    raw=json.dumps({**context,'index':index,'position':position},sort_keys=True,separators=(',',':')).encode()
    signature=hmac.new(cursor_key(),b'mezan:finance:record-page:v1\0'+raw,hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(raw).decode().rstrip('=')+'.'+signature


def decode_cursor(value,context,root):
    try:
        if not isinstance(value,str) or len(value)>1024:
            raise ValueError()
        data,signature=value.split('.')
        raw=base64.b64decode(data+'='*(-len(data)%4),altchars=b'-_',validate=True)
        expected=hmac.new(cursor_key(),b'mezan:finance:record-page:v1\0'+raw,hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature,expected):
            raise ValueError()
        body=json.loads(raw)
        # The envelope occupies 17 bytes; every element has a type byte and
        # a nonempty NUL-terminated key (at least three bytes). This bounds
        # absolute ordinals by the verified BSON root, independently of the
        # work permitted in one request. Existing v1 cursors remain valid.
        size=root.get('size')
        if (set(body)!=set(context)|{'index','position'} or any(body[k]!=v for k,v in context.items())
                or type(size) is not int or not 17<size<=2**31-1
                or type(body['position']) is not int or not 15<=body['position']<size-2
                or type(body['index']) is not int or not 0<body['index']<=(size-17)//3
                or body['index']>(body['position']-15)//3):
            raise ValueError()
        return body['index'],body['position']
    except (ValueError,TypeError,KeyError,UnicodeError):
        reads.fail('record_cursor_invalid',422)


class NativeRanges:
    def __init__(self, adapter, owner, path, root):
        self.adapter, self.owner, self.path, self.root = adapter, owner, path, root
        self.cache = OrderedDict()
        self.decoded_bytes = 0

    async def node(self, ref, offset):
        if not _valid_reference(ref):
            raise ArchiveError('invalid native range reference')
        key = ref['id']
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        row = await self.adapter[reads.PAGES].find_one({'_id': key, 'owner_id': self.owner})
        row = await prepare_in_thread(validate_document, row, self.owner, self.path)
        if row['offset'] != offset or _reference(row) != ref:
            raise ArchiveError('native range reference mismatch')
        if row['kind'] == 'state_leaf_v1':
            self.decoded_bytes += row['size']
            if self.decoded_bytes > reads.MAX_BYTES:
                reads.capacity_failure('archive_read_bytes', self.decoded_bytes, reads.MAX_BYTES)
            part = await prepare_in_thread(_decode_leaf, row)
        else:
            part = None
            if (sum(child['size'] for child in row['refs'] if _valid_reference(child)) != ref['size']
                    or any(not _valid_reference(child) for child in row['refs'])
                    or sum(child['leaves'] for child in row['refs']) != ref['leaves']):
                raise ArchiveError('incomplete native range index')
        result = row, part
        self.cache[key] = result
        # At most four MiB of decoded leaves plus bounded index metadata.
        while len(self.cache) > 16:
            self.cache.popitem(last=False)
        return result

    async def leaf(self, position):
        ref, offset = self.root, 0
        visited = set()
        while True:
            if ref['id'] in visited:
                raise ArchiveError('cyclic native range index')
            visited.add(ref['id'])
            row, part = await self.node(ref, offset)
            if part is not None:
                return offset, part
            for child in row['refs']:
                if offset <= position < offset + child['size']:
                    ref = child
                    break
                offset += child['size']
            else:
                raise ArchiveError('native range outside index')

    async def read(self, position, length):
        if length < 0 or position < 0 or position + length > self.root['size']:
            raise ArchiveError('native range outside root')
        if length > reads.MAX_BYTES:
            reads.capacity_failure('archive_read_bytes', length, reads.MAX_BYTES)
        result = bytearray()
        while len(result) < length:
            offset, part = await self.leaf(position)
            size = min(length-len(result), offset+len(part)-position)
            if size <= 0:
                raise ArchiveError('incomplete native range')
            result.extend(part[position-offset:position-offset+size])
            position += size
        return bytes(result)

    async def integer(self, position):
        return struct.unpack('<i', await self.read(position, 4))[0]

    async def cstring(self, position):
        result = bytearray()
        while len(result) <= 512:
            value = await self.read(position + len(result), 1)
            if value == b'\0':
                try:
                    return result.decode('utf-8'), len(result)+1
                except UnicodeError as exc:
                    raise ArchiveError('invalid native BSON key') from exc
            result.extend(value)
        raise ArchiveError('native BSON key exceeds projection budget')


async def element_length(source, kind, position):
    fixed = {1:8, 6:0, 7:12, 8:1, 9:8, 10:0, 16:4, 17:8, 18:8, 19:16, 127:0, 255:0}
    if kind in fixed:
        return fixed[kind]
    if kind in {2, 13, 14, 12}:
        length = await source.integer(position)
        if length < 1:
            raise ArchiveError('invalid native BSON string')
        return 4+length+(12 if kind == 12 else 0)
    if kind in {3, 4, 15}:
        length = await source.integer(position)
        if length < 5:
            raise ArchiveError('invalid native BSON document')
        return length
    if kind == 5:
        length = await source.integer(position)
        if length < 0:
            raise ArchiveError('invalid native BSON binary')
        return 5+length
    if kind == 11:
        _, first = await source.cstring(position)
        _, second = await source.cstring(position+first)
        return first+second
    raise ArchiveError('unsupported native BSON type')


def record_root(owner, stored, name):
    from .finance_projection import SECTIONS
    from operational_balance_archive import MARKER
    path = '.'.join(SECTIONS[name])
    fields = storage_fields(owner, stored)
    # Nested report roots and ERP movement deduplication require the ordinary
    # full verifier; never weaken their global identity checks.
    if (path not in fields or name == 'movements'
            or MARKER in stored and name in {'audit', 'reconciliation_audit'}):
        reads.fail('section_requires_full_read', 503)
    value=stored
    for part in path.split('.'):
        value=value.get(part) if isinstance(value,dict) else None
    if not _marked(value):
        raise ArchiveError('native record root marker mismatch')
    return path,fields[path]


async def page(adapter, owner, stored, name, offset, limit, cursor=None):
    from .finance_projection import alias, project_record
    path,root=record_root(owner,stored,name)
    source = NativeRanges(adapter, owner, path, root)
    header = await source.read(0, 11)
    if (struct.unpack('<i', header[:4])[0] != source.root['size']
            or header[4] not in {3,4} or header[5:] != b'value\0'):
        raise ArchiveError('invalid native record envelope')
    start = 11
    length = await source.integer(start)
    if length != source.root['size']-12 or length < 5:
        raise ArchiveError('invalid native record document size')
    end = start+length-1
    if await source.read(end, 2) != b'\0\0':
        raise ArchiveError('invalid native record document terminator')
    context=cursor_context(owner,stored,path,root)
    position,index=start+4,0
    if cursor is not None:
        index,position=decode_cursor(cursor,context,root)
        if offset is not None and offset != index:
            reads.fail('record_cursor_offset_mismatch',422)
        offset=index
    offset=0 if offset is None else offset
    rows,seen=[],set()
    examined=0
    stats = {'visited':0,'private_fields_omitted':0,'unsupported_fields_omitted':0,'redacted_values':0}
    while position < end and index < offset+limit:
        if examined >= reads.MAX_ROWS:
            reads.capacity_failure('section_rows', examined+1, reads.MAX_ROWS)
        examined+=1
        kind = (await source.read(position, 1))[0]
        key, key_length = await source.cstring(position+1)
        if not key or key in seen or header[4] == 4 and key != str(index):
            raise ArchiveError('invalid native record key or array order')
        seen.add(key)
        payload = position+1+key_length
        size = await element_length(source, kind, payload)
        following = payload+size
        if following > end:
            raise ArchiveError('native record extends beyond root')
        if index >= offset:
            raw = await source.read(position, following-position)
            try:
                value = await prepare_in_thread(lambda: BSON(struct.pack('<i',len(raw)+5)+raw+b'\0').decode()[key])
            except InvalidBSON as exc:
                raise ArchiveError('invalid native record BSON') from exc
            projected = await prepare_in_thread(project_record, owner, value, stats)
            identity = {'index':index} if header[4] == 4 else {'key_ref':alias(owner,key)}
            rows.append({**identity,'value':projected})
        position, index = following, index+1
    if position == end and index < offset:
        reads.fail('offset_out_of_range',422)
    stats.pop('visited')
    return {'section':name,'records':rows,'offset':offset,
        'next_offset':index if position < end and index<=reads.MAX_ROWS else None,
        'next_cursor':encode_cursor(context,index,position) if position < end else None,
        'total_records':index if position == end else None,
        'page_complete':True,'section_complete':offset == 0 and position == end,
        'record_order':'native_storage_order_at_revision',
        'projection':{'schema':'financial_fields_v1','identifiers':'tenant_scoped_aliases',**stats},
        'native_read_scope':{'kind':'selected_record_page','paths':[path],
            'selected_content_verified':True,'complete_aggregate':False,
            'whole_root_verified':False,'decoded_leaf_bytes':source.decoded_bytes}}
