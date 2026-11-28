import unittest
from hashlib import sha256

from operational_courier_observed_fees import apply_observed_courier_base
from operational_delivery_evidence import STATUS_BASIS, STATUS_SCHEMA, _instant


class ObservedCourierShipmentIdentityTests(unittest.TestCase):
    def run_fee(self, *, event_id=None, waybill="WB-78", carrier_updates=None, allocations=None, twice=False):
        start = _instant("2026-11-01T00:00:00+03:00")
        now = _instant("2026-11-28T10:00:00+03:00")
        created = "2026-11-22T10:00:00+03:00"
        first_observed = "2026-11-25T10:00:00+03:00"
        if event_id is None:
            event_id = "courier-delivery:" + sha256(b'["45","78"]').hexdigest()
        order = {
            "id": "45", "order_number": "123", "created_at": created, "status": "delivered",
            "delivery_event": {
                "id": event_id, "order_id": "45", "order_number": "123",
                "schema": STATUS_SCHEMA, "recognition_basis": STATUS_BASIS,
                "party_type": "courier", "party_id": "smsa", "shipment_id": "78", "waybill": waybill,
                "order_created_at": created, "recorded_at": first_observed, "delivered_at": None,
            },
            "carrier": {
                "id": "smsa", "kind": "courier", "currency": "SAR", "contract_id": "smsa-rate",
                "fee_components": [{"id": "base_shipping", "amount": "17.25", "complete": True}],
                **(carrier_updates or {}),
            },
        }
        facts, obligations, issues, writes = {}, {}, [], []
        state = {"owner_id": "owner", "engine": {"facts": facts, "obligations": obligations}}

        def put(key, kind, party_id, party_type, currency, **fields):
            writes.append(key)
            obligations[key] = dict(fields, kind=kind, party_id=party_id, party_type=party_type, currency=currency)

        for _ in range(2 if twice else 1):
            apply_observed_courier_base(
                state, order, start, now, put, facts.__setitem__,
                lambda code, oid: issues.append(code), allocations or {},
            )
        return obligations, issues, writes

    def test_shipment_evidence_records_one_fee_on_first_observation(self):
        obligations, issues, writes = self.run_fee(twice=True)
        self.assertEqual(issues, [])
        self.assertEqual(writes, ["shipping:45:base_shipping"])
        row = obligations[writes[0]]
        self.assertEqual(str(row["confirmed"]), "17.25")
        self.assertEqual(str(row["business_date"]), "2026-11-25")
        self.assertIsNone(row["delivered_at"])

    def test_rejects_incorrect_shipment_or_missing_waybill(self):
        for args in ({"event_id": "salla-delivery:45"}, {"waybill": None}):
            with self.subTest(args=args):
                obligations, issues, writes = self.run_fee(**args)
                self.assertEqual(writes, [])
                self.assertEqual(issues, ["operational_courier_observed_fee_evidence_invalid"])

    def test_preserves_prepaid_and_prior_payment_guards(self):
        for args in (
            {"carrier_updates": {"payment_mode": "prepaid"}},
            {"carrier_updates": {"fee_recognition_held": True}},
            {"allocations": {"shipping:45": ["existing"]}},
        ):
            with self.subTest(args=args):
                self.assertEqual(self.run_fee(**args)[2], [])
