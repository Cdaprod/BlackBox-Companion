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

## Live bridge verification (December 6, 2026)

- Current source published to main: 25b18f860611fa83d69cb6bc226e7f951bc5e569.
- Existing blackbox-companion-blackbox-bridge-1 service was updated with two SHA-matched source modules and restarted in place, leaving its persistent Docker volumes untouched. This is a **live container hotpatch**, not a newly baked replacement image; a future Compose recreation should rebuild from committed main.
- Authenticated GET /api/assets/{asset_id}/thumbnail?revision={current_revision} responded HTTP 200 with state queued, without launching analysis.
- Bridge /api/health returned 200 and 80,388 existing retrieval records remained intact immediately before and after service update.
- Live HTTPS at cda-macbook.local:8443 returned 200; the served dashboard was byte-identical to the committed local HTML.
- Real Chromium browser checks at 390px and 1440px showed 50 assets, no page-level horizontal overflow, 2 and 5 gallery columns respectively, functional selection/compare dialog, working collection tabs, zero page errors and **zero POST requests to the temporal preview-frame acquisition endpoint**.
- The current authorized macOS PhotoKit app has not been reinstalled/restarted: new posters continue to be queued until its independent PhotoThumbnailProvider poller is commissioned. Browser-to-PhotoKit delivery is NOT yet verified end-to-end.
- The local Docker Compose plugin is unavailable under the isolated Handoff runtime. A temporary clean-context image build was cancelled because it would download a substantial browser/desktop package layer. The existing bridge container was patched in place without pruning Docker assets or changing other running services.

### Safe macOS commissioning helper

Source: agents/apple/Commission PhotoKit Agent.command (executable file).

Under the user's real macOS Finder session: first quit the currently running Companion Library Agent, then double-click the helper in the local repository. It checks for the existing paired app and apple-agent.json, backs up the signed application bundle, invokes the project's audited agents/apple/build.sh, verifies the build and signature through that script, and launches the same existing app bundle. It never copies, prints, or mutates the pairing credentials or the Photos library.

It deliberately refuses to upgrade while the native agent is running. macOS may require Photos permission to be granted again after application code re-signing. Handoff's isolated command worker must not invoke this helper as if it were a genuine Finder login session.

The helper was syntax-checked using bash -n, but **has not been executed** in the real macOS session. Once commissioned, verify that /api/assets/{asset_id}/thumbnail transitions from queued to ready for an actual locally available source, then verify a real thumbnail renders in the mobile gallery. Do not claim that transition in advance.


## Native update lifecycle (V08 follow-up)

The user-initiated commissioning helper now stages and validates the replacement before asking the exact installed bundle to terminate normally. No force termination, TCC changes, credential copies, automatic network updates or reindexing. The previous signed application is moved aside and restored on installation failure. The helper locks concurrent upgrades and refuses to replace a still-running executable. Successful installation registers the local helper path for the Agent → Install Local Update… menu.

The menu pauses new discovery, thumbnail, context and analysis intake, waits for active work to finish (bounded wait), and opens the local commissioning helper. The original legacy build cannot participate in this drain protocol; its first user-initiated update requests normal termination and uses the existing persistent discovery cursor. If the updater refuses, fails or is cancelled before replacement, the current agent remains installed and the new menu resumes intake when the helper lock disappears. No unattended source pull or automatic installation is enabled. Ad-hoc signing can still require an explicit macOS Photos permission grant.
