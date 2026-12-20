# WhatsApp outreach: reception and owner-page acceptance

This follow-up preserves the default-off outreach controls and their existing
owner guards. No production settings, credentials, customer messages, financial
permissions, worker startup hooks or release guards are changed here.

## Reception regression

Mongo BSON dates represent UTC. The default Python decode returns a naive
datetime, whereas provider events normally carry a timezone. Comparing them
previously raised `TypeError` on an existing conversation. The gateway now
interprets naive dates on both comparison operands as UTC. Persistence and
message identity remain unchanged. Older or same-instant events must not reopen
a resolved conversation; a newer inbound event must reopen it. Reception must
still prohibit message sends, AI execution and commerce mutations.

`test_whatsapp_channel_gateway_utc.py` exercises WhatsApp and Instagram via the
public gateway, both datetime decode codecs, older/equal/newer instants, and
offset-aware/legacy naive events. Mock and isolated real Mongo fixtures cover
the same cases. Real Mongo is selected only with
`WHATSAPP_OUTREACH_TEST_MONGO_URI=mongodb://127.0.0.1:<port>`; there is no
production database fallback. The unchanged baseline reproduced 12 mixed-codec
failures, then the repaired gateway and its existing suite passed 39 local cases.

## Owner-page decision

The existing `/settings/whatsapp` frontend `OwnerOnlyRoute` and API owner checks
were already present. The route coverage test lacked their explicit decision.
The reviewed isolated change from commit
`edf7e05f21b7256eb9569b20073a4888a0623685` registers this nondelegable settings
policy separately from employee grants and the two financial `bank_manage`
review pages. Signed-session tests exercise all five actual handlers with
legacy staff and all/forged grants, and assert rejection before provider,
business or data effects.

The focused WhatsApp workflow now runs the complete catalog security tests and
gateway regressions alongside the original budget, callback and real-Mongo
admission tests. Linux CI must run the real-Mongo cases without skips. Local
mock results do not replace that evidence.

The complete focused local selector passed 203 tests in 36.09 seconds; its 27
real-Mongo cases skipped because the dedicated local URI was absent. The first
broader attempt exposed missing test import paths and `python-multipart` in the
minimal private environment. Matching repository dependency pins and the test
helper path are now explicit in the workflow; the financial tests remain intact.

This source change does not authorize another deployment. Coordinate one
publisher after the existing release completes its full official three-probe
verification and closes its lease. Preserve frozen source/intent pairs; a later
integrated source needs its own reviewed build and intent before publication.
