"""Owner-scoped, read-only approval counters for the courier directory."""


def empty_counts():
    return {"cancellations": 0, "bank_receipts": 0, "card_payments": 0, "payments": 0, "total": 0}


async def pending_review_counts(db, owner, driver_ids):
    identities = sorted({value for value in driver_ids if isinstance(value, str) and value})
    result = {identity: empty_counts() for identity in identities}
    if not identities:
        return result
    cancellations = await db['store_delivery_assignments'].aggregate([
        {'$match': {'user_id': owner, 'driver_id': {'$in': identities}, 'active': True,
                    'status': {'$in': ['assigned', 'out_for_delivery', 'cancel_syncing']},
                    'delivery_exception_code': 'customer_requested_cancel'}},
        {'$group': {'_id': '$driver_id', 'count': {'$sum': 1}}},
    ]).to_list(len(identities))
    payments = await db['store_delivery_payment_reviews'].aggregate([
        {'$match': {'user_id': owner, 'driver_id': {'$in': identities}, 'status': 'pending',
                    'payment_method': {'$in': ['bank_transfer', 'card_terminal']}}},
        {'$group': {'_id': {'driver': '$driver_id', 'method': '$payment_method'}, 'count': {'$sum': 1}}},
    ]).to_list(2 * len(identities))
    for row in cancellations:
        result[row['_id']]['cancellations'] = row['count']
    for row in payments:
        key = 'bank_receipts' if row['_id']['method'] == 'bank_transfer' else 'card_payments'
        result[row['_id']['driver']][key] = row['count']
    for counts in result.values():
        counts['payments'] = counts['bank_receipts'] + counts['card_payments']
        counts['total'] = counts['payments'] + counts['cancellations']
    return result
