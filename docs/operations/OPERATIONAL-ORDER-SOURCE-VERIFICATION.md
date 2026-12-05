# Manual verification of order sources

The owner can open the order check in the operational financial position and run one batch at a time. Opening the control reads the stored checkpoint. Each explicit action advances at most one checkpoint. The first run reads up to 100 order records for the authenticated owner per action.

After bootstrap, the default action follows changes to `unified_orders` from MongoDB's change stream. This includes local writes and changes to old orders whose Salla creation and update dates have not changed. Every run inserts a majority-committed boundary in a diagnostic collection. Its change-stream event closes the set of inputs. A later write remains available in the next run. Changed keys are deduplicated per owner and run before verification. During a busy interval, gathering the keys can take several actions before the first verification count appears.

The server projects order keys from the stream and scopes each subsequent order read to the authenticated owner. Temporary work rows contain identifiers and expiry metadata. They contain no order bodies, customer details or payment references. Authorization is rechecked before staging or reporting progress. The automatic MongoDB cleanup applies only to the two new diagnostic collections. A run is restarted before its temporary rows can expire.

Deletion, replacement, tenant reassignment or a gap in the oplog may prevent a reliable incremental classification. The same action then starts a new full scan in bounded pages. An owner can also request a fresh full scan after any completed run. A deployment without change-stream capability uses the full scan.

Counts describe source identity and freshness for the orders checked in that run. They do not attest receipt of money, produce accounting entries, replace the two-hour financial calculation or certify a current aggregate balance.

## Owner payment verification

In operational finance, open the tools view and select **عرض دفعة المدفوعات**. Opening a page reads up to five signed inbox events. The first page fixes the upper time bound. Continue using the returned cursor so events that arrive during a run do not reorder pages. A single order can have several events.

The explicit verification action processes the displayed events in sequence. A pending event can use its ordinary worker claim only after its next scheduled attempt is due and its lease is free. A previously completed event uses a separate short-lived claim and retains its original completion and attempt history. Financial evidence is checked against the authenticated merchant, canonical order, original capture, amount, currency, timestamp and existing financial state. A paid order page by itself does not authorize a new entry. An ambiguous native capture, a manual collection overlap or an unavailable permission remains held. Do not clear a hold by editing the inbox.

For reconciliation, group proven results by the receipt key and the original payment method. Separate a newly posted receipt from an existing one and disclose whether the worker or the owner action committed it. A busy claim, scheduled retry, missing receipt or an unread order is not evidence of a missing financial entry. Match statement postings separately where appropriate. For foreign currency use original provider evidence and the supported settlement-currency matching route. Never apply an estimated exchange rate to force a match.

## Large balance refresh

The periodic or manual financial calculation reads the complete owner order cohort, including old orders relevant to uniqueness or historical costs. Large inputs are spooled in bounded encrypted temporary pages during the attempt. A failed read, loss of authorization, cancellation or capacity error must not replace the last committed calculation. Existing financial and time gates are unchanged. Record the before/after calculation revision, opening and previous movement preservation, increase in duplicate identities, and any excluded or undated evidence. The input scan and the five-event payment check can be used independently of this aggregate calculation.
