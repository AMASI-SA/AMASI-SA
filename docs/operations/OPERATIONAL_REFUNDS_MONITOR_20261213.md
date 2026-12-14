# Read-only monitor for customer refunds — evidence contract

Reviewed existing Mezan operational code:
- `backend/operational_customer_returns.py::observed_salla_refund`: `payment_actions.refund_action.refunded_transactions` is a Salla refund hint only, not a bank/provider debit.
- `backend/operational_customer_returns.py::save_case`: `salla_refund_recorded` is documentation without accounting debit; `salla_refund_confirmed` requires the actual `refund_source_type` (bank/provider), ID, reference and date. Item returns and standalone order compensation are distinct.
- `backend/operational_workspace_refunds.py::record_refund_execution`: accountant records an already executed refund on the existing writer; bank and original provider are different possible payment sources. No monitor action invokes that method.
- `backend/operational_customer_adjustments.py::refund_totals`: pending reservation, documented-only, executed and matched refund evidence must not be summed as if each were a new debit.
- `operational_workspace_refunds.py::recorded_bank_refund_match`, `provider_refund_match`: existing-effect matching must be consulted before any retry.

## User case

Order 500 SAR, Salla shows a partial 80 SAR refund, accountant has not specified if the 80 SAR actually came out of bank or original gateway. Dedicated monitor `refund_sources` shows:
- Source order number and refund case/reference; 80 SAR and `partial` when original paid basis is verified.
- `awaiting_account_source` / `refund_payout_account_missing`. **No financial effect is posted** merely because Salla shows the action.
- Deep-link to existing authorized Mezan `?view=refund` workflow; user must inspect actual bank/provider statement, choose the real debit source and save original execution reference without double booking.

A different case, with actual source+execution confirmed **and complete evidence that no committed accounting effect exists**, is `not_posted`. Pending refund requests awaiting execution are `awaiting_execution` rather than posting failures. Untrusted aggregate, duplicate source identity, unclear original paid basis, missing effect coverage or pre-opening event is never guessed.

## Adapter boundary

`backend/operational_monitor_refund_detector.py::monitor_refunds` is a **pure classifier** accepting:
- `order` owner-scoped original `order_id,order_number,paid_original_sar,salla_refund_observation`.
- `cases`: only existing owner-scoped saved `customer_returns` cases.
- `effect_by_case`: verified actual **committed effect** per case ID; absence of evidence is UNKNOWN, not False.
- `source_complete,effects_complete`: explicit independently verified completeness booleans.
- `within_period`: verified event-based activation period classification.

It writes nothing and is deliberately unmounted. A separate independently authenticated/period-bounded producer must first prove source completeness and map each effect exactly, respecting branch #2372/#2373 output contract, before updating saved monitoring snapshots. Only then may it report an exact zero. No automatic scans on finance page loading, no changes to posting rules/conditions, no historical backfill.
