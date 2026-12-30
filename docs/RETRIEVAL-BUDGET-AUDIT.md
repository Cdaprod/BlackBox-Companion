# Media retrieval budget audit

## Live observation · 2026-12-30 21:33 UTC

The running bridge image tag was `playback-recovery-1f8aca8`, image ID
`sha256:faec66c106c1869121524ecf3577db213e63c1148f9e60b8a42ebfc86e53d2e2`.
The running acquisition policy module SHA-256 was
`9b060f59b2d4aa66107d8c04c72fce251763342b09ea99c052854303368afeb8`.
The database was opened read-only. No policy, media, or runtime was changed.

The policy has a 20 GiB rolling 24-hour limit, with 2 GiB protected for native
renders. The observed charged total was 19,326,381,856 bytes, leaving 970,976
bytes for interactive/background requests. The minimum grant is 8 MiB. At the
snapshot there were no active or retained leases or processing buffers, and
no hourly-limit pressure. The earliest estimated minimum grant was
2026-12-30 22:40:06 UTC, conditional on no further charges or policy changes.
This is a rolling window, not a midnight reset.

| Rolling ledger category | Requests | Charged bytes |
| --- | ---: | ---: |
| Failed visual, no observed bytes | 53 | 14,227,079,168 |
| Expired visual, no observed bytes | 3 | 805,306,368 |
| Failed audio, no observed bytes | 4 | 1,073,741,824 |
| Failed interactive preview, no observed bytes | 1 | 9,437,184 |
| Completed audio, visual and preview with observed bytes | 63 | 3,210,817,312 |
| Unused audio | 6 | 0 |

The 53 failed visual requests linked to unavailable analysis results, with no
native acquisition outcome recorded. The running schema lacked the measurement
table. The records do not establish whether those requests transferred zero
or some bytes, so their historical charges cannot safely be refunded. Eight
asset/revision groups had repeat attempts; this alone does not prove duplicate
downloads. PhotoKit private cache and wire traffic are not measured here.

## Candidate qualification

The candidate accepts authenticated terminal measurements after an interactive
lease is cancelled or expires, without restoring access. Confirmed pre-transfer
and measured partial receipts reconcile the charge; unknown consumption retains
the reservation. Duplicate or conflicting late receipts cannot change the
first recorded measurement. Closing a preview no longer treats encoded preview
bytes as source bytes. Cache reuse and revocation are checked separately.

Focused regression tests exercise cancellation, late receipts, unknown
consumption, unmeasured previews, and repeated cached playback with one source
lease. These are controlled tests, not live iOS playback evidence. A matching
bridge and native agent need separate qualification before activation. No
historical charges, quotas, authorization policies or production components
were changed. Verify live cache reuse and PhotoKit receipt delivery during
controlled release qualification.

Verification: 9 focused cases passed; the acquisition policy and MCP regression
suites passed 83 tests. The focused cases first reproduced the late-receipt
and preview-byte failures on the unchanged candidate.
