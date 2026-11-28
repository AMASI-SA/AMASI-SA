"""Keep Salla checkout fallbacks compatible with production collection clears."""

from salla_integration.sync import _salla_order_to_doc


def source_order(*, settled=False):
    return {
        "id": 90001,
        "reference_id": 90909,
        "date": "2026-11-28T10:00:00+00:00",
        "status": {"slug": "payment_pending"},
        "payment_method": "mada",
        "payment": {"status": "paid" if settled else "pending_payment"},
        "amounts": {"total": {"amount": 135, "currency": "SAR"}},
        "payment_actions": {"remaining_action": {
            "has_remaining_amount": not settled,
            "paid_amount": 135 if settled else 0,
            "remaining_amount": 44 if settled else 135,
        }},
        "urls": {"checkout": "https://example.test/original-salla-checkout"},
    }


def test_sync_keeps_original_salla_checkout_for_unpaid_order():
    order = _salla_order_to_doc(source_order())
    assert order["payment_collection_status"] == "unpaid"
    assert order["payment_checkout_url"] == "https://example.test/original-salla-checkout"


def test_sync_never_revives_checkout_after_authoritative_collection_clear():
    order = _salla_order_to_doc(source_order(settled=True))
    assert order["payment_collection_status"] == "paid"
    assert order["remaining_amount"] == 0
    assert not order["payment_checkout_url"]
