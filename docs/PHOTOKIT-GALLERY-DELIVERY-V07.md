# V07 — Native PhotoKit gallery poster delivery

## Root cause addressed

Web gallery cards previously used the /api/assets/{asset_id}/preview-frames workflow for posters. That API could schedule three-frame video sampling, but the native admission control intentionally limits active and recently submitted analysis jobs. A large library therefore saturated the analysis path while trying to show mere thumbnails. Automatic browser retries did not solve the architectural mismatch.

The native Library Agent was already using PHCachingImageManager for local thumbnails. This release extends source-backed poster delivery to the browser, separately from inference, sampling and video playback.

## Source architecture

- agents/apple/Sources/AppleMediaAgent/PhotoThumbnailProvider.swift: PHCachingImageManager.startCachingImages and requestImage with matching 320x320 targetSize, aspectFit, fastFormat and networkAccessAllowed=false. Batch size capped at eight, native images and videos supported.
- agents/apple/Sources/AppleMediaAgent/ProbeApp.swift: independent PhotoKit thumbnail worker so it does not block discovery, native playback or deeper video understanding.
- bridge/photo_thumbnails.py: memory-only, per-source/revision single-flight queue; one native batch per agent; 120-second leases; 24MB bounded LRU; 15-minute positive TTL and 90-second negative cache for local PhotoKit misses.
- bridge/native_agents.py: owner-authenticated GET /api/assets/{asset_id}/thumbnail?revision=..., native-agent-authenticated claim and result routes, and revision/ownership validation for every returned JPEG.
- blackbox-portable-dashboard.html: shared poster promises and bounded browser cache, real-frame fallback from existing (already sampled) memory, lightweight gallery requests on card visibility, and no automatic temporal analysis.

## Safety invariants

- No Photos authorization changes; no cloud downloads; no original media exports.
- No native source data written to SQLite, permanent proxy files, or logs.
- No raw image response available without owner access.
- JPEGs can only be submitted by the mapped authorized native agent and must match the currently registered source revision.
- Revocation drops cached frames; changed revisions cannot read stale bytes.
- An unavailable local PhotoKit representation is negatively cached rather than hammering the agent.
- No reinitialization, semantic reindexing, model inference or publication triggered by browsing.

## Verification

- Native Swift executable builds with the PhotoKit provider.
- FastAPI tests exercise owner/agent auth, deduplication, bounded leases, JPEG validation, unchanged analysis count, revision invalidation and revocation.
- JavaScript test exercises shared promises, revision-scoped cache and no default sampling on gallery navigation.
- Full suite: 268 Python tests and 172 subtests passed; nine JavaScript suites passed.
- No database migration.

## Commissioning boundary

Handoff's native executor runs with a deliberately isolated HOME, while the existing authorized macOS PhotoKit bundle and paired configuration live in the real user Library. A successful build does not upgrade the active native process. Do not overwrite, re-sign, or launch a separate unpaired binary through the isolated executor.

The bridge/browser can be published independently. Native thumbnail delivery requires a safely installed, relaunched bundle with its existing Photos authorization verified. Until that happens, the browser can reuse already-cached source frames, but newly requested PhotoKit posters may remain queued.

No end-to-end live-photo success may be claimed without a verified real source image.
