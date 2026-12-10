# CSA267 Windows input-reader correction

This is the reviewed continuation for the already successful `rubyopt-v1` preparation. It uses frozen bot source `e478f1454ec6c8b28a5c9eb51e39ac53baf847dc`. Actual activation has not been performed or observed by this handoff.

## Actual failure and correction

The original owner `f1bfa89676215686d41446ff8392374d838713c041f498dbca520bd10397f37e` stopped with admission-only `OWNER_INPUT_CHANGED`, before creating its attempt or contacting the host. The owner's subsequent complete diagnostic is retained in `ACTUAL-RUBYOPT-267-WINDOWS-INPUT-DIAGNOSTIC.json`; its JSON exactly matches the supplied handoff attachment.

All 12 files were stable within each metadata API and matched the seven earlier identity fields. All nine known hashes matched. Eight files differed only in `st_ctime_ns` between `lstat` and `fstat` on Python 3.13.15. Both the new activation attempt and new Windows helper directory were absent.

The corrected `read_plain` keeps all eight fields stable before and after reading within each API. It compares the other seven fields across APIs. Byte-count, size, plain-file, single-link, reparse/symlink and all existing SHA256 checks remain in force. Actual within-API change or any other identity mismatch is still rejected.

Replacing this one function with its original restores the complete original generated owner byte for byte. Bot source, host programs, profile, embedded evidence, deadlines, attempt names and retry controls are unchanged. The successful preparer and older deliveries are preserved. Successor source work #274/#279 is separate and is not inserted into this launcher.

## Exact delivery

- Owner: `Continue-AMASI-267-Rubyopt-WinStat.py`
- Bytes: **1176389**
- SHA256: **1a1f932b56ddcbaed8e448dc650f6c56ed9b8228cbe6c1dc9e30223e6d154c8b**
- PowerShell command: `Start-AMASI-267-Rubyopt-WinStat.ps1`
- Independent review: `WINSTAT-INDEPENDENT-REVIEW.json`
- Fresh verification: `WINSTAT-TESTS.json`

The reviewed owner is identical to the generated `delivery-rubyopt-winstat/Continue-AMASI-267-Rubyopt.py`; the distinct delivery name prevents confusion with the earlier executable. It uses the same operational attempt namespace and rejects an existing attempt.

Save the one new owner file in Downloads on the same Windows account and computer, beside the retained original preparation/dependency files. Run the hash-checked PowerShell command once. Do not repeat the successful preparer, run an old launcher, delete journals or modify retained inputs. The command uses the existing owner connection and private records; the ChatGPT preparation did not execute on OVH.

Current evidence expires **2026-12-11 03:24:00.800126 Asia/Riyadh** (00:24 UTC). The repair does not renew this evidence or change the six-hour gate. Expiry affects admission to activation, not the running Mezan service.

During execution, keep PowerShell open. The owner prints stage names and a bounded host-wait progress marker about every 30 seconds. On success it prints `AMASI267_RUBYOPT_ACTIVATION_AND_BACKUP_VERIFIED`, with `ok:true`, `activation_performed:true` and `reason_code:ACTIVATION_AND_BACKUP_VERIFIED`.

Return the complete final sanitized JSON. If it stops or the connection interrupts, return the last output before any further command; an interruption can follow activation and must not trigger an automatic retry. A fresh WhatsApp handset message is required after successful activation.

## Verification and limits

Root and independent reviewer each passed the 44 focused offline tests: 10 Windows identity, 18 owner continuation, 10 builder and 6 finalizer. The reviewer also ran all 10 identity checks against the exact generated owner, reproduced the old failure and verified the corrected behavior. These counts overlap and are not additive acceptance coverage.

Root and independent reviewer independently rebuilt all eight generated files byte for byte using the actual unchanged Mezan observation/capability inputs. Root verified the baseline Git blobs and the full function-reversal comparison. Root's first copied test environment lacked the already generated preparer fixture; after restoring its exact hash-verified bytes, the same complete suite passed without code/test changes.

These are Linux offline tests with controlled Windows metadata. Actual Windows execution, signed live pairing, OVH switch, loaded 34-entry bank, Meta runtime proof, new off-host backup and handset acceptance remain pending. No new hosted CI, source merge, release publication or production change is claimed by this operational checkpoint.
