"""Owner-private immutable operational statement bytes; never a posting path."""
import asyncio
from hashlib import sha256
from pathlib import PurePosixPath
import re
from urllib.parse import quote

import pymongo
from fastapi import Response
from pymongo.errors import PyMongoError

from operational_balance_store import digest, fail
from operational_financial_activity_runtime import prepare_in_thread
from operational_provider_statement_intake import MAX_FILE_BYTES
from operational_provider_statement_reconciliation import STATEMENTS, _access, _bind_provider
from operational_read_runtime import read_source_cursor, source_read_budget


READ_SECONDS = 8
SOURCE_FIELDS = {key: 1 for key in ('_id', 'id', 'owner_id', 'metadata', 'metadata_hash',
    'original_file_id', 'statement.file_hash', 'statement.provider')}
BLOB_FIELDS = {key: 1 for key in ('_id', 'user_id', 'file_id', 'sha256', 'size')}
XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


def _invalid():
    fail('provider_statement_original_invalid', 'تعذر التحقق من أصل الكشف المحفوظ؛ أعد قراءة سجل الكشوف', 409)


def _source(document, owner, statement_id, expected_hash):
    metadata = document.get('metadata')
    statement = document.get('statement')
    if (document.get('_id') != statement_id or document.get('id') != statement_id
            or document.get('owner_id') != owner or type(metadata) is not dict
            or type(statement) is not dict or metadata.get('id') != statement_id
            or document.get('metadata_hash') != digest(metadata)
            or metadata.get('file_hash') != expected_hash or statement.get('file_hash') != expected_hash
            or metadata.get('provider') != statement.get('provider')
            or document.get('original_file_id') != 'operational-statement:' + expected_hash):
        _invalid()
    return metadata


def _blob(blob, owner, file_id, expected_hash):
    if (blob.get('_id') != sha256((owner + ':' + file_id).encode()).hexdigest()
            or blob.get('user_id') != owner or blob.get('file_id') != file_id
            or blob.get('sha256') != expected_hash or type(blob.get('size')) is not int
            or not 0 < blob['size'] <= MAX_FILE_BYTES):
        _invalid()


def _verify_bytes(blob, owner, file_id, expected_hash):
    _blob(blob, owner, file_id, expected_hash)
    content = blob.get('content')
    if (not isinstance(content, bytes) or len(content) != blob['size']
            or sha256(content).hexdigest() != expected_hash):
        _invalid()
    return content


def _attachment(metadata, content):
    # All supported original intakes are XLSX, except official PayPal CSV.
    csv = metadata['provider'] == 'paypal' and not content.startswith(b'PK\x03\x04')
    extension, mime = ('.csv', 'text/csv') if csv else ('.xlsx', XLSX)
    name = PurePosixPath(str(metadata.get('filename') or '').replace('\\', '/')).name
    name = re.sub(r'[\x00-\x1f\x7f]', '', name)[:240]
    if not name.lower().endswith(extension):
        name = 'statement' + extension
    return mime, "attachment; filename*=UTF-8''" + quote(name, safe='')


async def original_for_statement(db, owner, actor, statement_id, expected_hash, expected_scope):
    if actor != owner:
        fail('provider_statement_original_owner_required', 'تنزيل أصل الكشف متاح لمالك الحساب فقط', 403)
    if expected_scope != digest([owner, actor]):
        fail('operational_actor_scope_changed', 'تغير الحساب؛ أعد فتح سجل الكشوف', 403)
    try:
        with pymongo.timeout(READ_SECONDS), source_read_budget(READ_SECONDS):
            async with asyncio.timeout(READ_SECONDS):
                readable, _, _ = await _access(db, owner, actor)
                documents = await read_source_cursor(db[STATEMENTS].find(
                    {'_id': statement_id, 'owner_id': owner}, SOURCE_FIELDS).limit(2), 2)
                if not documents:
                    fail('provider_statement_missing', 'الكشف غير موجود في هذا الحساب', 404)
                if len(documents) != 1:
                    _invalid()
                document = documents[0]
                metadata = _source(document, owner, statement_id, expected_hash)
                if metadata.get('provider') not in readable:
                    fail('provider_statement_missing', 'الكشف غير موجود في هذا الحساب', 404)
                await _bind_provider(db, owner, actor, metadata['provider'])
                file_id = document['original_file_id']
                originals = await read_source_cursor(db.accounting_source_files.find(
                    {'user_id': owner, 'file_id': file_id}, BLOB_FIELDS).limit(2), 2)
                if not originals:
                    fail('provider_statement_original_missing', 'الملف الأصلي غير محفوظ؛ أعد رفع الأصل من جهازك', 404)
                if len(originals) != 1:
                    _invalid()
                _blob(originals[0], owner, file_id, expected_hash)
                blobs = await read_source_cursor(db.accounting_source_files.find(
                    {'_id': originals[0]['_id'], 'user_id': owner, 'file_id': file_id},
                    {**BLOB_FIELDS, 'content': 1}).limit(1), 1)
                if len(blobs) != 1:
                    _invalid()
                content = await prepare_in_thread(_verify_bytes, blobs[0], owner, file_id, expected_hash)
                if blobs[0]['size'] != originals[0]['size']:
                    _invalid()
                await _bind_provider(db, owner, actor, metadata['provider'])
                mime, disposition = _attachment(metadata, content)
                return Response(content, media_type=mime, headers={
                    'Content-Disposition': disposition, 'Cache-Control': 'private, no-store',
                    'X-Content-Type-Options': 'nosniff', 'X-Content-SHA256': expected_hash,
                    'X-Mezan-Session-Scope': expected_scope,
                })
    except (TimeoutError, PyMongoError):
        fail('provider_statement_original_unavailable', 'تعذرت قراءة أصل الكشف الآن؛ أعد المحاولة عند الحاجة', 503)
