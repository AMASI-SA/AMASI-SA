"""Bounded read of normalized, owner-uploaded operational statements only."""
from operational_statement_payment import MAX_DOCUMENTS, MAX_ROWS, cash

COLLECTION = 'operational_provider_statements_v1'


async def load_statement_documents(db, owner):
    from operational_read_runtime import load_collections, read_source_cursor

    async def read(_db, _owner, _name):
        # No source bytes, customer fields, external network or write method.
        documents = await read_source_cursor(_db[_name].find({'owner_id': _owner},
            {key: 1 for key in ('_id', 'id', 'owner_id', 'statement', 'content_hash', 'uploaded_at')}), MAX_DOCUMENTS + 1)
        if (len(documents) > MAX_DOCUMENTS or any(doc.get('owner_id') != _owner for doc in documents)
                or sum(len((doc.get('statement') or {}).get('rows', [])) for doc in documents) > MAX_ROWS):
            raise ValueError('provider_statement_source_limit')
        return documents

    return (await load_collections(db, owner, [COLLECTION], reader=read, per_read_timeout=10))[COLLECTION]


def wallet_observation(raw, currency):
    """Only an explicit wallet tender is wallet money; never use a remainder."""
    methods = raw.get('payment_methods')
    if not isinstance(methods, list):
        return None
    found = {}
    try:
        for row in methods:
            if not isinstance(row, dict) or row.get('payment_method') != 'customer_wallet':
                continue
            if row.get('currency') not in (None, currency):
                return None
            reference, amount = row.get('transaction_reference'), cash(row.get('amount'))
            if not isinstance(reference, str) or not reference or amount <= 0:
                return None
            if reference in found and found[reference] != amount:
                return None
            found[reference] = amount
        if found:
            return {'amount': format(sum(found.values()), '.2f'), 'source': 'canonical_customer_wallet'}
    except (ValueError, TypeError):
        pass
    return None
