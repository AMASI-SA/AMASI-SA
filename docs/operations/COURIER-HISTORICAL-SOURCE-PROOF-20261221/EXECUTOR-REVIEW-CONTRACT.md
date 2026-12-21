# Explicit owner review of an unpriced external delivery

This pending slice corrects an inferred store-driver executor only after the
owner confirms the actual external carrier and the unfinished native assignment
is safely revoked. An ordinary carrier refresh or ordinary unassignment grants
no such authority. Existing fee, cash, proof, custody and payout guards remain.

The owner API must use the established actual-actor bank_manage/owner scope,
bounded snapshot preview, exact source/assignment binding and durable identical
request replay. It reuses the native unassignment transaction and its evidence
guards. Default native endpoints and payloads stay compatible. A trusted owner
confirmation may distinguish an externally delivered workflow projection from
native delivery evidence; it cannot bypass actual driver delivery fields,
earnings, collections, receipts, proof or acknowledged-custody guards.

The same native transaction preserves the original driver/fee/assignment history,
ends the active projection, records the owner confirmation and audit event, and
keeps Salla status and shipment labels unchanged. It claims no physical return,
native delivery time, new fee, cash collection, receipt, general ledger posting
or transfer of existing money. No notification or provider mutation is needed.

Normal reconciliation may supersede only an unpriced inferred driver registry
entry. It verifies the typed owner confirmation, released assignment, source
identity, approved external mapping and absence of booked fee/custody/settlement
claims. Frozen shipping/delivery financial facts require a separate financial
review. Preserve the prior registry in the correction provenance. A sealed
applied marker fixes the reviewed carrier so later provider carrier/status edits
cannot transfer the historical service again. Later native contradictions hold
for matching; they never erase established money.

Acceptance requires actual source/reducer and owner HTTP/Mongo/CAS/replay tests,
default unassignment regression, actor/source/money negative cases, actual owner
UI and unchanged monthly completeness checks. This document grants no live write
or release lease. Current source0bcf4fac9951673dbfd656ec03c8ed2325e55894 remains
the separately verified459backend/1689UI baseline while this slice is developed.
