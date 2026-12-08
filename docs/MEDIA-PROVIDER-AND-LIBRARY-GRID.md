# Provider-backed virtual media library

The presentation pipeline is separate from semantic hydration. It references the existing catalog, revision identifiers and authorization boundaries. No original media is persisted by the new thumbnail lane.

## Provider contract

`MediaProvider` exposes metadata, thumbnail, open and explicit capabilities. `PhotoKitProvider` consumes registered current native references and the existing native thumbnail broker; continuous browser playback remains uncommissioned. `FilesystemProvider` supports configured read-only local paths and mounted SMB/NFS/NAS shares via the existing resolver, bounded FFmpeg poster generation and seekable source access. Filesystem assets must be registered through the existing API. Direct object-store discovery/streaming and cross-provider automatic semantic hydration remain future adapter commissioning, not available features.

## Presentation

- `GET /api/media/library/index`: authenticated lightweight, deterministic offset windows (maximum 1,024), no source paths or semantic payloads.
- `GET /api/media/library/thumbnail/{asset_id}?revision=...`: authenticated binary JPEG or explicit queued/unavailable state.
- `POST /api/media/library/atlas`: at most 64 exact asset/revision references and 16/32/64-pixel cells, bounded missing-poster admissions and two concurrent atlas operations. Ready mask distinguishes genuine posters from empty slots. Batch catalog queries, broker locking and image composition are outside the async server loop.
- `GET /api/media/library/providers`: actual adapter capabilities, available configured sources and disk-cache state.
- `GET /api/media/library/grid.js`: static application code; catalog endpoints remain authenticated.

The browser uses one viewport canvas, up to four active requests, a 32 MiB decoded-texture estimate, and bounded metadata windows. Fit-to-catalog represents the entire extent, not a guarantee that every source image is resident. Pinch, wheel and slider change the viewport scale. Rich cards and semantic search remain separate inspection workflows. Offscreen browser requests are cancelled; native queued poster demand expires; claimed requests are bounded by existing leases. Cold atlas loading remains progressive. No claim is made of zero-copy, pre-decoded thumbnail files, or Photos-app-equivalent cold-cache latency.

The Swift grid uses NSCollectionView reusable items, a PHFetchResult data source, native local-only requests, size-tiered PhotoKit preheating, capped prefetch, cancellation on reuse and pinch zoom. Selected items retain existing 50-reference semantic context pages. The native thumbnail worker requests up to four concurrently and bounds callback completion to four seconds, preserving a usable degraded result when needed.

## Cache

Memory only by default. An explicitly configured `MEDIA_THUMBNAIL_DISK_BUDGET_BYTES` (up to 2 GiB logical derivative payloads, not an exact filesystem allocation cap) enables a private SQLite derivative cache in the inventory directory. Entries are revision- and owner-addressed; authorization is checked before lookup, and agent revocation purges its entries. No public cache-control policy. This is opportunistic derivative persistence, not a fully pre-baked library atlas pyramid. Production remains memory-only until explicit configuration.

## Validation

Three new media-presentation integration tests pass, including authorized binary PhotoKit fixtures, bounded atlases, stale revision rejection, revoked-agent cache purge, and actual synthetic filesystem video decoding. All 47 existing metadata tests pass. Browser poster regression and JavaScript syntax check pass. The standalone candidate served a 65,000-reference synthetic fixture (last 488-record window in approximately 66 ms); headless mobile Chromium exercised fit zoom, binary atlas rendering and selected persisted context without page errors. SwiftPM build succeeded with pre-existing Swift concurrency warnings in composition playback; the installed native app still requires its existing local update workflow. No benchmark establishes instant rendering of all real photos.

## Production checkpoint

The first candidate 93eafc640760 deployed successfully, but an atlas request timed out with indexing active and the Caddy single-file mount still served the prior dashboard. Corrected the atlas path to batch current-reference lookups and perform blocking broker/cache work outside the event loop; provider integration tests passed again. Corrected image 434ed6f7d1b939bdd2905329848e7fc7ab1a436ee806ce35b37b6a2a81038039 deployed using .runtime/provider-grid-batched-umzay0hy/candidate.yaml. Caddy was recreated with the same image, environment, port binding, security policy and TLS volumes, and the mounted dashboard SHA matched the canonical source. Preserved 65,909 catalog records and 9,236 vectors. Qdrant and both Ollama containers unchanged. Original indexing policy restored. First live 512-record page measured 379 ms. Production uses the local image override; retain it until normal source-based deployment is commissioned. Native grid is compiled but not installed in the running Photos agent. Source changes remain uncommitted.
