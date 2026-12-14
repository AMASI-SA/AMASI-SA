# Saved driver POS/bank receipt candidate monitor

Owner goal: show all store-driver network/bank receipt approvals still awaiting accountant review inside Operational Balances → إدارة المراقبة → إيصالات الموصلين غير المعتمدة.

Source currently exists in Mezan:
- `store_delivery_payment_reviews` contains an owner-scoped review per assigned delivery with `status=pending/approved/rejected`, amount, `payment_method=bank_transfer/card_terminal` and `receipt_reference`.
- `store_delivery_receipts` holds the uploaded receipt bytes, token, bound state and SHA256. Monitoring reads **metadata only** and does not view receipt binary, approve it or allocate any bank/terminal account.
- Only `operational_driver_review_report.validated_review_facts` plus the saved actual bank/POS effect establishes a real approved accounting entry. A source row's `approved` status alone is not enough.

New candidate-only `backend/operational_monitor_saved_driver_receipts.py`:
- `pending` with one matching bound SHA256 receipt -> `awaiting_approval`.
- `pending` without a matching receipt -> `needs_review` (missing evidence).
- `approved` but no effect proof in the candidate scan -> `source_unavailable`, not `not_posted`.
- Rejected/cancelled not due; source wrong owner, duplicates, or unbounded scan fail.
- Only the owner-matched records, fixed safe fields and data below 250 review rows / 500 receipt-metadata rows; no images, URLs, customer phones or names.
- **All results remain partial coverage with count=null**, even if zero candidates, until fully verified source inventory and genuine committed accounting effect mapping are connected.
- Pure synthetic tests cover all cases, privacy, owner constraints and negative scenarios.

No API route, scheduled task, money posting, receipt approval, production activation or connection to the main finance page is added. This must stay off account/asset/report requests. After independent source and effect validation, the saved publisher from #2380 can persist the results for UI #2375.
