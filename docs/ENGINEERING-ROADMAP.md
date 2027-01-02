# Engineering roadmap and qualification ledger

Inventory reviewed 2026-12-30. GitHub main: 214e52b471191b16435fbed6014ab7832d00b9b7. Integration qualification candidate: fafe95f5b709a96f4f0daeee0d01b1a2a1d76269. These are different source lines; the candidate is not a deployed release. GitHub status is preserved. This ledger records evidence, not acceptance.

## Current priorities

1. P0: revision-bound source acquisition and synchronized playback/rendering; keep the owner scope in AGENTS.md. Preserve source grants, original audio and cancellation. AUD-05 music reconstruction is out of scope. Do not infer completion from closed subtasks.
2. QOE-03Q (#63, milestone 12): qualify original-reference corpus, paired cold/warm/replay across web/native/MCP, cloud under existing budget, and physical iOS. QOE-01 instrumentation and QOE-02 synthetic performance are implemented candidates. QOE-03 at fafe95f is exploratory: 73 focused checks, one derived reference, CRF 26 6.13% smaller and 24.13% faster, VMAF +0.710 but SSIM -0.00152. No profile promotion. See QOE-03.md and qoe-03-benchmark.json.
3. RES-01A (#64, milestone 13): independent read-only discovery, see RES-01.md. QOS supports QoE; external storage is optional. First attribute the 256-source render workload before choosing spill, mapping or scheduling. #15 concerns configuration-first tuning; reuse #23 telemetry. No formatting, migration, Docker settings changes or activation.
4. Discovery and editing: #62 cross-year grouping is a draft based on the frontend branch, not main; #4/#6 track discovery gaps. #60 tracks authoritative composition persistence; #10 remains open for destination validation/delivery/lifecycle. #41 and #42 are narrower export and sampled fidelity evidence. #9 depends on destination-aware #8 and authorized external commissioning.
5. UI: draft PR #51 and #52–59 preserve the spatial five-workspace design and shared playback; #5/#7 are scoped presentation work. #50 reference-based albums/bookmarks must preserve one inventory. Visual and physical owner acceptance remain distinct from code. PR #13 is a separate direct timeline draft; do not merge or overwrite active work.
6. Release and integration: INF #16/#17, QA #37 and historical scoped closed gates retain their exact receipts; #32 and #29 remain open for connected-client and cross-platform acceptance. Handoff shows two stale unaccepted objectives (AUD/DISC/EDIT and DISC/EDIT), with no unfinished jobs in the observed snapshot. Review their original criteria and current revision before any replan; do not accept or restart them implicitly. Other worktrees remain untouched.

## Qualification gates

- Original references: prefer authorized accessible originals; preserve private bindings outside Git. Check ledger and reservations before authorized PhotoKit network acquisition, stage once, never reset quota. No accessible representative original corpus was established by the prior 52 network-disabled probes.
- Pair identical workloads and endpoint definitions. Native proxy readiness (4.09 s) and standalone decoded frame (252 ms) are not native presented frames. Simulated MCP 2.10 s first frame and 72.7 ms replay are not ChatGPT iOS. Historical 65.22 s has no correlated trace.
- 256-source synthetic case timed out at 120 s with 94 picture encodes at 105 s. The serial incremental renderer invokes multiple FFmpeg/ffprobe operations per segment; this is a code-path observation, not a measured root cause. Capture queue, process time, pressure and I/O before proposing changes. No memory exhaustion established.
- Runtime image tag playback-recovery-1f8aca8 versus OCI c079d363; running MCP and preview hashes match 1f8aca8, server differs by a CORS line. Digest sha256:faec66c106c1869121524ecf3577db213e63c1148f9e60b8a42ebfc86e53d2e2. No relabel or redeploy. Determine build provenance before activation.
- Production activation, profile promotion, hardware changes and issue closure remain separate decisions. Track missing measurements as pending; record exact revisions and authorized evidence in Handoff.

## GitHub milestone inventory

- [2 — INF — Infrastructure & Release Engineering](https://github.com/Cdaprod/BlackBox-Companion/milestone/2): open
- [3 — AUD — Audio Intelligence & Acoustic Analysis](https://github.com/Cdaprod/BlackBox-Companion/milestone/3): open
- [4 — PERF — Performance & Resource Governance](https://github.com/Cdaprod/BlackBox-Companion/milestone/4): open
- [5 — DISC — Multimodal Discovery & Project Intelligence](https://github.com/Cdaprod/BlackBox-Companion/milestone/5): open
- [6 — EDIT — Editorial Production & Deliverables](https://github.com/Cdaprod/BlackBox-Companion/milestone/6): open
- [7 — UI — Editorial Experience & Cross-Platform Interface](https://github.com/Cdaprod/BlackBox-Companion/milestone/7): open
- [8 — MEM — Creator Memory & Publication Intelligence](https://github.com/Cdaprod/BlackBox-Companion/milestone/8): open
- [9 — MCP — Agentic Editorial Operations & Integration](https://github.com/Cdaprod/BlackBox-Companion/milestone/9): open
- [10 — QA — Quality Assurance & Production Acceptance](https://github.com/Cdaprod/BlackBox-Companion/milestone/10): open
- [11 — LIB — Media Library & Collection Intelligence](https://github.com/Cdaprod/BlackBox-Companion/milestone/11): open
- [12 — QOE — Quality of Experience & Playback Intelligence](https://github.com/Cdaprod/BlackBox-Companion/milestone/12): open
- [13 — QOS — Quality of Service & Resource Engineering](https://github.com/Cdaprod/BlackBox-Companion/milestone/13): open

## Issue register

State is GitHub state, not a claim that all acceptance gates passed. Pull requests also appear below.

- [#4](https://github.com/Cdaprod/BlackBox-Companion/issues/4) Fix pair-only automatic narrative discovery and enable adaptive multi-scene compilations in Assets — open, M5
- [#5](https://github.com/Cdaprod/BlackBox-Companion/issues/5) Fix undersized and obscured thumbnails in Assets → Suggested intervals (Moments worth reviewing) — open, M7
- [#6](https://github.com/Cdaprod/BlackBox-Companion/issues/6) Related recordings is empty: surface stop/reframe/resume capture sessions and multimodal relationships — open, M5
- [#7](https://github.com/Cdaprod/BlackBox-Companion/issues/7) Unify Assets playback and editorial review using the existing Companion architecture — open, M7
- [#8](https://github.com/Cdaprod/BlackBox-Companion/issues/8) Extend existing YouTube, Facebook and creator profiles into destination-aware editorial UI/UX — open, M7
- [#9](https://github.com/Cdaprod/BlackBox-Companion/issues/9) Integrate publishing platforms and destination connection settings into the existing Companion UI — open, M6
- [#10](https://github.com/Cdaprod/BlackBox-Companion/issues/10) EDIT-04: Complete storage-light native deliverables, destination validation, delivery and artifact lifecycle — open, M6
- [#15](https://github.com/Cdaprod/BlackBox-Companion/issues/15) Improvement: Configuration-first runtime performance optimization — open, M4
- [#16](https://github.com/Cdaprod/BlackBox-Companion/issues/16) INF-01: Immutable dashboard delivery — closed, M2
- [#17](https://github.com/Cdaprod/BlackBox-Companion/issues/17) INF-02: Reproducible releases — closed, M2
- [#18](https://github.com/Cdaprod/BlackBox-Companion/issues/18) AUD-01: Signed native permissions and identity — closed, M3
- [#19](https://github.com/Cdaprod/BlackBox-Companion/issues/19) AUD-02: Bounded acoustic acquisition — closed, M3
- [#20](https://github.com/Cdaprod/BlackBox-Companion/issues/20) AUD-03: Speech, vector persistence and retrieval — closed, M3
- [#21](https://github.com/Cdaprod/BlackBox-Companion/issues/21) AUD-04: Acoustic overlap candidates and shared-origin discrimination — open, M3
- [#22](https://github.com/Cdaprod/BlackBox-Companion/issues/22) AUD-05: Passage and gap review — open, M3
- [#23](https://github.com/Cdaprod/BlackBox-Companion/issues/23) PERF-01: Scoped throughput and resource telemetry — closed, M4
- [#24](https://github.com/Cdaprod/BlackBox-Companion/issues/24) DISC-01: Cross-date multimodal grouping and chapter evidence — closed, M5
- [#25](https://github.com/Cdaprod/BlackBox-Companion/issues/25) DISC-02: Policy-bounded demand replenishment — closed, M5
- [#26](https://github.com/Cdaprod/BlackBox-Companion/issues/26) EDIT-01: Speech-led multitrack plans — closed, M6
- [#27](https://github.com/Cdaprod/BlackBox-Companion/issues/27) EDIT-02: Immutable editable track revisions — closed, M6
- [#28](https://github.com/Cdaprod/BlackBox-Companion/issues/28) EDIT-03: Scoped JIT render and short-dialogue verifier — closed, M6
- [#29](https://github.com/Cdaprod/BlackBox-Companion/issues/29) UI-01: Web and Swift review, playback and recall surfaces — open, M7
- [#30](https://github.com/Cdaprod/BlackBox-Companion/issues/30) MEM-01: Durable creator decisions, series and recall — closed, M8
- [#31](https://github.com/Cdaprod/BlackBox-Companion/issues/31) MEM-02: Provider-scoped publication observations — closed, M8
- [#32](https://github.com/Cdaprod/BlackBox-Companion/issues/32) MCP-01: Server operator and scoped editorial tools — open, M9
- [#33](https://github.com/Cdaprod/BlackBox-Companion/issues/33) MCP-02: Bounded storyline review and handoff — closed, M9
- [#34](https://github.com/Cdaprod/BlackBox-Companion/issues/34) MEM-02: Provider-scoped publication observations — closed
- [#35](https://github.com/Cdaprod/BlackBox-Companion/issues/35) MCP-01: Server operator and scoped editorial tools — closed
- [#36](https://github.com/Cdaprod/BlackBox-Companion/issues/36) MCP-02: Bounded storyline review and handoff — closed
- [#37](https://github.com/Cdaprod/BlackBox-Companion/issues/37) QA-01: Regression and four real source cases — closed, M10
- [#38](https://github.com/Cdaprod/BlackBox-Companion/issues/38) QA-01: Regression and four real source cases — closed
- [#39](https://github.com/Cdaprod/BlackBox-Companion/issues/39) Implement bounded resumable staging for large editorial compositions — closed, M6
- [#40](https://github.com/Cdaprod/BlackBox-Companion/issues/40) Bound authority revalidation during JIT source promotion — closed, M6
- [#41](https://github.com/Cdaprod/BlackBox-Companion/issues/41) Add validated editorial MP4 export and short-dialogue measurement — closed, M6
- [#42](https://github.com/Cdaprod/BlackBox-Companion/issues/42) Qualify sampled short-dialogue source fidelity margins — closed, M6
- [#43](https://github.com/Cdaprod/BlackBox-Companion/issues/43) Implement bounded native JIT source chunk negotiation — closed, M6
- [#44](https://github.com/Cdaprod/BlackBox-Companion/issues/44) Restore hosted authentication and restrict offline preview — closed, M2
- [#50](https://github.com/Cdaprod/BlackBox-Companion/issues/50) Evolve Media Library Curated into reference-based Albums and Bookmarks — open, M11
- [#52](https://github.com/Cdaprod/BlackBox-Companion/issues/52) VIS: Cumulative media workspace — five-tab visual implementation and acceptance — open, M7
- [#53](https://github.com/Cdaprod/BlackBox-Companion/issues/53) VIS: Home — creative intent and resume — open, M7
- [#54](https://github.com/Cdaprod/BlackBox-Companion/issues/54) VIS: Assets — authoritative spatial catalog — open, M7
- [#55](https://github.com/Cdaprod/BlackBox-Companion/issues/55) VIS: Library — curated reference presentation — open, M7
- [#56](https://github.com/Cdaprod/BlackBox-Companion/issues/56) VIS: Projects — Review and Composition — open, M7
- [#57](https://github.com/Cdaprod/BlackBox-Companion/issues/57) VIS: Portfolio — VIS-10 publication workspace — open, M7
- [#58](https://github.com/Cdaprod/BlackBox-Companion/issues/58) VIS: Shared player — spatial continuity and editorial handoffs — open, M7
- [#59](https://github.com/Cdaprod/BlackBox-Companion/issues/59) VIS: Visual qualification — protected baselines and animated review — open, M7
- [#60](https://github.com/Cdaprod/BlackBox-Companion/issues/60) Architecture: Consolidate and qualify content-addressed compositions and revision persistence — open
- [#61](https://github.com/Cdaprod/BlackBox-Companion/issues/61) DOC — Related Recordings: Library-Wide Temporal Discovery and Recording Session Reconstruction — open, M5
- [#63](https://github.com/Cdaprod/BlackBox-Companion/issues/63) QOE — Continuous playback quality engineering and production qualification — open, M12
- [#64](https://github.com/Cdaprod/BlackBox-Companion/issues/64) RES-01 / QoS — Optional 1 TB SSD tiered storage and out-of-core resource management — open, M13

## Pull requests

- [#1](https://github.com/Cdaprod/BlackBox-Companion/pull/1) feat: BlackBox Companion v0.2.0 account sign-in and FTPS verification — merged; head 0085d4549161, base main
- [#2](https://github.com/Cdaprod/BlackBox-Companion/pull/2) Native Intelligence Studio — isolated Swift visualization track — merged; head ef2754eb22ff, base main
- [#3](https://github.com/Cdaprod/BlackBox-Companion/pull/3) Product-first README and real-owner-media showcase pipeline — open (draft); head 0cde8c91cb7e, base main
- [#11](https://github.com/Cdaprod/BlackBox-Companion/pull/11) Spatial multimodal asset explorer — bounded sampled review and evidence presentation — merged; head 1b98875803f9, base main
- [#12](https://github.com/Cdaprod/BlackBox-Companion/pull/12) Refine spatial media presentation and composition editing — merged (draft); head 1567d4ca628c, base main
- [#13](https://github.com/Cdaprod/BlackBox-Companion/pull/13) Make the composition timeline the direct editing surface — open (draft); head 01dae0c7f7f3, base frontend/spatial-architecture-refinement
- [#14](https://github.com/Cdaprod/BlackBox-Companion/pull/14) Reuse native HTTP session for JIT source transfer chunks — merged; head b9d0eb9c5f67, base main
- [#51](https://github.com/Cdaprod/BlackBox-Companion/pull/51) UX: migrate BlackBox Companion toward a visual-first media viewer — open (draft); head ef60f9b0f44f, base main
- [#62](https://github.com/Cdaprod/BlackBox-Companion/pull/62) Repair recording discovery across UTC year boundaries — open (draft); head 4ea20b96d4bb, base frontend/media-first-product-migration

## Handoff continuation boundary

The Handoff project registration observes the canonical main checkout, not
the review worktree. At this review main was at 347d88d with an unrelated
untracked test; the review candidate was 77205aa. Two outstanding objectives
were stale at generation 3, with completed scoped workers and no current
acceptance evidence or unfinished native jobs. Their scopes concern
AUD/DISC/EDIT; do not replan or accept them against a different checkout.

The service reports a workforce generation and prior native jobs, so it is
more than a checkpoint store. Its observed project execution policy lists
no configured named checks, and the registered checkout is dirty. The
existing scheduler can advance approved, guarded check DAGs; it does not
supply independent engineering reasoning or authorize a different checkout.
Persistent execution for this review branch requires the operator to
register/authorize that exact checkout and configure reviewed named checks
under the local policy. Do not treat runtime-update authorization as
engineering execution authorization. Preserve main's unrelated work.

### Continuation evidence

A render-local picture sample cache completed the 256-source synthetic
qualification in 198.7 s; the prior renderer exceeded the 300 s bound. See
RES-01 and its benchmark for the single-run limitations and unique-sample
comparison. The cache is not deployed. The remaining persistent execution
boundary is the registered dirty main checkout and lack of configured named
checks for this project; Handoff reports automatic dispatch disabled.


### Product delivery and backend gate · 2026-12-30

PR #66 records the live retrieval ledger and corrects late receipt and preview
byte accounting. The review integration also fixes cached reads when the
native agent is offline, while rechecking current catalog identity and owner
authorization. The shared proxy cache now evicts unpinned entries by measured
encoding cost per byte, with LRU tie breaks and bounded idle expiry. Active
readers remain pinned. No quota, original or production runtime was changed.

The acquisition/MCP regression ran 83 tests, including offline cached reads
and revocation. Three standard-library cache checks passed. A synthetic
300-request skewed workload compared an LRU reference model (300 misses,
10,200 modeled cost units) with the actual candidate cache (201 misses,
300 modeled units). These are modeled regeneration costs, not measured
production latency or FFmpeg savings. Live PhotoKit, cloud accounting and
device playback still require controlled qualification.

For review delivery, backend checks and the workspace browser gates are
sufficient to proceed with product work. Production activation remains
separate. QOE #63 retains playback qualification, QOS/RES #64 retains resource
qualification, and PERF #15 remains open. Continue #52–59 workspace acceptance
and #29 cross-platform parity; do not close them on fixture results.

## PMR-01 — Persistent Media Representations (primary)

Production baseline: `388b68a`, matching bridge, dashboard and signed agent.
The activation receipt is `.runtime/deployment/commission-388b68a.json`;
physical iOS playback remains unverified. The existing Proxy 2 cache stores
revision/profile/encoder keyed derivatives across restarts, bounded to 64 MiB
and 24 hours. It is not a permanent media library.

The PMR candidate extends authorized indexing-time materialization to the first
20 seconds of longer videos. The native worker exports only that window from
the already acquired source; the bridge rechecks the active grant and revision
before publishing. Playback can reuse the prefix or derive a contained interval
without reacquiring the original. Later intervals and expired or evicted
representations still follow the existing acquisition policy. No historical
backfill or retention increase is authorized by this increment.

Qualification: `tests/test_pmr_prefix.py` covers long-source publication,
restart, contained playback, budget preservation and revocation. Existing
indexed-proxy and browser tests remain required. Native compilation and tests
are supplementary; real PhotoKit, iOS and long-term retention qualification
remain open. A policy for retention beyond 24 hours requires a separate
review of privacy, capacity and rollback before any cutover.

Handoff's deterministic objective admission requires an explicit local Docker
project policy; the attempted admission was refused. Keep this objective in
the checkpoint until that policy is available. Do not infer acceptance from
the baseline checks or change execution permissions to bypass admission.
