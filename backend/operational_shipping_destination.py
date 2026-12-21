"""Verified destination projection for an owner-scoped financial source read."""
from courier_shipping_policy import destination
from operational_delivery_evidence import _instant


def _same_destination(left, right):
    from courier_shipping_policy import city_key
    return (city_key(left.get('city')), left.get('country')) == (city_key(right.get('city')), right.get('country'))


def with_verified_destination(raw, source, *, owner, as_of):
    """Reuse independently saved recipient evidence without changing the source.

    Buyer/profile fields and unversioned, future or malformed observations cannot
    supply city pricing. Issued shipment snapshots remain untouched.
    """
    if not source.get('salla_address_verified_at'):
        return raw
    if source.get('user_id') != owner:
        raise ValueError('shipping_destination_owner_mismatch')
    if (source.get('order_id') is not None and str(source['order_id']) != str(raw.get('id'))
            or source.get('order_number') is not None
            and str(source['order_number']) != str(raw.get('reference_id') or raw.get('order_number'))):
        raise ValueError('shipping_destination_order_mismatch')
    address = source.get('shipping_address_raw')
    path = source.get('shipping_address_source_path')
    if not isinstance(address, dict) or not address or not isinstance(path, str):
        return raw
    parts = set(path.casefold().split('.'))
    if (parts & {'customer', 'buyer', 'sender', 'ship_from'}
            or not parts & {'shipping', 'shipping_address', 'shipping_address_raw', 'ship_to',
                            'recipient', 'receiver', 'consignee'}):
        return raw
    try:
        verified = _instant(source['salla_address_verified_at'])
        version = _instant(source.get('salla_address_provider_updated_at') or source['salla_address_verified_at'])
        cutoff = _instant(as_of)
    except (TypeError, ValueError):
        return raw
    if verified > cutoff or version > cutoff:
        return raw
    saved = destination({'shipping': {'address': address}})
    if not saved or not saved.get('city') or not saved.get('country') or saved.get('ambiguous'):
        return raw
    # Compare only explicit current recipient fields, not an immutable older
    # shipment's ship_to or a customer's profile city.
    current = destination({key: raw[key] for key in ('shipping', 'shipping_address',
        'shipping_address_raw', 'shipping_city', 'shipping_country') if key in raw})
    if current and current.get('city') and current.get('country') and not _same_destination(current, saved):
        try:
            current_at = _instant(raw.get('updated_at') or raw.get('date_updated'))
        except (TypeError, ValueError):
            raise ValueError('shipping_destination_ambiguous') from None
        if current_at > version:
            return raw
        if current_at == version:
            raise ValueError('shipping_destination_ambiguous')
    return {**raw, '_mezan_current_shipping_address': saved}
