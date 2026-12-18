# Saved payroll monitor operational window

The owner reported June salary liabilities in the operational monitor although
the operational start is November 1. The saved payroll collector previously
read Employee OS monthly liabilities without loading the operational period.
It also classified inconsistent future liabilities before checking maturity.
Three regressions reproduced those false pending cases.

The collector now reads only the active owner's `_id`, `owner_id`, `status`
and timezone-aware `started_at`. It converts the start to the Riyadh business
date and includes that whole date. Liabilities before that date or after the
observation date do not become current pending cases, including rows with a
conflicting saved status. An unknown, foreign, inactive or unzoned period fails
closed before reading salary liabilities. Current-period overdue and source
consistency reviews retain their existing behavior and partial coverage.

This changes saved monitoring only. It does not generate/pay/accrue salaries,
modify salary start policy, rewrite openings, source liabilities or recorded
salary days, or approve any general-ledger effect. A June monitor row alone
does not establish that a June salary was included in operational balances;
that requires a separate read of the recorded financial period.

The three reproduced cases now pass. The payroll module passed45 tests and
the adjacent saved-cycle/worker/read-capability/isolation/publisher group
passed123. The complete real-Mongo worker-service file passed15 tests, including
two cycles with current, June, future, boundary and foreign-owner liabilities;
source BSON and indexes stayed unchanged. Original-owner read-only acceptance
and the owner's requested all25-category period audit remain in progress.
Source must receive
fresh CI and a new exact-merge A/B release; never reuse release2510's lease.
