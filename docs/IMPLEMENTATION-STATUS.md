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

## Still-image continuation checkpoint

The native v4 build is installed and compiles without the callback Sendable warning. It requests a maximum-768-pixel local Photos image representation with network retrieval disabled, a 20-second request timeout and single-completion protection. The existing scoped job path now supports a source-pinned one-frame image job at timestamp zero. Isolated regression coverage passes 66 tests, including image indexing/retrieval and the existing direct-video path. Actual Photos still-image commissioning awaits the operator reopening the app and renewing the macOS grant if required by its changed ad-hoc signing hash. This is not yet a verified whole-library perceptual scheduler.

Exact next action: once the native agent returns, choose one actual available still image, request `/api/assets/{id}/perceive`, inspect completion and query its visual space. If the local representation is unavailable, record that source limitation and try another local image; do not enable original/network downloads as fallback. Then implement bounded resumable perception scheduling before temporal quality/planning. The authenticated encoder process currently runs from `.blackbox/perception-venv/bin/python agents/perception/service.py --config .blackbox/perception-service.json`; automatic service restart remains outstanding. Secrets and model caches are excluded from git.


## Native library browser follow-up (source patch; commissioning pending)

The original diagnostic picker was hard-limited to 100 videos. The existing SwiftUI app now exposes uncapped PhotoKit video/image fetch results in 50-reference pages, with date ordering, filename, capture time, duration, dimensions, local-only thumbnails, selected video preview, diagnostic reports and explicit context refresh. The read-only bounded agent inspection route returns current-revision catalog state and only model-generated descriptions/keywords from jobs owned by the authenticated source agent; it never returns operator notes, cross-agent analyses, vector values or publication capabilities. An agent/revision/revocation regression test accompanies the route. Native package/product and signing scripts are unchanged. Mac compilation, bridge regression execution, and installed-app commissioning are not verified by this remote source edit. Reconcile with local uncommitted work before rebuilding; do not reset or force-push. Return to still-image commissioning and resumable indexing after verifying this bounded UI improvement.

## Reconciled native browser and still-image commissioning

Reconciled upstream dac0654 while preserving local resumable-perception queue work; retained both sides of an independent test conflict. The consolidated native application is authorized: live UI showed Photos discovery advancing and current-revision Companion context loading after the backend was updated. The previous context 404/discovery 422 were deployed backend/source mismatches, not a new Photos authorization failure. No further native rebuild was needed for commissioning.

An actual Photos still image completed direct perception at timestamp zero in 2276.81 ms encoding/transport; its result records Qwen bypass, source revision, pinned encoder space and zero persistent media bytes. This verifies local image execution, not retrieval relevance across the library. The local encoder was restarted after being unavailable. Regression suite: 69 passed.

Minimal capture_kind metadata supports camera/screenshot/screen_recording/unknown and retains Apple raw subtype flags as classification evidence. Unflagged Apple media stays unknown, not asserted camera footage. Default scheduling defers screenshots and screen recordings, prioritizes positively classified camera media, and admits explicitly unknown references. Historical records lacking any classification field await the metadata reconciliation pass; this avoids expensive processing of legacy screenshots before their subtype evidence arrives. Full-library discovery remains resumable and existing identities/vectors are retained.

Next: complete bounded perceptual queue commissioning with the restored encoder and verify text-to-image results/reuse. Keep deeper Qwen reasoning an explicit mode, then proceed to temporal quality and useful intervals. No new providers, dashboards or distributed infrastructure are in scope.

Bounded live queue verification succeeded for the commissioned unknown-classified image: perception progress reached indexed, repeated requests reused the completed key with Qwen bypassed, and direct-only visual search returned the actual image with no degradation. The previous scheduler policy was restored afterward. The measured visual search request took 2120.42 ms, so it does not meet the 300 ms p95 target; the existing text search remains the default. Latest isolated suite: 69 passed. Next critical-path work: temporal quality evidence and useful intervals, while closing the remaining whole-library scheduling and local encoder process-recovery limitations.

## Temporal preview evidence and interval milestone

Added deterministic preview-frame measurements (edge variance, dark/bright clipping fractions, histogram-change cues) at actual source timestamps, persisted separately from semantic inference. Quality-only jobs invoke neither Qwen nor an embedding model; they reuse scoped native sampling, source revision checks, cancellation and immutable analysis identities. Explicit quality windows are bounded to 20 seconds and preserve absolute timestamps. Three samples do not prove continuity, focus, stability or original-quality eligibility; those remain unknown.

A real authorized Photos recording completed quality-only assessment at 1.2667, 4.6 and 7.7333 seconds. Measured edge variance ranged 830.78–1724.47 and dark clipping remained below 0.21%, with zero measured bright clipping. The provisional policy generated a persistent virtual selection spanning 1.2667–7.7333 seconds. This is a review opportunity, not a certified continuous stock clip. Qwen was bypassed and no media files were written. Existing vectors remain unchanged.

Assets now exposes saved interval suggestions and their review blockers, edit-plan creation and a native source-preview request. The compiled consolidated native update supports pinned start/end playback and job-provided sampling positions. Its playback path still requires live commissioning after installation; browser streaming is not claimed. Backend regression suite: 72 passed; JavaScript syntax and Swift compilation passed.

Next: install the consolidated native update once, verify Photos authorization, play the actual suggested interval and confirm native preview acknowledgement. Then proceed with denser continuity/stability evidence and stock/personal planning, without treating sparse preview samples as final submission validation. Direct visual retrieval stays experimental; its recorded 2.1-second measurement is not an optimization workstream.

## Live interval playback verification

The operator restored Photos access for the consolidated native build. The generated source preview requested 1.2667–7.7333 seconds, received a ready acknowledgement from the scoped native agent and was observed paused at 7.7236 seconds in AVPlayer's timeline (within one frame of the requested out-point). Metadata discovery continued independently and was observed at 22,500 / 65,737 references. Playback is on the native Mac surface, not browser streaming.

A browser verification failure was traced to Caddy retaining a stale truncated file bind mount after Git reconciliation. Recreating the existing Caddy container remounted the current HTML; the host and served-file hashes now match. Authentication endpoints returned 200 with a valid operator cookie throughout diagnosis. This was a deployment file-mount issue, not justification to weaken authentication.

Full private MCP now exposes bounded interval assessment, interval suggestions and native preview requests using the same runtime as the API. General read MCP does not acquire these operator playback/write capabilities. No further native build is required for these backend tool additions.

Final verification for this increment: 72 regression tests passed after private MCP registration; trusted HTTPS browser checks passed with 59 submitted records, responsive 320/390/1440 layouts, working search/selection/edit-plan controls and no JavaScript errors. Quality, native source preview and exact interval bounds were commissioned on actual authorized footage. Native discovery remained active, with no source media changes or rendered deliverables. The release remains incomplete: denser continuity/stability evidence, destination-aware metadata/planning, compositions and approved rendering/downloads are still required.
