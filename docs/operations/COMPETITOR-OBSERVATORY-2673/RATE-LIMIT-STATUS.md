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

The second slice shares a private SQLite refusal deadline between worker roles.
It records the full announced wait before submitting that one observation and
prevents a future native claim while paused. Concurrent shorter waits cannot
shorten it, new instances retain it, and corrupt state fails closed. SIGTERM
interrupts waiting without another claim. Persistent serving now requires an
explicit `COMPETITOR_OBSERVATORY_COOLDOWN_FILE`, named
`provider-cooldown.sqlite3`, in the same private0700 directory mounted writable
into both roles; the file is0600 and outside the checkout. It contains a deadline
only. One-shot diagnostics may use process-local state. If the provider gives
no usable directive, future claims pause one hour; even a zero directive pauses
at least60seconds. No failed original run is retried, requeued or relabeled.

Navigation never retries429.5xx retries occur only for a supported short
directive; longer or malformed waits return the original response without
shortening it. Navigation-level429 is transported as a typed refusal without
inventing DOM or completion evidence. Source/scope capture proof stays strict.

Fresh current-base navigation reproduction:18FAIL/20controls, then green after
the bounded navigation change. The final affected backend run used
`--noconftest -Werror`:252PASS/1Windows-only POSIX-mode SKIP, exit0,13.08s.
Linux must run the mode case. A new fake-browser test initially failed because
its DNS stub returned a set instead of the resolver's list contract; the
harness was corrected without changing runtime, then34rate-limit tests passed.
Original failed XML and complete fresh stdout/stderr are private and retained.
Two actual HTTPS/replica-set Mongo cases additionally check that list and
document429 preserve the accepted35-product report and source history while
the current run alone is quarantined. They await the governed Mongo job;
the local affected count above does not include them.

Remaining: complete governed checks, independent review and current-source
requalification after Production advances, separate reviewed worker image and
private state activation. Provider access and the next original scheduled round
remain live acceptance gates. Passing synthetic checks does not remove a live
provider restriction.
No requeue, synthetic backfill or diagnostic import is allowed. Permanent
workers, configuration, schedule, release guard, /app and Production unchanged.

Protocol references:
- https://www.rfc-editor.org/rfc/rfc6585#section-4
- https://www.rfc-editor.org/rfc/rfc9110#section-10.2.3

Status: implementation prepared for review; not ready to merge or deploy.
