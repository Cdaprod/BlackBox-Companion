# Native browser video preview — December 7, 2026

## Implementation
- Explicit inspector opening requests a revision-bound, local-only temporary video preview; passive browsing never prepares video. Authenticated owner and paired-agent routes are distinct. Worker availability is detected through the native claim endpoint, avoiding long waits with older agents.
- Swift BrowserPreviewWorker uses the current local PhotoKit representation through AVFoundation, with a 1280x720 export preset, 30-second maximum window, 24 MiB maximum, bounded chunk transport and temporary native-file cleanup. No original-quality export or network retrieval is requested.
- The bridge buffers MP4 data in RAM, with four sessions globally, two per agent, a 180-second expiry, revision and agent ownership checks, close/revoke cleanup and authenticated HTTP Range/HEAD delivery. This is seekable playback after preview preparation, not live progressive source streaming or full-length arbitrary seeking.
- Inspector uses muted inline video autoplay, controls, preview-window looping and sampled-frame fallback. Actual native media resolution depends on available local representations. The higher-resolution poster upgrade remains included in the updated Swift sources.
- No Photos mutation, original export grant, iCloud download, production reindex or personal video transfer was performed.

## Validation and deployment
- Ten JavaScript regression suites passed. Two focused Runtime/SQLite/API tests passed; they exercise authentication, capability detection, ownership, revision, range responses, close, expiry and revocation.
- Genuine synthetic H.264 MP4 browser acceptance passed at 390px DPR 3 and 1440px DPR 1, including autoplay, seek, loop configuration, explicit opening and session cleanup. Existing sampled-preview tests passed before final capability handshake; real-video tests passed against final code.
- Swift build passed; AVFoundation deprecation and Swift 6 Sendable warnings remain. The installed GUI native agent was not replaced through the headless execution environment.
- Production bridge image sha256:82b70c7d88e9ab30e793fedab02703cfb5056fb4af7a70dd9698ffd2ea9789e1 healthy. Dashboard SHA256 bcb2c8da28b8d0704baebb6fb2e2a8e5678c56b98d0a451891591dbe7c151882 verified against the Caddy mount.
- Catalog preserved 65,946; retrieval records 86,317 to 86,321; vector-bearing records 10,514 to 10,518; discoveries 6, compositions 2, production opportunities 2 preserved. Owner and agent routes reject unauthenticated access (401). Original indexing policy restored. Existing volumes and other services unchanged.
- Rollback override: .runtime/browser-preview-20261207/rollback.yaml. Source changes remain local with previously pending work; no commit or push in this increment.

## Commissioning
Use Install Local Update in Companion Photos Probe in the Mac login session. Then open a known locally available video in the browser and verify the actual MP4 preview, natural video dimensions, seek, pause, looping and close cleanup. Live authenticated personal-media commissioning and long-form streaming remain outstanding.

## Mobile acceptance follow-up

Semantic primary titles derived from current descriptions or concept candidates; filenames retained as secondary identity. Fixed portrait/landscape centering within full-width bounded stage. Actual browser video scrubbing maps absolute source time to clip-local time; selected interval loops. Native failure reason preserved and sampled fallback distinguished from continuous playback. Ten JS suites passed; genuine portrait H.264 browser tests passed at 390px DPR 3 and 1440px DPR 1, including source-time seek. Live dashboard checksum c99c426972d0ab44776424a5ae130412e25fb08df9119dd327d3ed655f651761. The installed Photos agent still predates both upgrades. Normal signed installer attempt aborted before modifying policy or executable because SQLite was locked by active work. Actual personal-media preview not commissioned.
