import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
if __package__:
    from .whatsapp_payment_observation_report import (summarize_observations,read_observation_report,
        REPORT_INDEX,COLLECTION,install_report_index)
    from .whatsapp_sales_outcome_evidence import _ref
    from .test_whatsapp_product_commercial_payment_journal import observation,result,SECRET
else:
    from whatsapp_payment_observation_report import (summarize_observations,read_observation_report,
        REPORT_INDEX,COLLECTION,install_report_index)
    from whatsapp_sales_outcome_evidence import _ref
    from test_whatsapp_product_commercial_payment_journal import observation,result,SECRET

NOW=datetime(2026,12,7,19,tzinfo=timezone.utc)
OWNER=_ref(SECRET,"fixture-owner","owner","fixture-owner")

def row(n=1,state="paid"):
    stamp=NOW-timedelta(days=1)
    value=observation(intent_id="intent-"+str(n),result=result(salla_order_id=100+n,payment_state=state),observed_at=stamp)
    value["first_observed_at"]=stamp
    value["expires_at"]=stamp+timedelta(days=90)
    return value

class ObservationReportTests(unittest.IsolatedAsyncioTestCase):
    def test_counts_not_conversion(self):
        report=summarize_observations([row(),row(2,"pending"),row(3,"partial")],
                owner_ref=OWNER,now=NOW,days=7)
        self.assertEqual(report["observed_created_orders"],3)
        self.assertEqual(report["payment_states"],{"paid":1,"partial":1,"pending":1})
        self.assertIsNone(report["conversion_percent"])
        self.assertIsNone(report["realized_contribution_sar"])
        self.assertFalse(report["coverage_verified"])
        self.assertNotIn("opportunity_ref",str(report))

    def test_empty_not_no_sales(self):
        report=summarize_observations([],owner_ref=OWNER,now=NOW,days=30)
        self.assertEqual(report["observed_created_orders"],0)
        self.assertFalse(report["retained_sales_verified"])
        self.assertIsNone(report["conversion_percent"])

    def test_duplicate_cross_owner_and_expiry_fail_closed(self):
        for rows in ([row(),row()],[dict(row(),owner_ref="b"*64)],
                     [dict(row(),expires_at=NOW-timedelta(seconds=1))],
                     [dict(row(),observed_at=NOW+timedelta(seconds=1))],
                     [dict(row(),retained_outcome_verified=True)]):
            self.assertEqual(summarize_observations(rows,owner_ref=OWNER,now=NOW,days=7)["status"],"unavailable")

    async def test_read_scoped_and_bounded(self):
        cursor=SimpleNamespace(to_list=AsyncMock(return_value=[row()]),close=AsyncMock())
        cursor.hint=Mock(return_value=cursor)
        c=SimpleNamespace(index_information=AsyncMock(return_value={REPORT_INDEX:{
                 "key":[("owner_ref",1),("first_observed_at",1)]}}),
                 find=Mock(return_value=cursor),create_index=AsyncMock())
        report=await read_observation_report({COLLECTION:c},secret=SECRET,
                            owner="fixture-owner",days=7,now=NOW)
        self.assertEqual(report["observed_created_orders"],1)
        query,projection=c.find.call_args.args
        self.assertEqual(query["owner_ref"],OWNER)
        self.assertEqual(query["first_observed_at"]["$gte"],NOW-timedelta(days=7))
        cursor.hint.assert_called_once_with(REPORT_INDEX)
        cursor.to_list.assert_awaited_once_with(length=10001)
        cursor.close.assert_awaited_once()
        c.create_index.assert_not_awaited()
        c.index_information.return_value={}
        c.find.reset_mock()
        self.assertEqual((await read_observation_report({COLLECTION:c},secret=SECRET,
                         owner="fixture-owner",days=7,now=NOW))["reason"],"report_index_unverified")
        c.find.assert_not_called()
        await install_report_index(c)
        c.create_index.assert_awaited_once()
