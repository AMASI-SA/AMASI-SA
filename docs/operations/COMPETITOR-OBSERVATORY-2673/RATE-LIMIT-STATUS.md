# Rate-limit handling: implementation checkpoint

Branch: `codex/competitor-observatory-2673-rate-limit-j891e`.
Base: `891e2c579bbd1742b97c791d422524b0824c9ffa`.
Separate from frozen source PR2718 and the polling followup PR2715.

The native night round contained21 quarantined sources, no accepted capture.
A single separate approved preview returned HTTP429. That preview does not
prove the reason for all21 night failures. Originals remain outside the public
repository; no merchant names, addresses, products or credentials are included.

Deterministic reproductions showed that collection evidence omitted Retry-After
and transport redaction erased even a typed429. The server then classified the
refusal as generic incomplete capture. The current slice retains only typed,
bounded refusal fields and a normalized wait, checks source/scope binding before
the specific rejection, and explains that rejection in the native run ledger.
It never accepts incomplete products or replaces a successful snapshot.
Unknown error text remains private. HTTP dates and long delta-second directives
are parsed without shortening the announced wait.

Fresh secondary Windows verification:2 intended baseline failures with9 controls;
then1 transport failure with11 controls. The repaired backend slice passed103
cases, exit0. The new interface case failed with21 controls before the display
change, then22 page cases passed, exit0. Frontend used the existing dependency
tree through a junction; this is not a frozen-lock Linux qualification.

Remaining: persistent coordinated worker cooldown before future claims, safe
navigation retry handling, complete affected and governed checks, independent
review and current-source requalification after Production advances. Provider
access and the next original scheduled round remain live acceptance gates.
No requeue, synthetic backfill or diagnostic import is allowed. Permanent
workers, configuration, schedule, release guard, /app and Production unchanged.

Protocol references:
- https://www.rfc-editor.org/rfc/rfc6585#section-4
- https://www.rfc-editor.org/rfc/rfc9110#section-10.2.3

Status: WIP, not ready to merge or deploy.
