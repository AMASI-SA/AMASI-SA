# Courier unified release — handoff requested by the user

> Continuation checkpoint, December20: the implementation described below is now in progress in chat `01a2940d-3491-7543-a4bf-51a0ae70f814`. Read current `STATUS.json` first. Monthly/archive, corrected receipt finalization, proof API/viewer and the unified native UI have been implemented locally with focused passing evidence. Final integration, native process-loss recovery, CI, device acceptance and publication remain. The original "not implemented" descriptions below record the incoming handoff, not the latest implementation state. Production is unchanged by this continuation; do not publish its WIP checkpoint.

## Authority and current state

The user explicitly authorized finishing all agreed fixes and publishing a new unified APK, then requested that another chat take over. Play Protect investigation is deferred. Do not ask for the same publication authorization again. Still obey all current release, identity, lease and verification gates.

The new monthly/review/proof features are NOT implemented. The task branches currently integrate only the previously verified supplier-read and landscape-print fixes, plus accepted requirements/status documents. Green baseline CI is not proof of the planned new features or readiness to publish them.

- Backend: AMASI-SA/AMASI-SA, branch `codex/courier-monthly-unified-20261219`, Draft PR2535. Tested baseline checkpoint `06d4ad69c2709b148e27b3a0316ad6515db1ea93`; production integration base `1575e6d1f23ca54b3f36e30c2cfbc5078a41397b`. Supplier fix c3884ca2ac380a75b8aae938a61713bb04602b8e was cherry-picked. The final handoff checkpoint adds documentation only after this baseline.
- Native: AMASI-SA/amasi-mobile, same branch, Draft PR411. Tested baseline `ee53afc19a3ce0614442afc55939c9d42ebf5f1c`; release base `e8d2205f4624ae917748bef37915aae77103ada2`. Print fix cb46bca9aa523d9ad8e3a429eaea3e36331a5ced was cherry-picked. The handoff checkpoint adds status documentation only.
- Both branches are pushed and both PRs/worktrees are attached to the originating chat. Original PR2507/PR410 are not newly deployed by this integration. PR409 was already merged; preserve its provider grouping/services/invoice totals.
- No production change, release lease, new APK, real receipt decision or financial posting occurred in this task. Do not repeat earlier successful releases or previously authorized business entries.

## Required resume reads

Read current AGENTS.md, STATUS.json, CONTRACT.md and the latest task block in Issue1006, then freshly fetch and inspect branch heads, working status, PRs and CI. The continuation block is in the existing owned comment6236635684. Fetch current production before further integration; other chats are actively changing it. Keep original unrelated dirty work and peer releases untouched.

The approved private design notes/images are in the originating host's `courier-account-unified-design-20261218` report folder. Final main style is exec-7c4c3a01-ab68-4ab1-ba73-7b2d29808c38.png; metric sheets with day/month dates are exec-5b2e94bb-ae8c-47a5-adfd-5a1ca7953ada.png; tracking/proof preview is exec-98b5a652-6721-413b-9bc0-52cc1ec3fc18.png. The latter contains a visibly illustrative parcel image; NEVER use that generated image as actual order evidence. Older colorful account mocks are superseded.

## Remaining implementation

Implement every criterion in CONTRACT.md, including these final refinements:

1. Formal white/gray/burgundy unified account. Selected-month metrics exclude opening. Read-only previous balance, then the two monthly metrics, month net and grand total, pending-review button, ledger button, and finally receive/pay buttons. Remove manual previous-balance entry action while preserving all existing recorded balances.
2. Canonical Riyadh-month read, complete archived monthly closing/carry-forward and arbitrary-date opening. Preserve gross entitlement, physical cash and pending noncash components separately without duplicated postings. Actual delivery completion governs earned-fee month, not assignment. Late corrections must not silently rewrite closed history.
3. Latest-first complete ledger and entitlement/cash drill-down sheets,10 then10 on scroll. Include source order number and actual delivery date, displayed as day/month only. Preserve complete-period totals and canonical running balances, stable pagination, session/courier isolation, full order/entry traceability and real settlement voucher references.
4. Bank/POS pending-count button opens individual cards including carried cases. Correct among cash/bank/POS with the order's authoritative full remaining COD amount locked, proper bank/POS/cashbox selection, and actual cash location. Save correction first; it stays pending. Final review separately posts or matches the economic receipt exactly once and updates pending/account state.
5. Retain correct distinction between cash held by courier and physical cash already received by the company. Do not increase a company cashbox merely from changing a method label. Do not duplicate fees, deposits, source obligations, remittances or approval effects. Preserve source revisions, permissions and audit history.
6. Shared confirmed success/failure result dialogs for edits, bank/POS/cash review, receiving and paying: circle/check or cross, specific operation/reason, OK or automatic5-second dismissal, retained input on failure. Reconcile uncertain transport outcomes rather than blindly retrying financial writes.
7. Current-month default print, historical/custom ranges, correct prior balance immediately before From Date as first financial row, all transactions retained, A4 landscape. The10-row loading limit is only for screen fetching.
8. Actual completed-delivery courier row in order tracking gains authorized saved-photo viewing if evidence exists, with zoom/back and accurate empty/error/loading states. Do not confuse current carrier/assignment with the actual delivery actor or substitute payment receipts as delivery proof.
9. Responsive RTL layouts, narrow/wide/short phones, larger fonts, keyboard/safe areas, full amounts and accessible actions. Integrated verification, production publication and signed higher-version APK installation/link.

## Source seams already located

Backend:
- operational_balance_workspace.py: checked_read, ledger_items and existing dated statement/PDF routes already reconcile the canonical saved source.
- operational_workspace_projection.py: statement computes opening-before-date and full running balances; do not create another balance store or import unbooked native fee metadata as money.
- operational_driver_statement_pdf.py and its tests: native delivery metadata can be informational with zero financial effect. Reconcile rather than silently invent fee money.
- operational_driver_account_read.py; store_delivery_settlement_routes.py; operational_driver_settlement_bridge.py: current native settlements include pending courier confirmation. Inspect authoritative states; do not claim a completed money posting from merely saving a pending request.
- store_delivery_payment_review_routes.py; operational_driver_payment_review.py; operational_driver_pending_receipts.py: preserve existing operational/native source selection, source revision/session scope and sealed decisions. Existing approval requires real bank-movement matching/POS receivable proof. Extend through proper financial seams rather than fabricating settlement references or weakening validation.
- mobile_order_tracking.py: investigate the existing stored delivery-evidence source and permission-preserving API representation.

Native:
- app/(tabs)/couriers.tsx contains the current four-tab account/payment UI and action/review state. Replace the two account/payment surfaces with the agreed unified component without losing delivery/cancellation behavior.
- src/features/couriers/repository.ts has the existing settlement/review contracts and image authorization. New monthly/read/correction APIs are not added yet.
- src/features/couriers/statementPrint.ts already contains the landscape fix.
- src/features/globalOrderTracking/{repository.ts,GlobalOrderSearch.tsx}: current DTO/parser has delivery actor/note but no proof metadata. Button-only UI is not evidence retrieval.
- New native frontend/node_modules is a junction to the already locked96 dependency tree; no dependency/lockfile change was made.

## Verification completed

On the integrated baseline: Python supplier HTTP regression exit0,10 passed,6 warnings,9.27s; native statement transport/date and actual calendar/print/share/close/badge contracts exit0.

Fresh PR read on December20: backend baseline06d4ad69 has24 successful checks,6 explicit skips and no pending/failing checks. Native baselineee53afc1 has successful frontend-checks and4 scope-skipped optional jobs. These include no new-feature tests because no new-feature code exists. After implementation, run focused failure/retry/concurrency/accounting invariants, public HTTP/consumer integration and integrated CI/device acceptance on the exact final source.

## Publication requirements

Use the current protocol-v5 AGENTS instructions, not an old release identity: refreshed reviewed sourceA, governed reproducible artifact and intent-onlyB, actual Linux adapter rehearsal, inactive shared lease, prepare/prepublish, newer visible Deployment Succeeded and exact three-probe production identity/hash/frontend verification. Never clear another chat's lease or use reset --hard. Preserve unrelated Emergent files. Freeze only after all source implementation/testing is complete.

Then select an unused Android version above96 after checking current builds, retain the existing package/signing identity, build a fresh unified APK, verify hash/signature/package and update-install acceptance without clearing app data, and provide the installation link. The user has reported96 installed after Install anyway; classify that phone's installation as user-confirmed, while the separate Play Protect warning remains deferred and unexplained. Do not rebuild96 or claim a false-positive/safe verdict without supporting review.

Next safe action: inspect the canonical monthly read/summary/archive seam and write focused synthetic regression/acceptance cases, then implement a thin server-to-native monthly account slice before the review mutations. This handoff is not a request to publish the WIP branches immediately.
