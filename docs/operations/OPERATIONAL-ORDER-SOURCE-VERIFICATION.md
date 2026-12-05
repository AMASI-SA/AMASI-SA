# Manual verification of order sources

The owner can open the order check in the operational financial position and run one batch at a time. Opening the control reads the stored checkpoint. Each explicit action advances at most one checkpoint. The first run reads up to 100 order records for the authenticated owner per action.

After bootstrap, the default action follows changes to `unified_orders` from MongoDB's change stream. This includes local writes and changes to old orders whose Salla creation and update dates have not changed. Every run inserts a majority-committed boundary in a diagnostic collection. Its change-stream event closes the set of inputs. A later write remains available in the next run. Changed keys are deduplicated per owner and run before verification. During a busy interval, gathering the keys can take several actions before the first verification count appears.

The server projects order keys from the stream and scopes each subsequent order read to the authenticated owner. Temporary work rows contain identifiers and expiry metadata. They contain no order bodies, customer details or payment references. Authorization is rechecked before staging or reporting progress. The automatic MongoDB cleanup applies only to the two new diagnostic collections. A run is restarted before its temporary rows can expire.

Deletion, replacement, tenant reassignment or a gap in the oplog may prevent a reliable incremental classification. The same action then starts a new full scan in bounded pages. An owner can also request a fresh full scan after any completed run. A deployment without change-stream capability uses the full scan.

Counts describe source identity and freshness for the orders checked in that run. They do not attest receipt of money, produce accounting entries, replace the two-hour financial calculation or certify a current aggregate balance.
