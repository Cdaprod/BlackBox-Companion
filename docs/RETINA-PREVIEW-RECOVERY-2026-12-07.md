# Retina preview recovery — December 7, 2026

Production bridge image: 20ad8d06b4fe3a139d3b4abad9c24c76a19e2f2f0ef5c98d61e4dd10eb203205 (healthy). Source overlay checksums and served dashboard checksum verified. Guarded cutover preserved 65,931 media assets, 86,037 retrieval records, five discoveries, two compositions and one production opportunity. Restored original indexing policy. No new Photos access, exports, or whole-library inference.

## Changes
- Native PhotoKit poster target 320 to 768 pixels, high-quality exact-size requests, JPEG quality 0.86, six-second bounded acquisition. Degraded callbacks and timeout results no longer accepted as successful final posters. Local-only Photos access remains in place.
- Bridge accepts up to 500,000 JPEG bytes and validates decoded dimensions (maximum 1024); reports actual width, height and limited/retina size classification. Old cache namespace replaced; low-resolution PhotoKit posters are short-lived and excluded from persistent derivative storage.
- Asset cards preserve aspect ratio and cap image enlargement; source pixel dimensions and limited-resolution status are surfaced. Previously sampled current-revision frames may replace a lower-resolution poster. Portal-only captures are not misrepresented as high-quality originals.
- Shared preview visibility follows the actual host (Assets, Media Library, Portfolio); selected grid details explicitly enqueue. Poster requests have ten-second deadlines and bounded polling, with manual retry available for asset cards.
- Grid canvas supports up to device pixel ratio 3; dense atlas tiers now support up to 128-pixel tiles, higher JPEG quality and Lanczos downsampling. Native broker claims oldest still-demanded jobs; stale demand is pruned.
- Swift build succeeded in an isolated scratch directory; existing Swift concurrency warnings remain. The installed GUI agent was not replaced in the headless Handoff environment. Use its Install Local Update action or the repository's Commission PhotoKit Agent.command in the Mac login session. Native resolution is not verified on personal media until this step is performed.

## Verification
64 targeted Python tests passed before the final fallback refinement; ten JavaScript suites passed on final code. Three focused media-presentation tests passed, including low-resolution legacy fallback rejection from disk and 128px atlas response. Earlier isolated Chromium tests passed at 320, 390, 768 and 1440 CSS pixels. A later unrelated FFmpeg test-fixture generation timed out; it had passed in the earlier suite. No claim of live authenticated visual acceptance on the phone. Production bridge and dashboard files verified after cutover.

Local checkout remains uncommitted with prior recovery work; the previous Handoff scoped publication guard is unresolved.

## Inspector autoplay follow-up

Restored full-bleed sizing independently of decoded pixels. Verified installed agent executable predates the 768px poster source; no GUI update or Photos permission change was performed. Inspector automatically requests source frames on open for native video/selected intervals, plays available timestamped frames with explicit sampled-preview label, and supports pause/resume and cleanup on close. Mounted video sources use existing authenticated, revision-checked range stream and muted inline autoplay; actual browser streaming for PhotoKit and portal-only clips remains uncommissioned. All ten JS suites and isolated 390px DPR 3 / 1440px DPR 1 browser tests passed, including sampled playback pause/resume. No live personal footage or actual stream playback tested. Live dashboard checksum 7d0aa3f54c9b801bee9737f3b9c0afa5fdd46b05c82afe54e9de75c653e7ad1e.
