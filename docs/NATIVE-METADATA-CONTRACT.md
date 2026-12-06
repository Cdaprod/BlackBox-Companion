# Native metadata authority and projection v1

## M01.1 scope

Read-only projection of metadata already present in authorized Photos discovery references. AssetDiscovery.swift currently emits local/cloud references, an observation revision derived from modificationDate/duration/dimensions, a composite display filename, media type, duration, pixel geometry and screen-media classification evidence. NativeAgents.discover stores these in native_assets and media_assets; Retrieval.upsert_metadata uses existing source revisions and metadata records. None of those paths changes in M01.1. No new native SDK symbols or collection of additional Photos metadata.

### Authority boundaries

| Layer | Authority | Existing implementation | Future use |
| --- | --- | --- | --- |
| Native | Apple Photos, reported through paired agent | AssetDiscovery, native_assets | Read-only capture and library metadata, approved field-level writeback later |
| Semantic | Companion observations and operator context | media_intelligence, retrieval, curation, semantic_tags | Proposals and search, distinct from Photos facts |
| Commercial | Destination-specific metadata and review | local_metadata, blackbox_destination | Stock draft titles, keywords, rights and publishing review |

No native field is populated from a semantic observation, commercial draft or guessed filename component. No privacy scope, rights status or approval changes. Native metadata is not copied to shared MCP, vector index, stock drafts or publication workflows. Existing catalog/search behavior is unchanged.

## Owner projection endpoint

GET /api/media/assets/{asset_id}/native-metadata?revision={expected_source_revision}

Uses existing owner authentication, one SQLite read transaction, private/no-store response. No database writes, source access or agent requests. Missing/non-Photos asset -> 404; revision mismatch or excessive reference coverage -> 409. At most 64 non-revoked agent references are examined per asset; excess fails rather than silently truncates. References must match the current registry revision and stored local locator; removed/revoked/stale/malformed references do not contribute. Registry authorization is not a live Photos permission or original-readability check. Local/cloud identifiers and agent IDs are not returned. Display filename is the existing provider-reported display label, not a verified original filename; it may contain personal information and is owner-only.

Native fields: display_filename, media_type, duration_seconds, pixel_width, pixel_height, capture_kind. Future typed slots (all not_collected in v1): original_filename, creation_date, modification_date, time_zone, caption, keywords, location, favorite, hidden, albums, camera_make, camera_model, lens, focal_length, aperture, codec, frame_rate, hdr, size_bytes. Capture kind unknown is not proof of a camera capture. Geometry and duration are reported metadata, not stream verification.

Each field has state, value, basis and reference_count:
- observed: all contributing references report one consistent valid value.
- partial: only some contributing references report a valid value; no conflict among known values.
- conflicting: more than one distinct valid value; value null; no arbitrary winner.
- unknown: no valid observation of a field in the existing projection.
- not_collected: outside current collection contract, value null, not a statement of provider support or actual emptiness.

No current authorized reference -> no_current_authorized_reference, no fingerprint, no stale native values. A report is a registered observation, not live inspection. metadata_observed_at is null because existing records do not store per-field observation times.

## Revision and fingerprint separation

source_revision remains the existing conservative Photos observation revision, not a content digest. Do not change recipes, selections, analysis invalidation or discovery token semantics. PhotoKit modificationDate may also change for metadata edits; splitting actual content identity from metadata identity is a later evidence-based design problem.

metadata_fingerprint hashes canonical JSON of schema version and projected field values/states/basis, independent of source revision, identity, reference counts and observation time. It is not a provider revision, original checksum, mutation compare-and-swap token or complete metadata history. Different hidden conflict values may yield the same projected conflict state/fingerprint; resolve conflicts before future proposals. A source revision change may leave the projection fingerprint unchanged. Never use this fingerprint to waive source-revision checks.

## Follow-on M01.2/M02/M03

Verify installed SDK/OS and public PhotoKit APIs before adding typed native read support. Preserve macOS 15 deployment target and older-agent compatibility. Read collection scope must be explicit, bounded, locally authorized and revision-pinned; sensitive caption/keyword/location fields must not be automatically shared or indexed. Differentiate not_collected, unsupported, denied, unavailable, confirmed absent/empty and observed values when evidence supports them. Keep original filename separate from display label, typed creation date/time zone separate from filenames, and embedded technical measurements separate from provider metadata. Do not infer camera, lens, codec or location from unrelated context.

Reuse persistent change reconciliation without full rescan. Design independent metadata observation identity and provenance before collection changes. Preserve generated descriptions as proposals, not native facts. Future writeback must require public supported APIs, explicit field-level approval, conflict checks, preservation of existing user-authored captions, approved keyword merges, audit and refetch. Never mutate Photos.sqlite directly. No writeback in M01.1.

Build 9 commissioning remains the required production gate (docs/BUILD-9-COMMISSIONING.md). Do not enable rendering or alter its blockers as part of metadata work.


## M01.2 — explicit typed observation protocol

M01.1 projection is unchanged. Typed observations are a separate owner-only, short-lived evidence surface; no automatic collection or merge into projection, retrieval, commercial metadata, or discovery payload. Scope names one existing asset, its current source revision, a nonempty unique field list and explicit confirmed=true. Supported fields: original_filename (basename, max 512 UTF-8 bytes), creation_date/modification_date (UTC Unix milliseconds, no inferred timezone), favorite/hidden (strict boolean), caption (max 4096 UTF-8 bytes, multiline permitted), keywords (1–64 distinct nonempty strings up to 128 UTF-8 bytes each, sorted for fingerprinting). GPS, albums, camera/technical inspection and time zone are excluded from this initial protocol. A field outside the selected scope remains not collected, not empty.

Each requested field must return exactly state/value. Observed requires the typed value; empty (only for optional fields), unsupported, denied, unavailable require null. Empty means the provider actually returned absence/empty; false is a real boolean observation. Native SDK support and field-specific interpretation remain to be commissioned. No private PhotoKit APIs or media resource retrieval. Agent result must echo the exact before/after source revision and network_allowed=false. The server receives agent-reported evidence, not a proof of live provider access. Unknown keys or oversized bodies are rejected; no free-form provider diagnostics. Native field text is personal, owner-only data, not instructions, and must be escaped in future UI.

Owner endpoints: POST /api/media/assets/{asset}/metadata-observations with revision, fields, confirmed; GET collection with revision query for latest; GET/DELETE /{request_id} with revision query for status/cancel. Agent-only POST /api/media/agent/metadata-observations/claim, /{request_id}/active and /{request_id}/result. Assigned agent receives its own local locator, exact field scope, revision and remaining deadline. Existing agents do not consume this separate protocol. No native code or build change. One active request installation-wide, 120s non-renewable lease, 32 KiB HTTP body cap, 45s connection observation on assignment, 64 reference cap. Same active scope is idempotent; no retries or automatic reassignment. Agent must check authorization/revision before and after read, honor cancellation and serialize with existing native worker. Future Swift executor must verify installed SDK before collecting caption/keywords. No SDK availability claim in this increment.

Completed evidence is readable for five minutes, never silently replaced by an older observation after a newer request. Starting a fresh request supersedes the previous completed evidence for that asset. Observation ID hashes unique request ID and canonical field fingerprint; metadata fingerprint hashes schema version plus normalized typed states/values, independent of source revision. It is not a provider content hash or writeback CAS token. No mutation authority. Discovery transaction invalidates observations on known revision change, removal, locator replacement/reassignment; agent revocation invalidates assigned observations. Claim/active/result/status independently recheck registry revision and assigned non-revoked reference. Status may persist terminal expiry/invalidation and clear evidence in Companion's own table; not a Photos mutation. Expired/superseded/cancelled/invalidated result payloads are cleared on observed transition; expiry cleanup on status/new requests, not background secure erasure. Latest 200 terminal records retained at request creation. Database backups/WAL may retain prior bytes; no promise of forensic deletion. No full library scan, index updates or sharing expansion. Build 9 commissioning remains mandatory before rendering.


## M01.3 — native typed reader

The source agent opts into the separate metadata-observations claim endpoint after playback and capability inspection, before ordinary sampling. Reuses the existing paired client, idle/busy checks and exact AssetDiscovery observation revision. A compile-only public SDK probe in agents/apple/SDKChecks/ExtendedMetadata.swift enables COMPANION_PHOTOS_EXTENDED_METADATA only when the selected Swift compiler can typecheck the originalFilename/caption/keywords symbols; the reader also requires macOS/iOS 27 runtime availability. Plain SwiftPM builds and older SDK/OS combinations return unsupported for these fields. Creation/modification date, favorite and hidden use existing PHAsset properties. No guessing originalFilename from resource lists, no KVC, private database, scripting or other fallback. Apple documentation: https://developer.apple.com/documentation/photos/phassetextendedmetadata and https://developer.apple.com/documentation/photos/phasset/extendedmetadata. Installed SDK support remains unverified.

The native reader fetches one already authorized local identifier, no broad scan, media data or resource requests, no explicit network retrieval. PhotoKit-managed metadata synchronization is outside application control; no assertion of offline daemon behavior. Extended accessor is invoked only if one of its three fields is requested; only scoped fields are returned (provider may internally fetch additional metadata). Empty means actual nil/empty optional or empty keyword array. Invalid, over-limit or ambiguous values become unavailable without truncation. Global authorization loss or missing/changed asset aborts without submitting a report; denied is supported by the wire contract, but not fabricated as a field-level result where public API gives no such signal. Revision before/after and final refetch must match; unchanged revision is not proof of unchanged content.

Strict Foundation-only parser and typed observation serialization, 32 KiB cap, 15s monotonic local work budget within server lease, 10s reserved for final validation/reporting, 2s active-state monitor, 5s HTTP timeout. Cancellation is cooperative: synchronous PhotoKit operations may exceed deadline and cannot be preempted. The native worker stays busy until the detached read returns; late/cancelled observations are discarded, and server independently rejects expired/inactive results. Final local refetch occurs after server active check. No automatic retry or mutation. No discovery, indexing or sharing changes. Build 10 source supersedes build 9 but must satisfy every build 9 commissioning acceptance criterion before rendering; this is not a deployment or an approval.


## M01.4 — browser inspector

The existing Photos card offers Asset metadata. Only one inspector is open, with native registered projection and separately labeled typed observation evidence, existing semantic context, and commercial scope/rights-review status. Stock prep remains responsible for actual commercial draft fields. Opening does not collect new metadata. The operator selects individual supported fields and confirms before POST; recovery reads latest status and cancellation targets an exact observation. No auto-retry, bulk action, or writeback. All metadata is displayed as literal text. Observation and projection responses must match the saved asset/source revision and authority flags; observation scope and typed values are validated. Evidence expiry is a client display bound using the browser clock, not independent proof of fresh Photos state; server reconciliation remains authoritative. Closing/hiding/removing the inspector clears its evidence and stops polling without silently cancelling the native job.
