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
