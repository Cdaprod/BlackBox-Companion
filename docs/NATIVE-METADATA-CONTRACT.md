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
