# Companion media intelligence: capability audit and execution plan

This inventory describes implemented behavior, rather than treating a named tool, an interface or a successful compile as live support. The baseline is commit b5919db. Native Photos/cloud commissioning is still incomplete. Forty Python regressions passed at that baseline; the native package built on macOS. Existing 59-record BlackBox inventory and its browser session are retained.

## Dependency boundaries

| Domain | Owns | Depends on | Must not depend on |
|---|---|---|---|
| Media Core | canonical references, source and representation capabilities, bounded access, technical facts, provider lifecycle | platform/provider adapters | BlackBox requirements, curation preferences |
| Media Intelligence | versioned observations, hierarchical intervals, evidence, coverage, model identities, fingerprints, retrieval | Core contracts; inference interfaces | destination-specific acceptance or legal clearance |
| Media Curation | shoots, collections, candidates, virtual subclips, edit decisions, comparisons, preferences | Core references; Intelligence observations | original file ingestion; provider secrets |
| BlackBox Destination | versioned requirements, taxonomy mapping, metadata revisions, releases, batches, preflight, approval, submission lifecycle | Curation and Intelligence records; verified destination resources | speculative model conclusions as confirmed rights or policy |

Existing modules remain in `bridge`; move behavior through small interfaces as it matures rather than replacing the deployed application. `agents/apple/AppleMediaCore` remains reusable separately from the diagnostic GUI. Importable Python domain modules must avoid web framework or destination imports unless they own those adapters.

## Current capability inventory

| Capability | Existing implementation | Evidence / gap |
|---|---|---|
| BlackBox account and portfolio | `portal.py`, `inventory.py`, operator auth, Caddy, MCP | Live 59 unique submissions, thumbnails, extended metadata, account totals verified previously. No source-media identity reconciliation yet. |
| Persistent private browser | Chromium profile, noVNC, operator session | Verified restarts and protected WebSocket path; never reset for this project. |
| Local/NAS references | `assets.py`, configured read-only source roots | Unit tests cover path/symlink boundaries, revision changes, disconnected catalog. NAS requires host mount and commissioning. |
| Range playback | bounded 64 KiB iterator, two stream slots | Exact/suffix/invalid ranges tested. Cookies protect URLs. Browser buffers transient playback data. No native AVPlayerItem-to-web bridge. |
| Provider capabilities | source availability plus per-representation records | Initial selection helper supports operation-specific preferences. Not a complete distributed resolver. |
| iCloud web | opt-in `apple_representations.py` | Injected session; small/medium URL lookup and one-byte Range check tested with simulated responses. No authentication lifecycle or live PyiCloud invocation. |
| macOS Photos | shared Swift core and diagnostic | Built/launched. Correct usage-description key. Photos access and local/cloud/repeat reports still pending. |
| iOS Photos | cross-platform core declaration | No iOS app, signing/distribution or simulator/device verification. Background server is not assumed. |
| Apple identities | PHCloudIdentifier lookup in probe | Not yet reconciled into canonical registry; mapping may fail. Modification date is an observation, not cryptographic content identity. |
| Apple incremental sync | no operational adapter yet | PHPersistentChangeToken integration pending; do not claim full scans are incremental. |
| Local temporal analysis | four windows, two chronological frames/window, local Ollama | FFmpeg extraction/output cap tested on generated 4K media. Real subject/action accuracy and long-file RSS/source bytes not measured. |
| L0–L3 hierarchy | fixed-window records only | No detected scene/shot hierarchy or action-boundary inference yet. |
| Observations | JSON in SQLite analysis records | Model digest, revision, prompt/config key, frame times; needs typed epistemic state, coverage, evidence and representation provenance. |
| Idempotency | SQLite atomic claims + result reuse | Ten concurrent calls coalesce. Native jobs/leases, crash recovery, cancellation and cross-worker coordination still need implementation. |
| Semantic search / similarity | filename and observation substring search | No embeddings, perceptual matching, exact source hash reconciliation, transformed duplicate or semantic ranking. Never label current search vector search. |
| Virtual grouping | media_selections stores IDs | Not yet distinct shoot/collection/candidate/batch/project/submission domain entities. |
| Metadata | local vision drafts, persisted revisions, generic CSV/XML; official-template mapping in browser | No validated BlackBox template/taxonomy or destination preflight. XML is Companion-only. |
| FTPS | authenticated bridge, spooling upload pipeline | Existing browser-upload path persists originals temporarily. Keep it separate: it is not the new strict reference-only publication path. No verified real publication in this work. |
| Releases/editorial | suggested rights-review flag only | No signed release store, template provisioning/signatures, official method validation or confirmed clearance. |
| Publishing | existing upload controls | No complete idempotent destination submission workflow or operator-approval gate for portal submission. No real submission authorized. |

## Domain contracts

All records have a stable ID, schema version and created/updated observation times. References remain valid when sources disconnect. URLs/cookies/keys are resolved privately, never embedded in public or MCP records.

- Asset: canonical ID, provider identities scoped by account/library, revision observations, locations, representations, technical facts. A representation has its own revision, type, capabilities, observed availability and evidence. A thumbnail must not establish original-quality technical compliance.
- Analysis identity: canonical asset ID + content revision + representation kind/revision + model digest + prompt/analysis version + normalized sampling/processing configuration. Unknown revisions cannot be silently treated as immutable content.
- Observation: asset/analysis identity, interval, hierarchy level, predicate/value, epistemic state (`observed`, `inferred`, `operator_confirmed`), confidence provenance, supporting evidence IDs, representation provenance and coverage. Model assertions never become operator-confirmed by aggregation.
- Shoot: actual capture context, verified dates/locations, subject/property identities and release references. Sensitive subject data is separate from ordinary media APIs.
- Collection: virtual ordered asset/candidate references. No copies of originals.
- Candidate: source asset/revision, in/out, supporting observations and proposed edits. Candidate edits are instructions, not a claim that a rendered output exists.
- Edit decision: typed operation, parameters, source interval, destination-independent rationale and proposed/approved/applied state. Rendering is a publication-time concern.
- Batch: destination grouping with named shared defaults, per-candidate overrides, inheritance preview and policy version. Distinct from shoot and collaborator project.
- Collaborative project: agreed participants/roles/allocations and agreement evidence. Model output cannot create an agreement.
- Release: versioned official template reference, integrity hash, restricted document storage, subjects/properties, signature method, supporting documents, validation and explicit operator clearance. General APIs expose obligation/status/document IDs, not personal fields or signatures.
- Submission: candidate/batch/destination/policy IDs, idempotency identity, lifecycle, evidence, transfer events, operator approval, remote identifiers and reconciliation history.

## Destination policy specification

A policy is immutable once published: ID, version, source captures (URL/title/content hash/observed time/access scope), verification state, rules and unresolved requirements. Each rule records the input fact/representation quality required, condition, severity, source/evidence and whether it is exhaustive. Personal preferences use a separate version/namespace. Revalidation consumes stored facts and observations; it does not require new inference unless evidence is insufficient or the relevant analysis identity changed.

Readiness results are `passed`, `failed`, `unknown`, `review_required`, `remediation_available`, or `not_applicable`. A missing rule, missing fact or lower-quality-only representation is never a pass. Proposed fixes do not erase a failure until their actual outputs are verified. Final rights clearance requires signed documentation and operator confirmation. Final submission requires fresh explicit approval of a concrete batch.

Authoritative resource inventory to reconcile:

| Resource | Current verification |
|---|---|
| Public FAQ | Official https://www.blackbox.global/faq lists progressive 4096×2160, 4096×2304, 3840×2160, 1920×1080, 1280×720 formats. Public list does not establish all account-specific formats. |
| Public terms | Official https://www.blackbox.global/terms-of-service is discoverable; document capture/review pending. No automatic acceptance. |
| Success Guide / member FAQ | Prior portal workspace displayed a guide link; authenticated current resource capture required. |
| Codec/container/fps/duration/filesize/audio | Capture current authenticated guide; unresolved until verified. Existing schema defaults or third-party articles are not destination requirements. |
| Categories and IDs | Submitted detail forms contain selected labels/values; full current category taxonomy still requires capture. |
| CSV/XLS | Historical May 10 2024 workbook inspected from Cdaprod/stock-video-metadata, blob 7b269a336fcdb746f3abcc72dfe2080623e512d7. Machine-readable capture: bridge/policies/blackbox-template-2024-05-10.json. Current portal compatibility remains unverified. |
| Editorial / commercial | Authenticated guidelines and contextual requirements pending. |
| Model/minor/property releases and signing methods | Current official documents and accepted supporting evidence/signature rules pending. |
| Named batches/inheritance/collaborators | Read-only investigation of current portal semantics required; do not infer from shared field names. |
| Account limits/rejections | Current account observations pending. Never seed unknown values from generic limits. |

## Incremental execution sequence and acceptance gates

1. **Apple commissioning.** Owner grants Photos permission. Preserve three structured reports: known-local baseline, suspected-cloud test, same-cloud repeat. Capture resource-prefix and player availability separately, requested/actual frame times, dimensions, errors, playback-log bytes/startup/drops, process RSS/block deltas. Mark provider service I/O and complete-original residency unverified unless independently measured. Add native job dispatch only with scoped authentication, leases, cancellation and bounded frame validation.
2. **Temporal understanding.** Source-side probe/scene detection/quality measurements plus ordered multimodal inference. Validate scene/action coverage and descriptions against representative clips, including ambiguous motion and unsupported decoding. Persist L0–L3 typed observations; avoid presenting fixed windows as detected actions.
3. **Evidence persistence.** Enforce representation-aware identity, atomic jobs, immutable observation versions, partial/error states, stale-result isolation, repeat/concurrency/restart tests. Search remains available offline.
4. **Retrieval/selects/similarity.** Real embedding model/version, dimension-consistent query space, perceptual fingerprints, overlap calculations and explainable comparisons. Unknown identity/quality stays unknown. Preserve evidence intervals and original revision for virtual clips.
5. **Authoritative policies.** Capture authenticated documents and category/template resources without changing account state. Store verification dates/content hashes; unresolved requirements block final readiness.
6. **Preflight.** Evaluate technical facts at original/output quality; distinguish provisional preview-based findings and operator-confirmed shoot context. Keep destination requirements and personal preferences independently versioned.
7. **Batches/releases.** Inheritance preview/override, role/allocations agreement checks, restricted signed documents with integrity/audit trails and actual accepted templates. No synthetic signatures or inferred final clearance.
8. **Publication.** Explicit operator approval of concrete batch; original resolution, streaming where compatible, refuse unsupported no-staging operations, transactional lifecycle/retries and real portal reconciliation. Preserve existing FTPS separately until this path is commissioned.
9. **Full web/MCP acceptance.** Existing remote source → factual timestamped understanding → useful virtual selects → comparison to portfolio → applicable documented releases → validated metadata/taxonomy → valid named batch → prepared publication approval. Native playback and browser/MCP playback require separate proof. No milestone is complete on protocol tests alone.

## Instrumentation and commissioning limits

Measure first-frame latency separately from playback startup and inference duration. Separate encoded JPEG bytes from source reads; process high-water RSS from total Apple/Ollama service memory; application media writes from provider caching. Report unavailable counters as null with a reason. Use isolated small and large media, slow/disconnected sources, duplicate and simultaneous requests, changed revisions/models/configs and interrupted workers. Acceptance requires measured memory independent of original size, no application-owned persistent originals/frames, and actual model accuracy review. Those measurements have not yet been established for live iCloud media.

## Historical workbook findings

The supplied repository workbook contains 15 headers, populated examples and 20 category labels. Description header specifies 15–200 characters and at least five words; keywords specify 8–49 unique comma-separated terms. An example instruction suggests 100 characters for optional title. The extra O1 filename column, example category absent from its dropdown, external CategoryList named range and incomplete countries1 range are preserved as discrepancies. None establishes current category IDs or current portal import compatibility. Original workbook retained privately under `.blackbox` without modification; the committed schema excludes populated footage rows.

## Implemented audit increment

The initial contracts now exist in `bridge/media_intelligence.py` and `bridge/blackbox_destination.py`. Local analysis uses the new representation-aware identity and atomically records typed inferred interval observations with successful job completion. `inspect_segment` reads that evidence. Policy/category API and full private MCP reads are implemented; historical categories have null portal IDs and current taxonomy stays unverified. Separate-tab contributor link discovery is implemented, without accepting documents or modifying account state. This increment passes 45 Python regressions. It does not implement the later curation/release/publication milestones or establish live cloud-only support.

## Current published guide observations

The authenticated workspace guide link resolved through bit.ly to the official BlackBox Notion publication. Sections 1.5, 2, 5, 6 and 7 were read in the rendered guide. Structured guide facts now include landscape/portrait resolutions, codec/container combinations and excluded ProRes profiles, audio-stream exclusion, filename length, frame-rate labels, duration guidance, metadata/batch semantics, release form date and accepted-signature guidance. The byte basis of GB limits, crop-count inconsistencies, bitrate context and the FAQ/guide 720p discrepancy remain unresolved. Current portal template downloads, exact category IDs, release templates and account-specific limits are still not verified. No full copyrighted guide text is committed.


## Native operational pipeline increment

The native Swift build compiles and installs at the stable Application Support path. The successful pre-integration report was independently read from the running app: three 640×360 frames, 1.414 s sampling, 98,861,056-byte process high-water RSS, 455,310 playback-log bytes, original-resource error 3164 before and after. These measurements do not establish total provider transfers or caching. The error is now interpreted through `PHPhotosError.Code.networkAccessRequired`, and unavailable playback counters become null.

`bridge/native_agents.py` implements source-scoped revocable agent tokens (only hashes stored server-side), canonical cloud/node identities independent of filenames, outbound discovery/polling, atomic leases and chronological bounded JPEG validation. Discovery currently covers the 100 most recent accessible videos, not incremental Photos history. The native app executes jobs and uses a separate player item for interactive playback. No native HTTP listener is introduced. Loopback HTTP is allowed only on the host; other agent connections require validated HTTPS and redirects are refused.

The analysis identity includes source revision observations, fast representation, model digest, analysis version and sampling settings. Completed results are reused and concurrent requests coalesce. SQLite stores inferred L0/L3 observations and parent relationships, without fabricating L1 scenes or L2 action boundaries from three frames. Source changes hide stale embeddings while preserving historical observations. Local `all-minilm:22m` text embeddings use explicit model/digest/dimensions/modality/normalization spaces and exact cosine ranking (capacity capped at 10,000 observations). Visual embeddings and adaptive hierarchy remain pending. Virtual clips validate source revision and bounds and do not approve production.

The regression baseline passed 49 tests. FastAPI is pinned to 0.128.0 after a newly resolved FastAPI/OpenTelemetry combination broke request handling during regression. The native Mac Ollama runtime reports qwen3.5:9b with vision support and an MLX runner. Docker retains qwen3-vl:2b-instruct plus all-minilm:22m. Model capability reports alone do not prove accuracy.

The operational pipeline has been deployed, but live Photos-to-Ollama commissioning is pending: the Mac locked before the updated native agent could be restarted. No successful live inference is claimed at this checkpoint.

### Agent operations and recovery

An authenticated operator can POST `/api/media/agents/pair` with a name, receive the scoped credential once, and place `{url, token, agent_id}` in `~/Library/Application Support/BlackBoxCompanion/apple-agent.json` with mode 0600. The current host was paired automatically without exposing its token. Launch the installed Companion Photos Probe and grant Photos access if macOS requests it. An authorized library is registered at launch; keep the app running while using Assets → Analyze. The app remains the current execution host; a standalone/background service and iOS runtime are not yet commissioned.

Agent status: authenticated GET `/api/media/agents`. Revoke: authenticated DELETE `/api/media/agents/{agent_id}`. Cancel analysis: POST `/api/assets/analysis/{key}/cancel`. Revocation prevents subsequent agent requests and final result commits. Tokens never authorize inventory, noVNC, operator login or pairing. After backend restart, interrupted inference can be requested again; expired sampling leases can be reclaimed. Completed observations remain searchable when the source goes offline.

The private ChatGPT read endpoint exposes catalog/segment/analysis reads, with no agent setup, frames, credentials or original media payloads. Analysis initiation is available only on the full private MCP/API. Existing installed ChatGPT tool catalogs may need refreshing before new read tools appear.


### Local vision runtime profiles

Photos analysis accepts an explicit `profile=container` (baseline) or `profile=host` on POST `/api/assets/{asset_id}/analyze`; full private MCP `analyze_video` accepts the same profile. The host profile uses the already installed native qwen3.5:9b, whose `/api/show` reports vision/completion/tools/thinking and MLX. It connects through the private Docker-to-host address, without publishing another listener or copying weights. `NATIVE_OLLAMA_URL` and `NATIVE_OLLAMA_MODEL` are administrator configuration, never arbitrary tool arguments. Text embeddings continue using the containerized local encoder. Different vision model digests produce different analysis identities; the result records the selected runtime profile.

The native build currently uses ad-hoc signing; no valid code-signing identity is installed. Rebuilding changes its hash and macOS can require renewed Photos approval even when the old Full Access switch remains on. Do not bypass or modify TCC records. A stable properly provisioned signing identity is required to make upgrades preserve this authorization reliably. During commissioning, finish the native build before the operator grants access.

The complete isolated regression suite now passes 50 tests. A real browser check through Caddy verified the trusted certificate chain, unauthenticated access denial, authorized portfolio requests returning 59 records, private agent authentication, and no viewport overflow at 320, 390 and 1440 pixels. Live Photos inference is still pending renewed macOS authorization; these checks do not substitute for it.

## Live native commissioning results

The rebuilt native app was authorized, connected with its scoped credential and registered 100 canonical video references. Both actual vision runtimes completed inference on the same short Photos recording. The three evidence hashes match the original successful probe, establishing that actual sampled JPEG content, rather than hashes alone or fixtures, reached inference.

| Case | Original dimensions | Duration | Native sampling | Vision inference | JPEG payload |
|---|---|---:|---:|---:|---:|
| Short baseline, Docker Qwen3-VL 2B / CPU | 1920×1080 | 9.242 s | 0.531 s | 279.127 s | 128,406 bytes |
| Same short clip, native Qwen3.5 9B / MLX | 1920×1080 | 9.242 s | 1.630 s | 33.689 s | 128,406 bytes |
| Long recording, native 9B | 1920×1080 | 193.183 s | 5.182 s | 28.837 s | 123,120 bytes |
| Landscape 4K, native 9B | 3840×2160 | 19.468 s | 2.452 s | 22.196 s | 201,446 bytes |
| Portrait 4K, native 9B | 2160×3840 | 13.602 s | 2.262 s | 23.026 s | 163,611 bytes |

The native process reported a 132,857,856-byte high-water RSS for these runs, including interactive playback. This is not total model/provider memory or a controlled proof against every file size. The pipeline writes no original or frame files; source-byte totals, provider writes and physical original materialization remain unmeasured. Original-resource network requirements remained true before/after the short test. The other tests retain their individual availability results in the private database; no blanket cloud-only claim is made.

All five jobs completed and indexed their observations. Text vectors use all-minilm:22m, digest 1b226e2802dbb772b5fc32a58f103ca1804ef7501331012de126ab22f67475ef, 384 dimensions, text modality and L2 normalization. Five simultaneous requests for the same short analysis returned one active key. Authenticated read MCP search retrieved the actual recording and timestamped observations using a paraphrased activity query. The installed ChatGPT plugin still advertises its previous six-tool catalog; the server now exposes ten read tools. A plugin version refresh is therefore a separate remaining registration step.

Basic subjects and activity matched native playback during qualitative review. Person counts, continuity, clothing descriptions and inferred context are not certified accurate. Both model results remain inferred with unmeasured confidence; no invented accuracy percentage, identity verification or rights clearance is attached. Three samples do not establish continuous-shot integrity or brief-event coverage. L1/L2, adaptive sampling, visual embeddings and production remain subsequent milestones.

The live Caddy browser regression verified metadata browsing through all 100 references, natural-language semantic results, protected sessions, the original 59-item portfolio and responsive layouts. The isolated suite passes 51 tests, including cancellation preventing another transient batch while inference resources remain held. Signed Photos documents, original identifiers, frame bytes and personal screenshots are not committed as commissioning evidence.


## Hybrid retrieval runtime increment

`bridge/retrieval.py` defines replaceable vector backends: bounded-memory SQLite exact search for small installations and Qdrant HNSW for larger catalogs. SQLite persists float32 vectors, immutable knowledge and an idempotent reconciliation queue. Source-revision checks prevent stale hits; deletion and remote index reconstruction are recoverable. FTS5 updates use stable row IDs rather than scanning the entire index per changed record. Query results use reciprocal rank fusion, include underlying signals and last-known source availability, and never interpret scores as calibrated confidence.

The semantic deployment profile introduces a dedicated query encoder process, sharing existing model weights read-only. Document indexing and native vision are separate from this interactive service. The encoder is held resident, uses two CPU threads, and has bounded query deadlines. Model-scoped query caching and simultaneous-query coalescing avoid duplicate encoding. Service failures return explicitly degraded lexical results rather than claiming successful semantic retrieval. The original query availability issue was reproduced as encoder requests exceeding deadlines under CPU thread oversubscription; controlled thread settings reduced warm encoding to roughly 8–15 ms in the observed small requests. This does not establish cold-start or library-wide latency.

A first isolated 10,000-asset / 50,000-vector benchmark exposed substantial embedding degradation despite sub-300 ms response times, so it was rejected as an acceptance result. A second test is measuring successful hybrid retrieval during live source-side vision and synthetic vector upserts. Synthetic assets, vectors and SQLite files are isolated from the production inventory and Photos namespace. No large-library performance claim is made before that run completes.


## Resource, privacy and operator context increment

The isolated regression suite passes 58 tests. The current HTTPS dashboard passes authenticated browser checks at 320, 390 and 1440 pixels with no JavaScript errors, and the submitted inventory remains 59 records. Another live native Photos analysis completed with the structured-response contract in 25.23 seconds (0.77-second sampling, 128,406 transient JPEG bytes). This verifies execution, not quantitative semantic accuracy.

Search no longer counts pending index rows per request. Background reconciliation publishes a cached status snapshot; indexed row operations, bounded FTS candidates and SQLite WAL avoid repeated full-index bookkeeping. An isolated 10,000-asset / 50,000-vector run during real native inference and synthetic writes measured repeated-query p50/p95/p99 of 51.74/77.53/365.85 ms and unique-query 83.54/112.73/286.48 ms. All queries returned results; one of 60 repeated queries degraded after a vector timeout, while all 60 unique queries remained hybrid. The zero-degradation acceptance criterion is therefore still outstanding. These are in-process retrieval timings using production retrieval code, not end-to-end HTTP percentiles or relevance scores. The remote index reported 50,000 points, 47,744 indexed vectors and green status before testing. Actual remote upsert counters confirmed writes; synthetic vectors do not establish retrieval quality.

ResourcePolicy centralizes supported encoder threads, worker concurrency and vector batch limits. Actual request options, semaphores, frame ingress validation and Compose memory limits enforce their respective bounds. Cooperative reconciliation admits a smaller batch after a two-second maximum wait even under sustained searches. It does not preempt an executing batch or govern native model/GPU memory, rendering or all host processes. These limitations are explicit in status responses.

Operator confirmations retain typed facts separately from model observations, preserve correction/deletion history, and regenerate only affected text vectors. The durable context queue does not decode media or invoke vision. Model-proposed context requires operator review and cannot become an attestation automatically. Private is the default asset scope; explicitly shared personal and commercial-candidate references can enter the read MCP surface. Authoritative SQLite checks exclude private results even while remote vector payload updates are pending. API responses prohibit caching, and query caches contain model-scoped embeddings rather than asset results. Commercial candidacy never establishes licensing clearance or publication authorization.

Assets search now exposes timestamped matches, operator context and reference-only virtual selections. Native Photos browser streaming remains unverified; an AVPlayerItem is not represented as a reusable HTTP URL. Discovery is still limited to the initial 100 recent videos; whole-library discovery, images, adaptive L1/L2 analysis and procedural rendering remain subsequent work.

## Library discovery and production plan milestone

Native discovery now registers authorized images and videos in bounded 100-reference pages. A private identifier manifest and acknowledged cursor survive native restarts; server page replay is idempotent. Snapshot reconciliation periodically revisits metadata without loading media. Missing assets are retained, not automatically deleted. This is resumable snapshot reconciliation, not PhotoKit persistent-change-token synchronization. The diagnostic picker still shows 100 videos, while execution resolves any authorized job asset by identifier and checks its revision before and after sampling.

Live commissioning exceeded the initial library size: 65,717 canonical references, including 48,655 images, were registered at the latest observation. A subsequent snapshot reported 65,722 items with 18,100 processed at that observation. These are mutable provider counts, not semantic coverage. Images currently support metadata discovery only. The source manifest contains identifiers, not media; its size scales with reference count. Native model memory and provider caching remain separately unverified.

A durable opt-in global-video indexing queue stores its own progress, retries, pinned source revisions and analysis configuration separately from discovery. It admits at most two active/pending jobs, pauses admission on request, limits retries to three, and revalidates configuration when model identity changes. Existing deterministic analysis keys reuse completed results. The global Qwen queue remains paused in production: the next indexing priority is direct multimodal perception followed by selective generative reasoning.

Selections and immutable recipe revisions are distinct records. Recipe plans pin the selected source revision, use integer microsecond timeline units, retain parent revisions and content hashes, and reject stale updates. Output framing defaults to preserving source aspect. An aspect-changing crop requires explicit confirmation; contain/padding is available through the typed API. PhotoKit dimensions and orientation are indexed for filtering, with authoritative privacy checks applied during retrieval. These dimensions are provider metadata, not full original-stream technical verification.

The Assets interface exposes indexing controls, coverage, orientation filtering, saved selections and edit plans. Full private MCP exposes recipe creation and inspection; read MCP search supports orientation filtering while excluding private assets. A trusted HTTPS browser test completed search → selection → saved edit plan, preserved the 59 submitted portfolio entries, and found no JavaScript errors or overflow at 320/390/1440 pixels. The complete isolated suite passes 64 tests and the upgraded native app compiles and is installed. Rendering, compositions, captions, original-quality validation, derivative registration and automatic publication are not implemented by this milestone.

## Direct perception continuation

The next vertical integration is direct visual embedding before generative narration. Preserve the existing text index and introduce independently versioned, provenance-bearing media spaces. Candidate primary references checked: [Google EmbeddingGemma 2](https://huggingface.co/google/embeddinggemma-2) (model card declares Apache 2.0) and [Mistral multimodal embed](https://github.com/mistral/mistral-multimodal-embed) (official image/video/text retrieval release). Neither is installed, benchmarked or selected as a production default here. Exact weight revisions, runtime dependencies, model licenses and local memory/latency must be recorded during the experiment. Published vendor throughput is not a Companion benchmark.

Prioritize bounded transient frame integration and image/window retrieval, then evidence-backed temporal quality and an incremental opportunity planner. Personal multi-source compositions and BlackBox continuous-shot candidates must use separate production profiles over the same canonical registry. Suggestions must retain unknown quality/rights states until measured or confirmed. Rendering and submission require separate approval; existing recipe plans confer neither. Do not turn the entire library into a Qwen narration backlog while evaluating the perceptual indexing path.


## Direct-media encoder execution checkpoint

`agents/perception/embedding_provider.py` now implements an isolated resident EmbeddingGemma 2 image/query provider and a no-media-persistence commissioning command. Dependencies are pinned separately from the bridge. Model weights are pinned to `f9972ac22e696a105c482202646979e33e4b5a1e`, loaded without remote executable code, with the audio encoder disabled and float32 execution. Vector space identity records model revision, runtime versions, device, dimensions, normalization and query-prefix policy. Encoding is serialized, image inputs are bounded to 768 pixels, and non-finite or zero vectors are rejected. An image-record helper attaches canonical source revision, representation, pixel evidence hash and timing without inventing a semantic description.

Actual local execution on the existing six-second repository fixture produced finite normalized 256-dimensional image and text vectors. Three CPU image calls measured 3037.85, 2615.98 and 2603.56 ms; the first query measured 99.16 ms, with 2,528,591,872 bytes peak process RSS. MPS image calls measured 3210.29, 726.63 and 718.41 ms; the first MPS query measured 547.46 ms, with 2,951,856,128 bytes peak process RSS. The initial CPU load included first-time model acquisition and must not be compared directly with the cached MPS load. RSS is not total unified GPU/system memory. These are compatibility/latency measurements, not retrieval relevance or Photos throughput benchmarks. No fixture frame files or production vectors were persisted. Model weights are cached locally.

Reproduce with an isolated environment installed from `agents/perception/requirements.txt`, then run `python agents/perception/embedding_provider.py --sample-video tests/sample.mp4 --device cpu` (or `mps`). FFmpeg pipes one bounded fixture frame to the process. This command is a commissioning experiment, not a service or library indexing scheduler. Native buffer ingestion, timestamped video-window embeddings, Qdrant integration, privacy-authorized index writes and labelled relevance evaluation remain the next integration. The deployed text retrieval baseline and paused bulk Qwen policy remain active.

## Creator production profiles

`bridge/policies/creator-profiles-v1.json` is the versioned creative-preference registry for personal stories, BlackBox stock, Cdaprod YouTube long-form and Shorts, David Cannan Facebook Reels and Stories, and project showcases. Account URLs and preferences are initial operator-requested configuration, not verified analytics or platform requirements. The historical BlackBox template remains an independent destination schema. Source duration and proposed output duration are separate. Editorial discovery uses bounded current-revision evidence and literal topic matching, not a learned creative model. Public profiles require explicitly commercial-candidate source scope and retain rights/platform-review blockers. No profile grants rendering, network access or publication. Each candidate records the profile digest; the frontier revisits candidates when configuration changes.
