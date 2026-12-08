# Handoff recovery checkpoint — 2026-12-06

Project: `Cdaprod/BlackBox-Companion`; exact native checkout: `~/Documents/Codex/2026-12-02/in-the-repo-cdaprod-blackbox-companion`.

## Resumed implementation

- Recovered Codex's final context following commit `45ff098`: on-device Speech adapter, source-bound transcript retrieval, narrative opportunities and composition caption proposals.
- Preserved the uncommitted HTML, production API, render executor, three PNG previews, regression tests and two transcription source files.
- `bridge/transcription.py` rejects captions from transcript revisions different from the pinned composition source; synthetic regression covers this guard.
- `bridge/Dockerfile` packages all bridge Python modules, including render/derivative/transcription modules, rather than an obsolete explicit list.
- No personal Photos, source audio, publishing, rights grant or cloud transcription operations were performed.

## Verified engineering gates

- Local Python 3.13 virtual environment repaired with Pillow 12.3.0; `PLAYWRIGHT_BROWSERS_PATH=/Users/davidcannan/Library/Caches/ms-playwright` supplied to isolated Handoff workers.
- `pytest -q`: 260 passed and 172 subtests passed (4 deprecation warnings).
- Swift 6.2.4 `swiftc -typecheck -sdk /Applications/Xcode.app/Contents/Developer/Platforms/MacOSX.platform/Developer/SDKs/MacOSX26.2.sdk agents/apple/Tools/Transcribe.swift`: passed.
- `git diff --check`: passed.
- Host's `/opt/homebrew/bin/docker-compose` discovered; Docker container currently healthy prior to release.

## Authority boundary and remaining commissioning

- On-device Speech execution remains separately authorized and default-denied; the macOS Swift adapter cannot execute inside the Linux bridge container.
- Production audio-analysis source resolver and grant broker are **not yet installed**. Do not claim actual personal-audio transcription is commissioned.
- Live render permission and source resolver also remain independent from HTTP confirmation.
- Persisted Handoff checkpoint endpoint currently returns `Checkpoint exceeds size limit` even for short notes; this tracked in-repo checkpoint provides continuity meanwhile.
- Do not overwrite unrelated local work, attach unverified speech to assets, enable cloud recognition, grant Photos access, or publish clips without independent operator authorization.


## V03 — media card continuity and owner-media showcase

- Replaced serialized lazy media requests with a maximum of three concurrent card loads.
- Reused source frames in a bounded, in-memory, source-revision-keyed cache; deduplicated in-flight requests, rate-limited native preview creation and scheduled bounded retries without a long-blocking queue.
- Preserved existing card DOM, preview images and context when related-recording and interval-suggestion query results are unchanged. Direct native browser regression confirmed a loaded four-frame suggestion remains loaded after leaving Assets and returning.
- Removed global storyboard cleanup that erased previews belonging to other cards.
- Introduced compact descriptions with expandable original evidence, improved mobile card widths, scroll snapping, portrait-aware visuals, and a diverse selection order based on distinct source assets and review topics.
- Authenticated local browser tests checked mobile/desktop widths 320/375/390/430/768/1440 without page-level horizontal overflow or JavaScript exceptions. Running library had 12 suggested intervals and 13 related groups.
- The README now intentionally embeds three screenshots of authentic, owner-approved private library material (desktop and mobile). No authentication tokens, service config, account credentials or media originals were added.
- Regression evidence: 260 Python tests and 172 subtests; six Node contract suites including 12 new preview lifecycle checks. Existing production source resolver, inline original-media streaming and audio-analysis grants remain separately commissioned/default-denied.

## V03.2 — semantic context and preview regression recovery

- Production SQLite was audited in read-only mode: 65,879 Apple Photos reference rows; 80,379 current-revision retrieval records; 7,244 concept rows covering 3,036 assets (2,809 with candidates); 2 completed sampled-understanding reports. These numbers are observations, not a mandate to reindex.
- The existing native inspection projection was exercised read-only against 15 production records with stored concept candidates: all 15 returned descriptions and keywords without Photos access, model calls, or database changes.
- Native LibraryContext now retains confirmed text and keywords after incomplete/empty responses, across navigation, and across repeated transient failures. It tracks the evidence's original asset ID separately from the current authorized identity; changed asset/revision evidence is not reused, and missing server identities are never restored as authority.
- Native inspect now projects existing persisted inferred L0 retrieval evidence when an original job result is absent. Selection requires the same agent, native local identifier, asset and content revision. It cannot expose operator-authored context or another native agent's knowledge.
- Frame storyboard cache increased to a bounded 48 MB and 15-minute TTL and merges distinct frames for identical asset+revision rather than discarding previous evidence. No original media or persistent proxy files were created.
- Production native Swift application compiled; macOS-only Foundation contract exercises seven retention and identity invariants. Python regression suite reached 263 passed and 172 subtests before the standalone Swift contract was added; native inspection/preview targeted tests passed.
- The running macOS PhotoKit bundle is ad-hoc signed with the existing dev.cdaprod.companion.photosprobe identity. Do not replace/re-sign or restart it without verifying Photos TCC authorization continuity. The new Swift executable is built but not commissioned into that bundle.
- README promotes only the mobile showcase with confirmed real storyboard frames. Other screenshots remain in the repository for review rather than marketing until source visuals are complete.
- No discovery reset, mass reindex, semantic inference, asset deletion, Photos access, publishing, or cloud transcription was performed.

## V04 — immersive semantic card experience

- README now tells the creator's story in first person using actual read-only production counts and existing inferred visual concepts, without conflating candidate labels with approved publication keywords. Added a source-grounded SVG evidence-to-decision visualization with reduced-motion support.
- Design contract in docs/MEDIA-EXPERIENCE-V04.md defines semantic evidence, actual sourced frames, bounded loading states, source/revision identity, mobile-first layout, interaction semantics, and commissioning gates.
- Production HTML Assets suggestion cards now use media-first source hero, revision-aware frame state, measured source-interval timeline, accessible selectable real-frame storyboard, inferred semantic concept chips that search the existing index, progressive details and compact review controls. All source actions, mutation/rights grants and commissioning restrictions remain unchanged.
- Changed the old clipped horizontal desktop/mobile card rails to responsive intrinsic-height grids. Browser validation at 320/375/390/430/768/1440 px returned no page-wide overflow or JavaScript errors, and 12 interval cards plus 13 related-recording groups rendered. Real concept-button click populated search successfully. Initial V04 viewport/card sizes at 390 px were 390/322 px.
- Added tests/test_semantic_story_card.js to exercise measured time selection, source provenance, safe text insertion, keyword-search semantics and bounded candidate count. All seven JavaScript contract suites pass.
- Known blocker remains: some current source preview requests have no actual frame bytes. Never promote pending-image screenshot as marketing artwork, and do not fabricate placeholder footage.
- The native semantic-context recovery patch was committed locally in cbf0844, but native application bundle commissioning remains unverified. Do not overwrite the ad-hoc-signed PhotoKit installation or change TCC permissions as part of this UI release.

## V05 — immersive media cards and actual-vector Blender pipeline

- Implemented a reusable attachImmersiveMedia UI surface with real source imagery as the full card background and a bounded translucent inspector; reused by Assets, native media search, narratives, related subcards, suggested intervals, and captured Portfolio records.
- Pointer hover and touch hold use only existing sampled source frames as clearly labeled observations; release, mouse exit, browser visibility changes, card disposal, and scrolling away stop timers. Tap or expand opens a full-frame source inspector.
- The scaffold for native continuous video explicitly rejects unverified external or same-origin URLs. Source-side streaming is not commissioned; NO claim of full-motion browser playback is made.
- Poster sources remain actual existing media frames or captured portfolio thumbnails. Missing/invalid images do not get synthetic placeholders or an unsafe img source; existing frontend security test remains enforced.
- Blender read-only projection created from production SQLite: 7,244 existing 256D L3 embeddings and nine existing 384D L3 embeddings. Sample contains 1,600 actual projected points from two **separate incompatible vector spaces**. The 3D point preview SVG, source data and Blender bpy scene/animation generator are committed. Blender was not executed because no Blender action or binary was exposed to this session.
- Three additional 384D L0 embeddings were excluded from the L3 sample. Cross-model distances are never treated as meaningful. The published projection omits original captions, IDs, source locators, raw vectors and personal media.
- No database reset, reanalysis, Photos authorization change, original media access, or publishing operation. The media-content and agent commissioning gates remain intact.

## V07 — Proper PhotoKit poster pipeline

- Root cause: default browser cards triggered transient three-frame analysis jobs and saturated the native preview admission guard. Gallery posters now have a different, local-only source path based on PHCachingImageManager.
- Native AppleMediaAgent PhotoThumbnailProvider batches at most eight PhotoKit references using startCachingImages and requestImage with matching settings, without iCloud downloading. A separate poller does not block the analysis worker.
- Browser poster requests are single-flight and revision-scoped. Source posters are delivered by a memory-only bridge broker with native identity verification, bounded leases, a small LRU cache and negative caching.
- Existing transient sampled frames can populate a poster on a read-only basis while native commissioning is pending; new temporal sampling requires an explicit inspection action.
- Test evidence: Swift build succeeded, 268 Python tests and 172 subtests passed; nine JavaScript suites passed. No source media, existing semantic evidence or authorization policy was mutated.
- Native runtime commissioning is not verified. The Handoff command executor HOME is isolated and the real authorized macOS Library Agent must not be silently replaced or re-signed from that sandbox. Browser/bridge may be verified independently.
- Production operator release note: docs/PHOTOKIT-GALLERY-DELIVERY-V07.md.

### V07 bridge live commissioning

New PhotoKit poster endpoints are live (owner-authenticated GET: HTTP 200 queued), Caddy HTML byte-matches main, and the running bridge preserved 80,388 retrieval records. The current native Library Agent is older and remains untouched because Handoff's isolated command HOME cannot safely replace/re-sign a user's macOS Photos-authorized bundle. Browser test: 390px two columns, 1440px five columns, working comparison, no automatic temporal frame POST. Live bridge is hotpatched, not a replacement Docker image; next standard Compose rebuild uses main. See PHOTOKIT-GALLERY-DELIVERY-V07.md.

### V07 macOS commissioning helper

Prepared executable agents/apple/Commission PhotoKit Agent.command for safe one-click Finder commissioning. Requires the real user session and existing paired app; refuses to overwrite the running process, backs up the signed bundle, verifies build/signature through build.sh, and launches the same bundle. Not executed under Handoff's isolated HOME; live native thumbnail delivery remains unverified.

### V08 native upgrade lifecycle
Replaced the manual-quit commissioning gate with a staged, signed update, exact-bundle normal termination, bounded wait, concurrent upgrade lock, previous-bundle rollback and relaunch. The new Agent menu drains active work before opening the registered local updater. The old running build cannot drain through the new protocol. No actual user-session install, Photos authorization change or live thumbnail verification was performed by the isolated Handoff executor.
