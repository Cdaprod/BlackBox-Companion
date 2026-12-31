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

## First-ever readiness increment (candidate, 2026-12-31)

The live catalog was inspected read-only. It contained 67,739 registered
assets and 17,188 current videos (664,328.61 seconds total; median 17.99 s,
p95 141.51 s). Of these, 14,824 were portrait, 2,321 landscape and 43
unknown/square. There were 971 historical local observations and 16,185
historical network-required records. These are not current availability
decisions and may overlap. Original byte sizes were not populated in this
catalog; codec distribution and universal storage projections remain unknown.
One asset had retained first-frame evidence; the remaining playback histories
are unknown, not confirmed never played.

One additional real video was nominated through the existing bounded,
network-disabled production pilot. It completed, bringing the durable total
to two manifests / 7,468,387 bytes. The existing ledger showed zero new
source leases after the pilot request. The pilot did not change the deployed
revision or budget. This is not authorization for unrestricted historical
backfill. The two durable assets represent approximately 0.012% of catalog
videos; broader first-ever coverage is not established.

### Candidate behavior

- An authenticated local pilot endpoint nominates previously observed local
  videos through the existing durable worker. The shared three-item pilot
  ceiling, storage reserve, per-item limit, and network-disabled native
  resolution remain enforced. Observations are rechecked by PhotoKit; failed
  attempts are not automatically repeated. Indexed acquisition cannot claim a
  local-only pilot.
- The MCP cache-only path can read an authorized, complete Standard durable
  MP4 directly when it fits both the 20-second window and 8 MiB transport
  bound. Chunk reads recheck authorization and the durable revision. It does
  not encode or acquire a source. Longer or larger assets still require a
  compatible window; no general first-ever readiness claim is made.
- The existing preview cache and normal explicit preparation remain available.
  No new retrieval policy, storage ceiling or public endpoint is introduced.

### Real-media evidence

Run `python tools/playback_real_probe.py --catalog <read-only-catalog>
--durable-root <read-only-store> --samples 5` in a network-disabled isolated
runtime with the catalog and store mounted read-only. The probe prints only
aggregates. Its catalog shim uses the actual candidate MCP adapter, durable
lookup, authorization and chunk reader. The probe forbids encoding. It measures
assembled bytes and FFmpeg decoded frames, not display presentation or a live
ChatGPT host. SQLite WAL access needs a continuously open read connection.

On two authorized durable assets, five trials each: 10/10 decoded; assembly
p50 96.91 ms / p95 123.99 ms; intent through FFmpeg decoded frame p50 181.74 ms /
p95 233.29 ms. This is ten repeated trials across two assets, not a
representative first-ever playback distribution. Process CPU was 2,202.4 ms
(including inventory), child CPU 1,099.0 ms, peak process RSS 138,852 KiB in
the Linux qualification container. No source acquisition was requested by
the probe. The source ledger was checked separately after the bounded pilot.

### Remaining qualification and rollback

Actual ChatGPT and physical iPhone presentation, sustained playback and seek,
native presentation, representative longer media window qualification, source codec and size
coverage, and a representative first-ever sample remain open. The candidate
is not activated. Existing production PMR and rollback assets remain in place.
To roll back a future approved release, restore the matching previous bridge,
signed agent and widget using the existing release procedure; retain the
durable store and retrieval ledger. The local pilot endpoint can be disabled
by restoring the previous bridge without deleting media.


### Durable to MCP window preparation (candidate)

For longer or larger durable representations, the existing bounded background
encoder can now prepare the Standard MCP window from durable bytes. It shares
the existing hot cache, encoder slot and in-flight registry; it does not
request a PhotoKit source. A guarded endpoint can request preparation for an
existing authorized durable asset. Busy work is skipped. The window remains
a limited preview, not a full-duration MCP representation.

The bounded production pilot reached its three nominations: two completed and
one failed. The legacy pilot did not record a failure reason. A read-only
ledger check found zero new source leases since the last request. No further
pilot attempts or cloud downloads were initiated.

In a network-disabled container with read-only catalog and durable store,
the default 20-second long-source probe found no eligible real asset. A
separate isolated five-second test window on one real durable asset encoded
in 692.15 ms, assembled from cache in 6.29 ms, and decoded one frame (355,388
bytes). The shortened window exercises the same encoder and cache path but
does not qualify a real long source or a presented frame. The container
used 1,410.0 ms process CPU and 1,047.8 ms child CPU including inventory;
peak process RSS was 139,080 KiB. The probe needs at least the encoder's
existing free-space reserve in its isolated temporary filesystem.

Focused durable, MCP and browser regression suites: 47 passed. No production
release was activated; the production runtime remained at 8009954. The hot
window remains subject to the existing cache retention policy. Long-source
and physical client qualification remain open.


### Sliding windows and local preparation candidate (2026-12-31)

The MCP widget can use a bounded MediaSource player for Standard durable
videos over 20 seconds when the host supports the codec and MediaSource.
The existing MCP chunk transport delivers independently encoded fMP4 windows
from durable bytes. Windows share the existing encoder, hot cache and flight
coordination; their representation identity includes the fragmented format.
The player keeps a bounded buffer, adjusts lookahead from recent preparation
times and playback rate, prioritizes seeks and cancels obsolete work. It
removes whole windows to avoid leaving a partially buffered window after a
seek. Unsupported or failed continuous playback offers the existing limited
preview. Host capability and actual continuity still need qualification.

A network-disabled read-only real-media probe decoded windows at 0, 5 and 0
seconds from one authorized durable asset. Window sizes were 355,725,
298,473 and 355,725 bytes; intent through FFmpeg decoded frame was 786.35,
791.50 and 95.58 ms. Codec identifiers matched. No source acquisition was
requested. The first two include preparation; the last reuses the window.
This is decoded-frame evidence, not a presented frame or a live MCP session.
The read-only inventory found 17,188 videos, two durable manifests totaling
7,468,387 bytes; no original byte sizes were available. Other playback
histories are unknown.

A Chromium test with synthetic audio/video and simulated MCP transport
presented 124 frames, crossed a window boundary, sought backward and
forward, completed and replayed. It does not qualify real ChatGPT, iOS,
network variation or long real media. Run
`python -m tools.playback_window_benchmark` in the project environment
with Playwright Chromium and FFmpeg installed. Run
`python -m pytest -q tests/test_playback_windows.py tests/test_durable_representations.py tests/test_mcp_footage.py tests/test_browser_previews.py tests/test_acquisition_policy.py`
for the focused regression suite. Use
`python -m tools.playback_real_probe --help` for the isolated read-only probe.

The local materialization queue is opt-in (`BLACKBOX_LOCAL_MATERIALIZATION=1`,
off by default). It uses the existing durable worker and network-disabled
PhotoKit claim, a bounded scan cursor, revision triggers and persistent
state. Failed or unavailable assets are not automatically retried. Claims
recheck access; existing valid derivatives are reused. The authenticated
`/api/media/durable/local-status` reports queue states and storage. This
candidate has not been enabled in production or run across the library.
The existing bounded pilot and production policies remain unchanged.

`/api/media/acquisition/background-preview` is a read-only budget simulation.
It evaluates a proposed 50% background, 40% interactive, 10% safety allocation
against the current ledger and hourly smoothing; it does not reserve bytes,
grant acquisition, change policy or run a cloud queue. A persistent cloud
queue and authorized acquisition policy remain uncommissioned.

Scratch allocation can use pre-existing private directories configured by
`BLACKBOX_SCRATCH_DIRS`; otherwise the existing temporary location is used.
Per-volume process reservations account for the encoder reserve and cleanup
headroom. This does not format, mount or migrate a volume. Read-only host
discovery found internal free space above the existing reserve; the removable
SSD was not mounted. The desktop hostname resolved on the LAN, but storage
capacity, authentication, transfer performance and availability were not
qualified. No distributed storage adapter or production migration was
activated. Do not infer negotiated link speed from the cable rating.

Remaining gates: representative real long-video continuity and failure
tests, actual ChatGPT, authenticated web and native presentation, physical
iPhone acceptance, durable coverage and throughput measurement after an
authorized local pilot, persistent cloud queue qualification, and secure
desktop storage discovery. No cloud downloads or production activation were
performed. Roll back by restoring the previous matching release; disable
local materialization before a future rollback and retain durable objects
and the retrieval ledger.
