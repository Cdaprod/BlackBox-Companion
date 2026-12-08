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

## Milestone 4: sparse gap traversal and preparation admission

Audit 873b93c9bae34bafa67406c815b50728: four caption runs, 96 canonical
model-inferred vectors, zero worker errors; total catalog 14,866 vectors with
14,863 synchronized (three pending visual vectors). Standard scheduling and
normal host pressure remained verified.

Prepared-cache audit f2270cd061294d9c90c079473b202fd5: 17,065 distinct current
native videos, 558 current ready frame preparations, 166 ready assets with
missing frame descriptions. No duplicate (asset,owner) keys at that snapshot.
Audit af6247d75c244fc88c2357a7c752d89a: 455 retry_pending frame rows, 31 blocked
rows without job identity, 3,782 current assets with a completed base visual
job but no ready corresponding prepared frames. These counts are not proof
that every blocked row is recoverable or that all sources are locally available.

Regression job 1688e90f88a4490699cd6e3c93f8e8df reproduced three failures:
empty first scan page, admission congestion charged as acquisition failure,
and duplicate marking charged as another attempt. Commit
8207c67d4ed9d4f0ae30e235e4ace35742695647 corrects these with bounded four-page
traversal and revision-aware cursor, typed preview admission deferral, and
idempotent duplicate job marking. Focused regression job
1a83741393684629b9754c0413d9a170 passed 119 tests.

The reusable offline builder itself passed end-to-end in job
f2b99b062b5548238e8e8c245c0f5c47: image
sha256:97a896e24fd361be4d3e3fb3d1f9beef1ac06f15cbcc0b27bca3c3bd38746c76,
tag blackbox-companion-bridge-candidate:gap-scan-8207c67, exact committed
source from 8207c67, parent and configuration verification.
Bridge-only guarded cutover job adb4d5c6593742cf95d371c66474f9fe exited 0.
The persistent caption compose override now references that image; previous
override is backed up as prior-gap-scan-8207c67.yaml. Preserved all 288 receipts,
three queued jobs, 15,089 vectors, policy, activation, mounted volumes,
other services, native encoder space and unchanged Standard LaunchAgent.

Audit 9f890e160f5847db93d0c87104cbdca6 verified first new runtime batch:
24/24 published, zero errors, 82 rows scanned over two pages, reservation
0.020 s, complete processing 22.292 s, inference 9.781 s. All 15,113 vectors
synced (L0 862, L1 530, L2 420, L3 13,301). All 312 active inferred captions
synced; 48/48 most recent sampled IDs independently retrieved from Qdrant.
Healthy bridge, maintenance false, normal pressure, heartbeat age 0.45 s.
Across the first to last receipt timestamps (888.72 s), the additional
288 caption receipts imply about 1,167 captions/hour over that observed
interval. This is not a sustained hour or total catalog throughput.

## Parallel integration review

Main remains the integration/commissioning authority. Two open draft PRs
reviewed against 8207c67, without merging or touching their worktrees:
- PR #2 Native Intelligence Studio: head c0daa9f6, diverged 13 ahead/4 behind,
  reported mergeable. Its own-job joins intentionally exclude standalone
  prepared-caption lineage. Extend selected temporal evidence and overview
  coverage with owner-bound active prepared-caption lineage and model-inferred
  receipts; preserve exact revision, local ID, source authorization, separate
  provenance, bounded reads and no-store. Include
  native_intelligence_inspection.py in the runtime overlay on integration.
  Keep the feature default disabled until coordinated tests and commissioning.
- PR #3 product README/showcase: head 0cde8c91, diverged 5 ahead/5 behind,
  reported not mergeable. Genuine dated historical captures are appropriately
  labelled; current owner captures, strict gate, latest-main reconciliation
  and checksum review are still outstanding. Do not publish new private media
  automatically or treat synthetic captures as actual owner footage.

Next: prioritize acquisition throughput for verified current missing-frame
assets, inspect historical attempt provenance before any recovery of blocked
rows, and measure durable publication over sustained intervals. Preserve the
existing commissioned runtime and unrelated dirty changes; no new Photos
permissions, source mutations, or speculative whole-catalog resets.

## Milestone 5: native acquisition admission and bounded historical recovery

User assigned PR #2 to a separate conversation; the main runtime track must
not edit or merge its work. Initial audit 11fc0c48062e470b90ae066155f220a6:
15,199/15,199 synced vectors, 384 inferred caption receipts. Current eligible
native video coverage by distinct asset: L0 text 656, L1 text 467, L1 sampled
sequence 62, L2 text 410, L3 visual 4,268, L3 text 673. Historical frame rows
without retained job identity: 30 blocked, 188 retry_pending at one attempt,
261 retry_pending at two attempts. Absence of retained job identity does not
prove that historical failures were spurious; expired preview jobs may have
been removed under the existing retention contract.

Commit b27a313e0f42b86b12d7055ad56349deadfc6f3d adds owner-aware multi-page
acquisition discovery (up to four pages of 128 references), exact expected
owner/revision admission, preservation of an active queued acquisition past
its retry deadline, and a durable one-time recovery ledger for ambiguous
blocked legacy frames. Legacy recovery is bounded, excludes retained jobs,
revocation, stale references, policy exclusions and stopped semantic work,
preserves previous attempt counts, and grants only one additional attempt.
The feature is default off (MEDIA_PREPARED_LEGACY_RECOVERY=1 opts in).
Five new tests cover recovery once across restart, stale/revoked/retained
source exclusion, sparse scanning, active job exhaustion and pinned owner.
Focused regression f599fa03051f430f97464f50744e3151: 124 passed.

Offline candidate job 02106de6ddc44798807045bd4e88c901 exited 0. Image
sha256:2746dcb616e541f14edb194f0eddee22e38444da51756516b3d09f9051ae4305,
tag blackbox-companion-bridge-candidate:acquisition-b27a313. Guarded
bridge-only deployment 03466ef29586408cbc3c7278da93a995 exited 0; preserved
15,318 vectors, 480 caption receipts, three queued identities, policy,
mounts, other service identities, native encoder space and LaunchAgent.
Persistent override updated; prior override backed up. Legacy recovery
remains disabled: the inspected dirty Swift ProbeApp.execute implementation
passes network:true when requesting video regardless of the job sampling
network_access field. This is a source-level contract mismatch, not yet proof
of the installed binary's exact behavior. Do not expand historical acquisition
until the native acquisition contract is reconciled and verified. ProbeApp
has unrelated pending changes; do not overwrite them or include them in a
selected-file commit. Existing source acquisition behavior and grants are
unchanged by the bridge deployment.

Audit 2351dd71879a436189b9d04b9a77d725: historical short-interval projection
already enabled with 160 active projections; no missing vectors for eligible
completed native observations. Semantic enrichment 126 completed, 531
review_required, one failed, two queued and five stale. Temporal understanding
9,572 pending, 454 completed, four queued, four retry_pending, ten
review_required, one failed. Recent 27 completed semantic jobs average 3.49 s
sampling and 33.07 s inference wall time (not a full end-to-end latency).
Lower-layer evidence creation, not embedding repair, is the principal gap.
Read-only follow-up audit ed50765032d94d69bfaac664276eda67 is checking reverse
short-scope eligibility and caption-derived summary opportunities. Do not
claim coverage or throughput gains from unqualified projections, duplicate
vectors, or artificial temporal events. Complete catalog hydration and
7,000 sustained new canonical vectors/hour are still outstanding.
