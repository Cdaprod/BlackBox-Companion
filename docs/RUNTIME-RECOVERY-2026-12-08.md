# Runtime recovery — 2026-12-08

## Evidence and operational constraints

Three Docker build attempts failed before producing a candidate (full legacy,
minimal legacy, and BuildKit with only 540 KiB of committed source). The BuildKit
trace stopped at resolution of the already-present base image. Docker reported
the stargz snapshotter, 47.64 GiB available host storage, and an accessible
daemon. A stopped-container creation probe from the exact base succeeded in
0.75 s. This narrows the fault to the build path; the underlying Docker Desktop
defect is not yet established. Do not reset Docker, prune volumes, or switch
image stores while the existing services are in use.

## Verified offline recovery

Handoff job `2726fa93571643be902cacf8363ff7e6` succeeded. The stopped-container
overlay used base image
`sha256:61336df3f88dba5e7705ceeabcda2b2a489548344ae4c6a41f79e6baf632a8bb`
and committed source `cb299c75c21cc5182f4201393a3f9bc3478febca`.
All 19 overlay files were verified byte-for-byte with UID/GID 10001 before
committing. Commit completed in 13.83 s; parent layers and the runtime
configuration were preserved, except Docker omitted its false Linux
ArgsEscaped flag. The temporary container was removed.

The resulting candidate is
`sha256:9f9605e9a93a5d5b6ea0e5592e7c0150b0bba0fc247bd892b308d0217c4eb2c2`.
A second probe ran the final image without networking or writable rootfs and
verified file hashes, ownership and Python syntax. No production volumes were
mounted in that probe. The candidate tag is
`blackbox-companion-bridge-candidate:mvge-caption-20261208`.

The reusable recovery utility is
`agents/perception/build_bridge_offline_overlay.py` (commit 3c9488a).
It refuses existing tags, requires full image and Git identities, accepts only
the source-only Dockerfile contract, verifies the final image, and publishes its
local tag only after successful validation. Three isolated tests passed.
The actual candidate was constructed with the equivalent diagnostic sequence;
the reusable script itself has not yet been exercised end-to-end.

## LaunchAgent registration

Initial guarded commissioning job `c16d0bc828874247af1e18a3c80211fd` passed
candidate image validation and drained work, but bootstrap returned error 5
after bootout. It exited 1 and restored the original MLX runtime. Read-only
audit `b99775ddf37945fba31f4f2fcb1129ab` then confirmed the original agent
running with Background scheduling, normal memory pressure, maintenance false
and caption activation absent. A temporary isolated label successfully
completed Background → unregister → Standard → unregister; an absent label
returned launchctl status 113 and a specific not-found message. This does not
reproduce the resident-agent registration failure.

Commit 0cd7e09 adds bounded registration transitions and preserves the old
plist on disk before mutation. It waits for the original registration and PID
to exit; retries error 5 only after confirmed absence; rejects ambiguous
registration state; and uses the same guarded path for rollback. Four
isolated regression tests passed. The change has not yet established the
ultimate cause of the resident-agent failure.

Guarded retry `cb87b704319b48acabab768293020b23` started with the exact
verified candidate and unchanged committed bridge source. Inspect its persisted
result before any further change. Do not run concurrent commissioning or
manually toggle maintenance while that job is active. The existing encoder
commission lock is held throughout the retry.

Production caption activation, fresh canonical L3 publication, Qdrant
synchronization, and sustained end-to-end throughput remain acceptance gates.
No original media mutation, new permission or destructive cleanup is required.

## Successful production commissioning and publication

Guarded retry cb87b704319b48acabab768293020b23 exited 0. The installed
Standard-scheduled encoder returned 12/12 valid synthetic captions in 7.588 s;
visual embedding and query parity checks passed against the canonical space.
The replacement bridge preserved prior volumes, policy, 14,755 vectors and
three queued identities. A transient connection refusal occurred while the
bridge restarted; the bounded readiness check recovered. Activation persisted
with qualification digest
080f76c47cd5eacaa7597381b6452bc61ada6cd4128fa8af4f3fdcd78db1f87a.

Audit 86b948f9f1a8431986b57a094d6e7e1c confirmed healthy candidate image,
Standard scheduling, normal memory pressure and persisted activation. Its
initial catalog query failed because the lineage table is created lazily by
publication. Corrected read-only audit c604fc94d08142e7afdc9bbb337069bb
exited 0: 24/24 new active model-inferred caption receipts and vector records
synchronized, with all 24 corresponding point IDs independently retrieved from
Qdrant. Catalog 14,782/14,782 synced; L0 858, L1 525, L2 416, L3 12,983.
Worker metrics: 1 run, 24 published, 0 errors; 20.743 s processing, 10.005 s
inference, 31.578 s reservation; maintenance false.

The installed runtime now generates real automatic captions without treating
them as human-reviewed. This is first-batch acceptance, not sustained 7,000/h
catalog throughput or full hydration. Reservation dominates the measured
caption cycle; measure multiple cohorts and other indexing lanes before
changing fairness or host residency. Preserve the current working deployment,
do not roll back to an image that lacks the new lineage contract, and retain
explicit qualification and source-revision checks. The root cause of Docker's
builder stall remains unconfirmed; the verified recovery path avoids it.
