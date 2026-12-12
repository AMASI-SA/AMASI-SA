"""Native selected-root reads when unrelated immutable history exceeds the budget.

No limits, owner checks or revision fences are relaxed. Header verification is
explicitly different from verifying the contents of every financial root.
"""
from operational_state_pages import PAGED, VALUE_MARK, storage_fields
from operational_balance_archive import SNAPSHOT_MARK

SCOPE_FIELD = '_finance_native_read_scope'


def related(path, selected):
    return any(path == key or path.startswith(key + '.') or key.startswith(path + '.')
               for key in selected)


def get_path(state, path):
    value = state
    for part in path.split('.'):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def put_path(state, path, value):
    parts = path.split('.')
    parent = state
    for part in parts[:-1]:
        parent = parent.setdefault(part, {})
    parent[parts[-1]] = value


async def selected_state(adapter, owner, stored, selected):
    from operational_balance_archive import ArchiveError, MARKER
    from operational_balance_store import fail
    from operational_state_pages import hydrate
    fields = storage_fields(owner, stored)
    if PAGED not in stored:
        fail('operational_selected_format_unsupported', 'تعذر قراءة هذا الجزء دون السجل الأصلي الكامل', 503)
    if not selected:
        return {**stored, SCOPE_FIELD: {
            'kind': 'storage_manifest', 'paths': [],
            'selected_content_verified': False, 'complete_aggregate': False}}
    if MARKER in stored and selected.intersection({'audit', 'engine.audit'}):
        # The legacy archive combines both histories. Never expose its inline
        # tail as though it were a complete separately decoded audit section.
        fail('operational_selected_archive_requires_full_read', 'يلزم قارئ السجل الأصلي الكامل لهذا الجزء', 503)
    required = {path for path in fields if related(path, selected)}
    try:
        restored = await hydrate(adapter, owner, stored, selected=selected, require_markers=required)
    except ArchiveError:
        fail('operational_audit_archive_invalid', 'تعذر التحقق من اكتمال السجل المالي المحفوظ', 503)
    result = {key: restored.get(key) for key in ('_id', 'owner_id', 'revision', 'status', 'started_at')}
    result['engine'] = {'as_of': restored.get('engine', {}).get('as_of')}
    for path in selected:
        value = get_path(restored, path)
        if value == VALUE_MARK or value == SNAPSHOT_MARK:
            fail('operational_audit_archive_invalid', 'تعذر التحقق من الجزء المالي المحفوظ', 503)
        if value is not None:
            put_path(result, path, value)
    result[SCOPE_FIELD] = {'kind': 'selected_roots', 'paths': sorted(selected),
        'selected_content_verified': True, 'complete_aggregate': False}
    return result


def header_manifest(state, owner):
    from .finance_projection import SECTIONS
    from operational_balance_archive import MARKER
    from operational_balance_store import fail
    fields = storage_fields(owner, state)
    result = []
    for name, parts in SECTIONS.items():
        path = '.'.join(parts)
        refs = {key: ref for key, ref in fields.items() if related(key, {path})}
        archived = MARKER in state and name in {'audit', 'reconciliation_audit'}
        if refs or archived:
            exact = path in refs or archived
            result.append({'section': name, 'present': True if exact else None,
                'records': None, 'readable_shape': None, 'content_verified': False,
                'stored_bytes': sum(ref['size'] for ref in refs.values())})
            continue
        value = get_path(state, path)
        if value == VALUE_MARK or value == SNAPSHOT_MARK:
            fail('operational_audit_archive_invalid', 'تعذر التحقق من فهرس الجزء المالي', 503)
        readable = isinstance(value, (dict, list))
        result.append({'section': name, 'present': value is not None,
            'records': len(value) if readable else None,
            'readable_shape': readable, 'content_verified': value is not None})
    return result
