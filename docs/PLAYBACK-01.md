# PLAYBACK-01: bounded predictive playback

## Scope and provenance

Candidate based on `ef441da` on `review/product-delivery-backend`. Issue #68 tracks
qualification. This is a review candidate, not an activated production release.
The observed production reference was `8009954c4b684ae8d7a2afa3c9e982d66be4f096`.
The reported 268 ms historical measurement has different conditions and was not
reproduced as a comparable baseline. No production settings or budgets changed.

## Design

The existing browser and MCP widget embed the same portable
`bridge/playback_core.js`; a regression test checks byte equality. The existing
preview broker, durable store, authorization checks and QoE store remain the
sources of truth. The MCP player displays a hash of the widget template as its
build identifier; the application build remains unknown unless supplied by the
host. A versioned readiness view is returned with existing availability
responses; unknown source status does not trigger PhotoKit. It distinguishes
complete durable media from a cached window. Startup bytes and estimated latency
remain unknown until measured.

The default policy chooses visible candidates by heuristic likelihood. Rank and
expected utility policies are available in the shared scheduler. Signals are not
calibrated probabilities. Adapters request only existing, authorized cached
representations. Speculation cannot acquire originals, enable iCloud or encode.
The web adapter prepares a bounded Blob; the MCP adapter uses existing
cache-only preview and chunk tools. The explicit open rechecks authorization and
revision before reusing client bytes. The existing player handles decoding,
seeking and replay. Native macOS reuses its existing prepared window after
checking the agent and revision with the bridge; changing selection invalidates
older asynchronous work.

Limits: three candidates, one speculative transfer, 512 KiB cumulative
speculative payload per scheduler lifetime, 2 MiB / three entries in client
cache, 100 ms scheduling delay, five-second speculative abort deadline. Web
requests have a 15-second deadline and an overall 180-second preparation bound;
MCP open/status/availability requests have bounded deadlines. Active playback and
hidden pages suspend speculation. Web counts media bytes; MCP counts encoded
chunk characters. These are not network wire-byte measurements. Oversized
representations remain available via the normal explicit path. A feature switch
`window.BLACKBOX_PREDICTIVE_PLAYBACK=false` disables new web/widget speculation.
Existing media budgets and storage policies remain unchanged.

The coordinator uses generation ownership and pinned leases. Obsolete results
cannot take over a newer intent. Existing QoE events include prefetch hit and
bytes. Byte and waste counters are deltas reported on subsequent explicit
playback; unreported final deltas at page teardown are not persisted. The
readiness contract is additive; clients must not infer authorization from it.

## Research and choices

- [Media3 preloading](https://developer.android.com/media/media3/exoplayer/preloading-media/preloadmanager)
  provides a useful proximity and handoff pattern. Its implementation is Android
  specific and is not a BlackBox dependency.
- [dash.js preloading](https://dashif.org/dash.js/pages/usage/preloading.html)
  illustrates reuse of prepared media. Its segmented virtual buffer requires a
  DASH pipeline, which the existing progressive MP4 transport does not provide.
- [BOLA](https://arxiv.org/abs/1601.06748) and
  [BOLA-PL](https://groups.cs.umass.edu/wp-content/uploads/sites/3/2018/09/abr-dashjs.pdf)
  address buffer-based bitrate adaptation; adopting them requires segment and
  buffer control. No ABR, HLS or DASH conversion is justified by this experiment.
- [Video frame callbacks](https://developer.mozilla.org/en-US/docs/Web/API/HTMLVideoElement/requestVideoFrameCallback)
  measure presented frames where available. The existing QoE adapter labels
  decoded fallbacks separately.
- [AVPlayer](https://developer.apple.com/documentation/avfoundation/avplayer)
  remains the native player; no second decoder or PhotoKit pipeline is introduced.

## Controlled evidence

Run from the repository root:

```sh
node --test tests/test_playback_core.js
node tools/playback_policy_benchmark.js
python -m pytest -q tests/test_playback_preparation.py tests/test_mcp_footage.py tests/test_browser_previews.py tests/test_qoe_evidence.py tests/test_qoe_browser.py
swift test --package-path agents/apple --jobs 2
python tools/playback_browser_benchmark.py --samples 12
```

The browser benchmark uses a generated 23,114-byte H.264 MP4, real Chromium
presented-frame callbacks, alternating cold and prefetched trials, and simulated
10 ms authorization / 60 ms media response. In one run (12 per group), cold
p50 97.5 ms / p95 131.6 ms and prefetched p50 27.95 ms / p95 36.1 ms.
With 12 observations p99 is the maximum, not a stable tail estimate. Each
trial transferred the media once; prefetch moves that transfer before intent.
The benchmark also superseded 100 intents: zero obsolete resolutions and zero
remaining cache entries. This does not measure actual network, PhotoKit,
physical iOS, native presentation or live MCP latency.

The equal-budget synthetic model uses 2,000 seeded sessions. Sequential and rank
had 73.0% hits, viewport 73.0%, and utility 68.1%. Mean speculative bytes were
382,304, 382,304, 379,535 and 323,215 respectively; mean wasted bytes were
288,088, 288,088, 285,229 and 243,425. No-prefetch transfers zero speculative
bytes. This model does not establish real selection probabilities or p95
production improvement. The simpler viewport policy is the default pending
observed client data.

## Qualification and rollback

The existing regression suites cover authorization, preview and QoE contracts;
new tests cover cancellation, deadlines, budget limits, stale ownership, cache
pinning, readiness, telemetry and simulated MCP prefetch with a presented frame. The native target builds and runs its Swift tests.
The simulated browser is not the ChatGPT iOS host.

Still required before release: representative authorized real media and measured
resource use; native presented-frame and real cross-client qualification;
actual ChatGPT widget and physical iPhone acceptance; network variation,
orientation, fullscreen, authorization expiry and background/foreground
qualification. MCP speculation currently requires an already cached compatible
window and does not prepare a durable representation that needs transcoding.
The native adapter reuses an existing window but does not prewarm AVPlayer.
The candidate does not claim universal startup targets or production success.

Keep the current production release until qualification and its existing release
gates pass. To roll back a future approved release, use the existing matching
bridge, signed agent and versioned widget rollback procedure; retain durable
media, authorization and retrieval ledgers. The client switch can disable
speculation without deleting any media.
