# Milestone 3 handoff — December 7, 2026

## Last verified production state

- Existing MLX visual encoder and prior bridge restored after the caption-service cutover timed out; no automated caption activation occurred.
- Live audit job 0872ab12add4420a91394cef08366b2c: 12,676/12,676 synchronized vectors, indexing policy enabled, encoder busy with normal memory pressure, native heartbeat 12.3 seconds old. The performance endpoint timed out on this audit; do not infer its latest maintenance status from that request. The rollback job 2f2ed66edf8d4619a330791ad6dcccd3 exited 1 after restoring the previous runtime and resuming admission.
- Previous signed PhotoKit app remains installed; adaptive polling candidate compiled but was rolled back because the native heartbeat stopped advancing.
- Private staging: 216 L3 caption candidates across 72 videos, last eligibility audit 210 current, six superseded/changed. Not canonical production vectors. Do not publish staged data as human-reviewed.
- Existing runtime, private qualification/staging data, caches, credentials and original Photos media are not Git artifacts.

## Verified implementation

- Visual MLX numerical compatibility and isolated service peak 7,166 visual vectors/hour; production generation verified, sustained catalog rate lower.
- Independent frame captions: 24/24 structurally valid real frames, 22/24 nearest existing text references; multimodal own-frame rank 24/24 (mean paired .807742 vs mismatched .594701). These same-cohort comparisons do not establish human-verified truth.
- 144 new staged vectors in the latest 48-video cohort: 7,572/hour caption+embedding compute; 4,063/hour including staging overhead.
- Isolated caption HTTP benchmark a429e9d6bdac4bc0a2640607510eb70c: 24/24 valid in 14.3895 seconds, 9.9652 seconds model inference, normal memory pressure. This ran caption inference in a separate process alongside the existing visual service; it does NOT establish safe co-residency in the installed process.
- Source: caption_provider.py, prepared_caption_worker.py, frame_caption_admission.py, service.py and guarded commission_caption_worker.py. Bounded inferred admission, evidence hashes, source revision/revocation, canonical text space, durable qualification and separate human review path. Automated publication remains disabled in production.
- Focused regression suite cb6b62c5580847f9a5921badc595f3aa: 120 passed, 3 deselected, one upstream warning. Candidate bridge built 61336df3f88d, not deployed.

## Milestone 3 execution order

1. Verify actual encoder/bridge readiness, maintenance false, native heartbeat and active/synced L-layer inventory. Do not restart a working service merely to inspect it.
2. Reproduce the installed caption inference timeout in an isolated process containing BOTH visual and caption models, with the actual legacy-to-MLX interpreter handoff and initialization/thread boundary. Investigate memory limit, allocator/Metal contention, and capture sanitized timing/error receipts. Avoid repeated blind production restarts. If co-residency is unsuitable, evaluate a bounded isolated subprocess using existing authorized runtime and host scheduling, with no new permissions.
3. Verify caption service, visual parity after caption cleanup, query/sequence compatibility, normal memory pressure and original queued identities before activating the lineage-aware bridge. Activation is explicitly bound to the qualification digest. Preserve rollback until the activation boundary; never roll back to a bridge that cannot enforce already-published lineage.
4. Verify fresh automatically admitted L3 vectors in SQLite and Qdrant, including source changes and deeper supersession. Then scale acquisition, canonical write batching and scheduler fairness. Do not silently count staged vectors, duplicate projections, or unsupported L2 changes as production completion.
5. Resolve native adaptive-agent startup regression with post-relaunch heartbeat and completed acquisition proof. Keep the previous signed app until qualified; no new Photos authorization or original source mutations.
6. Measure sustained new synchronized vectors/hour by L0/L1/L2/L3 text/L3 visual/sequence, not raw model rate. The 7,000/hour catalog target has NOT been achieved. Preserve evidence quality and existing scope.

See COMPANION-CONVERGENCE-AND-HYDRATION.md for prior receipts and source details.
