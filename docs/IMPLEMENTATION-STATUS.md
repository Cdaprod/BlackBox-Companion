# Companion — current execution authority

## Objective

Complete Intelligent Media Production as defined in RELEASE-ACCEPTANCE.md. Work directly on main, preserve working functionality and push coherent verified increments. Keep a work session below 30 minutes and push completed increments at least every ten minutes.

## Reconciled baseline

Base commit: 929edae. Current milestone: perception-only native frame indexing (see git log for its commit). Native Photos discovery, persistent catalog, text/Qdrant retrieval, privacy, virtual selections and immutable edit plans are implemented. The last bridge suite passed 64 tests. Actual local image/text encoding works with pinned EmbeddingGemma 2 through CPU and MPS; it is an isolated experiment, not yet a production index. Historical counts/measurements live in MEDIA-INTELLIGENCE.md and must not be treated as current runtime measurements.

## Active task

Connect the existing native video-frame job pathway to authenticated local direct encoding, durable vector records and explicit visual retrieval without Qwen narration. Use bounded three-frame commissioning before larger adaptive windows. Preserve existing search defaults.

## Ordered remaining work

1. Complete actual Photos → direct vectors → visual query commissioning, including privacy/revision/reuse checks. Add still-image ingress and resumable indexing afterward.
2. Add temporal structure and provisional quality evidence; persist useful continuous selections.
3. Generate incremental opportunities for BlackBox and personal profiles from available evidence.
4. Integrate actual suggestions, previews, metadata and versions into the workspace.
5. Implement configured-storage rendering with approval, validation, derivative registration, indexing and downloads.
6. Demonstrate both release workflows and operational acceptance.

## Acceptance status

Neither complete release demonstration has passed. No original-quality stock deliverable, captioned personal composition or rendered derivative has been demonstrated. Rendering requires explicit operator approval. Original-quality Photos access and browser playback remain capabilities to validate, not assumptions.

## Evidence and blockers

Encoder fixture warm image timings: CPU ~2.6 s, MPS ~710 ms. MPS queries varied 48–542 ms; existing fast text search remains the default. New direct encoding must not claim sub-300 ms retrieval until measured. Native ad-hoc rebuilds can require renewed Photos permission; avoid unnecessary rebuilds. No currently identified blocker prevents implementing the backend direct-frame path.

## Exact next execution step

Next: add source-side still-image sampling with network access disabled by default; persist and retrieve direct image embeddings. Then extend bounded video windows and quality evidence. Keep both existing text search and the experimental direct-frame search available.

## Latest actual runtime evidence

A real Photos clip produced three direct visual vectors at 1.2667/4.6/7.7333 seconds in 3896.97 ms encoding+transport. Qwen was not invoked. Repeating the request reused its completed key. Direct-only vector retrieval for a matching activity query returned three frames with cosine scores 0.794–0.820; an unrelated query scored lower (0.555–0.583). Only one asset was indexed, so this does not establish ranking accuracy/recall. Measured request times were 1523 ms and 110 ms; direct search has not met the 300 ms p95 acceptance budget. The fast existing search remains the default. The new service is authenticated, local-only, serial, bounds requests to three JPEG frames/4.1 MB and persists no media. It runs from the private virtual environment; automatic service restart installation remains outstanding.

Direct frame vectors are durable in SQLite and reconciled to their own Qdrant space. Source revision, cancellation and agent revocation are checked before commit. Read-scope retrieval excludes the private commissioning asset. Sparse frame evidence is not a scene boundary, video-native temporal embedding, quality clearance or submission-ready candidate. Whole-library direct indexing remains incomplete.
