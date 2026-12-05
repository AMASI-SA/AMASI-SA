# Independent inventory and finance input sizes

This change isolates the verified inventory scope from the incomplete financial reducer in PR #2311. The protected base at implementation was 15fd9e0925c45a1895fb0b4a7d5e72fd08ac9c7a.

The opt-in inventory worker uses one owner-scoped native stock snapshot. The Mongo cursor is read in batches of at most 16 documents and its shared source admission limit is 32 MiB for the entire build. Missing, duplicate or unproved valuation evidence cannot become a zero or an authoritative value. The read tool serves only checked derived pages. Requests cannot trigger a build. A completed inventory generation is an observation at a stated time and has no financial revision.

Activation uses the existing finance owner authorization and the non-secret MEZAN_MCP_INVENTORY_READ_ENABLED switch on the gateway and background worker. The worker's normal retry interval is five minutes. After deployment, verify the exact V5 release, then read the status followed by items for its expected generation. Scope or budget failures must remain visible without publishing a partial generation.

On an existing failed finance capacity check, status may also return report_paged_bytes_by_group. These are fixed numeric categories from the already-validated storage manifest. An unknown storage path contributes only its size to the remainder. Revision, owner and release fences remain in place. The financial report's calculation, reads and 32 MiB limit are unchanged.

## Isolated verification

The focused finance and inventory tests passed 57 cases. Native Mongo replica-set verification passed for 2 and 1,002 rows and rejected an oversized source without changing the originals. The measured 1,002-row build was 256 ms wall, 195 ms process CPU and 6,737,920 bytes sampled RSS growth in this local fixture. These are test measurements.

Full financial release acceptance remains in #2311. With its source c932c5d1, 11,000 synthetic supplier claims produced 11,000.00 SAR payable in the original report. The 55,821,277-byte required obligations root still failed the separate complete-snapshot worker. No financial amount, stock source or ERP record was modified by the tests. No production publication is implied by this checkpoint.
