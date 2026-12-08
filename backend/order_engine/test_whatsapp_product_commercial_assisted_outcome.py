import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
if __package__:
    from .whatsapp_assisted_outcome_read import observe_assisted_payment
else:
    from whatsapp_assisted_outcome_read import observe_assisted_payment


class AssistedOutcomeReadTests(unittest.IsolatedAsyncioTestCase):
    def fixture(self, **changes):
        intent={"user_id":"owner","intent_id":"intent1","inbox_id":"2","conversation_id":"9",
                "state":"created","payload_digest":"a"*64,"quote_version":1,
                "confirmation_channel":None,"confirmation_message_id":"42",
                "salla_order_id":123,"reference_id":456}
        intent.update(changes)
        collection=SimpleNamespace(find_one=AsyncMock(return_value=intent))
        loader=AsyncMock(return_value=SimpleNamespace(order_id=123,order_number=456))
        args=dict(owner="owner",intent_id="intent1",inbox_id="2",conversation_id="9",
                  quote_digest="a"*64,quote_version=1,secret=b"x"*32,load_order=loader,
                  payment_evidence=lambda _:{"payment_state":"paid","payment_state_verified":True})
        return {"salla_ai_order_intents":collection},args,loader,collection

    async def test_exact_match_payment_not_retained(self):
        db,args,loader,collection=self.fixture()
        result=await observe_assisted_payment(db,**args)
        self.assertEqual(result["payment_observation"],"paid")
        self.assertFalse(result["retained_outcome_verified"])
        self.assertFalse(result["contribution_verified"])
        loader.assert_awaited_once_with("owner","456")
        collection.find_one.assert_awaited_once()
        self.assertNotIn("intent1",str(result))
        self.assertNotIn("order_number",result)

    async def test_bad_intent_binding_never_loads_order(self):
        for changes in ({"user_id":"other"},{"conversation_id":"10"},{"payload_digest":"b"*64},
                        {"quote_version":2},{"state":"sending"},{"confirmation_channel":"manual"},
                        {"confirmation_message_id":None},{"reference_id":None}):
            db,args,loader,_=self.fixture(**changes)
            self.assertEqual(await observe_assisted_payment(db,**args),{"status":"unavailable"})
            loader.assert_not_awaited()

    async def test_exact_canonical_order_identity_required(self):
        db,args,loader,_=self.fixture()
        loader.return_value=SimpleNamespace(order_id=124,order_number=456)
        self.assertEqual(await observe_assisted_payment(db,**args),{"status":"unavailable"})

    async def test_unverified_payment_stays_unknown(self):
        db,args,_,_=self.fixture()
        args["payment_evidence"]=lambda _:{"payment_state":"paid","payment_state_verified":False}
        result=await observe_assisted_payment(db,**args)
        self.assertEqual(result["payment_observation"],"unknown")
        self.assertFalse(result["retained_outcome_verified"])
