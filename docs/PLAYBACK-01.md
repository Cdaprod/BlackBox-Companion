# PLAYBACK-01: bounded predictive playback

## ACQUISITION-01: historical unknown-size admission decision

PhotoKit's public [requestData](https://developer.apple.com/documentation/photos/phassetresourcemanager/requestdata(for:options:datareceivedhandler:completionhandler:)) delivers resource chunks while reading or downloading. [cancelDataRequest](https://developer.apple.com/documentation/photos/phassetresourcemanager/canceldatarequest(_:)) cancels a request; neither API promises a network-byte ceiling or immediate cancellation. The [progress handler](https://developer.apple.com/documentation/photos/phassetresourceprogresshandler) reports a fraction, not wire bytes. [Network access](https://developer.apple.com/documentation/photos/phassetresourcerequestoptions/isnetworkaccessallowed) can be disabled for local-only requests. Public [dataSize](https://developer.apple.com/documentation/photos/phassetresource/datasize-5lxva) is optional and requires newer OS availability than the current Mac host. Do not use private KVC fields.

The existing Swift gate caps bytes accepted by Companion and requests cancellation on overflow or timeout. Photos may buffer or download ahead; callback bytes and ledger charges are not measured network traffic. Historical completed acquisitions are revision-bound evidence, not guaranteed future wire sizes. No supported per-request hard network limit was established, so unknown-size cloud acquisitions remain deferred; no unknown-size pilot is authorized under a hard wire ceiling. The 7:10 case remains subject to the same evidence and resource admission as other videos.

A separate owner decision would be required to accept a policy that bounds received/staged bytes rather than wire traffic. Such a policy would reserve the full per-source cap atomically, allow one acquisition, charge the full reservation on uncertain cancellation or crash, suppress oversized retries, and retain the 20 GiB rolling ceiling, 5 GiB background allocation and 15 GiB protected headroom. It could not guarantee a wire ceiling. If a hard wire ceiling is required, use a provider with a verified enforceable transfer limit or defer. Do not enable this proposed policy without authorization and qualification.

Operations reports distinguish current-revision intelligence evidence, full manifests, size-unverified candidates, grants and the received-byte ledger. The backlog estimate uses the last 24 hours of verified cloud publications for evidenced candidates only; it excludes unknown sizes and budget waits. Wire bytes and a whole-library ETA remain unknown.
### Source-size evidence alternatives

- Public `PHAssetResource.dataSize` is available from macOS/iOS 27 and can still be nil. The current macOS 15 host cannot use it. An authorized provider on a newer OS could report the exact resource size when present; verify asset, resource type and revision before using it. An iPhone's local availability does not establish MacBook availability.
- With network access disabled, a successful resource read or local export can be counted exactly. A network-required error is evidence for that request, not a permanent cloud-only guarantee. Existing staged files and completed same-revision acquisition records are reusable evidence without another download.
- [AVAssetTrack estimatedDataRate](https://developer.apple.com/documentation/avfoundation/avpartialasyncproperty/estimateddatarate) multiplied by duration is an estimate, not a resource or wire bound. Track sample sizes omit other tracks and container overhead. Loading an AVAsset must itself remain network-disabled for a local-only probe.
- [URLSession transaction metrics](https://developer.apple.com/documentation/foundation/urlsessiontasktransactionmetrics/countofresponsebodybytesreceived) describe that URLSession's transfers; PhotoKit does not expose its iCloud requests as Companion URLSession tasks. Network-path status is not a per-asset byte meter. Aggregate interface counters may help an isolated experiment but cannot attribute or enforce a PhotoKit limit.



## ACQUISITION-02: bounded unknown-size pilot

The owner authorized one concurrent unknown-size acquisition, a 512 MiB
received-byte cancellation threshold and 1 GiB rolling pilot allocation inside
the existing 5 GiB background allocation. The 20 GiB rolling ledger and 15 GiB
foreground headroom remain authoritative. These are application accounting
limits; PhotoKit may consume more network traffic. No wire-byte measurement or
hard network ceiling is available through PhotoKit.

The fixed pilot is opt-in and starts with an explicitly selected current asset
revision. It reserves the full threshold atomically, rechecks local availability
without network access, and uses the existing durable publication path. It stops
on an interrupted or oversized request, retains the reservation on uncertain
completion, and records observed callback overshoot when available. Late receipts
can increase the charge. An expired grant cannot restart a transfer. Completed
sources charge their received bytes; staging and derivative storage retain their
separate safeguards. An overshoot beyond a budget suspends cloud admission.

Qualification requires ordered gates at 1, 3 and 10 verified desktop publications.
Record authenticated range, integrity, seek and replay checks with
`cloud-unknown-qualify` before the next gate. Decoder probes are not presented
frames. The pilot stops after ten verified publications and never expands its
limits automatically.
The normal known-size cohort remains independently governed. If the preferred
source is now local, the worker uses it without network acquisition. If the
preferred revision no longer qualifies, no substitute is selected for the first
grant. Use the authenticated cloud-unknown-control endpoint with the current
policy epoch and target revision; disabling it revokes active pilot authority.
Review unknown_size_pilot in the cloud status for counts and stop reasons.
Do not infer network consumption from callback or reservation counts.

The unknown-size request has a 300-second timeout and a 360-second lease;
known-size requests retain their 90-second timeout. After the initial
90-second zero-delivery interruption, one distinct recovery attempt may be
authorized with cloud-unknown-resume. It requires the original full charge,
no observed overshoot, an unchanged policy epoch and a fresh source identity.
It never retries the original source or clears the ledger.

### Production qualification snapshot

Revision d42c032 includes the guarded recovery. 82 focused tests passed and the
Swift agent built and was signed for the controlled release. The initial
430.287-second source ended after 90.36 seconds with zero observed callback
bytes; timeout is inferred from timing, not a typed PhotoKit error. It was
charged 512 MiB and produced no publication. The distinct recovery delivered
173,005 source bytes and published a 32,749-byte derivative. Desktop range,
checksum, seek and replay probes passed without additional source leases.
Chrome presented a frame in 345.2 ms in one trial; the source was only 33 ms
(two frames), so this does not qualify longer recordings or physical iOS.

Gate 1 passed. The remaining 536,697,907 bytes are below the full 512 MiB
reservation required for another grant. The worker waits for rolling capacity;
it must not reduce the reservation or erase the failed attempt to proceed.
Gates 3 and 10 remain unqualified. The known-size worker continues independently.

The scoped host runner `tools/qualify_unknown_pilot.py` checks the existing
pilot every five minutes. It reads desktop media through the authenticated
gateway, checks range and SHA-256, decodes the full file and probes seek and
replay, then records only the next eligible gate. It does not grant acquisitions.
It stops on failure or completion; inspect the private runner state and the
cloud status before rearming after a failure. Decode timings are not presented
frame timings. The runner's launch agent uses a pinned private copy of the
committed script and is disabled when the pilot stops.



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
`/api/media/durable/local-status` reports queue states and storage. The candidate is opt-in. An isolated, network-disabled controller was
commissioned against the existing production durable claim; its library-wide
admission remains paused at stage zero (see the latest evidence below).
The existing production application release and retrieval policies remain unchanged.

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
SSD was not mounted. The desktop service health and OpenAPI endpoints responded on the LAN;
its storage capacity and sustained transfer performance were not qualified.
No distributed storage adapter or production migration was activated. Do not infer negotiated link speed from the cable rating.

Remaining gates: representative real long-video continuity and failure
tests, actual ChatGPT, authenticated web and native presentation, physical
iPhone acceptance, durable coverage and throughput measurement after an
authorized local pilot, persistent cloud queue qualification, and secure
desktop storage discovery. No cloud downloads or production activation were
performed. Roll back by restoring the previous matching release; disable
local materialization before a future rollback and retain durable objects
and the retrieval ledger.


## Local-only commissioning and real window evidence

The isolated local controller uses the existing signed PhotoKit worker's
network-disabled durable claim. Its state lives with the private catalog,
not in the repository. It has a persistent restart policy, a bounded scan,
resource admission and explicit pause controls. Restart recovery preserved
its checkpoint. The application release remains at 8009954; the isolated
controller is not a production application release.

The catalog contained 17,188 videos. The initial durable inventory was two
videos (7,468,387 bytes). One additional real video was verified, bringing
the inventory to three (45,656,771 bytes, 0.0175% coverage). The new
38,188,384-byte object exceeds the 8 MiB direct MCP transport limit.
Two existing short objects fit the direct size and duration criteria; this
does not establish live widget presentation or complete prefix coverage.
The controller recorded one newly verified object, one reused object and
107 deferred attempts. No rollout gate passed. One verified object over
the approximately 2,806 seconds from controller start to the status snapshot
is 1.28 videos/hour gross, including paused time; this is not a sustainable
throughput estimate. There were zero acquisition leases created for these
attempts after admission. Network wire bytes were not independently measured.

The controller is paused after repeated local export failures. A bounded
source check found both cloud-only and local candidates; unknown or failed
local exports are not evidence of cloud-only status. One inspected failure
was full-range H.264 (yuvj420p), rejected by the existing yuv420p validator.
The review candidate normalizes only otherwise eligible full-range exports
within the existing item ceiling, reserves space for the additional output,
and validates before publication. A bounded test using an existing real
durable video converted to full range and back succeeded without source
acquisition. The actual failed native export was not retained. The fix has
not been activated in the production application; the paused controller
cannot pass the gates until a compatible verified release is available.

The real-media Chromium window benchmark exercised 0, 5 and 10 second
windows, forward and backward seeking, end and replay, with 203 presented
frames and no observed failures. It used a simulated MCP transport, not the
ChatGPT host. A fix for end-of-stream after seeking was included. The real
prefix matrix measured 1/2/3/5 second preparation at 372/416/586/1007 ms
and 60,812/118,818/191,095/355,579 bytes, respectively. Cached assembly
was 4.82/5.14/5.60/9.89 ms; these are not presented-frame latencies.
The focused durable, browser and MCP regression suite passed 49 tests.
Actual ChatGPT widget, native presentation and physical iPhone acceptance
remain unverified.

### Desktop service assessment

The media-sync-api repository at 9293574 was inspected. Its LAN health and
OpenAPI endpoints responded; it already provides source registration,
reconciliation, ingestion claims and range streaming. Isolated tests of its
existing streaming implementation returned correct full, partial, suffix
and unsatisfiable GET responses; HEAD was not supported. The inspected
read routes lack per-node bearer enforcement and the supplied configuration
allows broad binding and CORS. No private media was transferred. Reuse the
range semantics and reconciliation patterns where appropriate; do not
connect the service to private BlackBox media until an authenticated,
restricted adapter and verified storage identity are qualified. Desktop
storage and the removable scratch drive are not prerequisites for local
preparation.

### Recovery and remaining gates

Keep the isolated controller paused until a compatible candidate is
approved and deployed, then resume the bounded 10/50/100/500 stages.
The controller persists its cursor and verified objects across restarts.
Stop it with the existing Docker container stop control; retain the
catalog, ledger and durable objects. Re-enable only after checking source
leases, storage, integrity and failure rates. The production application
release, cloud retrieval limits and existing media remain unchanged.


## Storage-independent playback requirement

The MacBook owns PhotoKit acquisition and preparation, but must not be a
required online dependency for consuming already prepared representations.
Resolve a logical representation identity (asset, source revision, profile,
encoder revision and content digest) independently of physical location.
The authoritative catalog must record verified locations and availability;
authorization is evaluated on every delivery, including range and MCP requests.
A location is not a public URL or a credential.

A future desktop deployment must provide an independently reachable,
authenticated catalog/authorization and delivery path when the MacBook is
offline. A desktop file copy alone does not satisfy this: the current backend,
catalog and ingress also run on the MacBook. Use authenticated, restricted
transport, atomic publication, digest verification, resumable transfer and
location reconciliation. Never delete the last verified compatible copy.
Fail over to another authorized verified location without initiating PhotoKit
or cloud retrieval. Preserve range semantics, revocation and private audit
controls at each serving endpoint. Make offline and stale locations explicit.

The existing media-sync-api has useful ingestion, reconciliation and HTTP
range code. Its inspected read routes do not enforce per-node bearer
authentication and its sample configuration permits broad binding/CORS.
Before private integration, qualify scoped authentication and authorization,
restricted ingress, credential rotation, storage identity and free-space
admission, checksums, interrupted transfers and offline behavior. No desktop
migration, private transfer or service exposure is authorized by this design.


## Controlled activation and local qualification — 2026-12-31

The owner authorized guarded activation, network-disabled 10/50/100/500
qualification and automatic local-only continuation after the gates pass.
No background cloud acquisition was authorized.

The requested H.264 fix was activated as compatible successor
`dd70cd0`; a separate queue-consumer gate prevents the catalog scanner from
bypassing staged qualification. The guarded retry succeeded with matching
signed agent, image identities, module hashes, mounts and authenticated
health. A subsequent correction, `ec09306`, is now the verified running
release. It reports cloud-only outcomes from the authenticated native agent
only for an active local-only job. Unclassified failures still count against
qualification; confirmed cloud-only results are deferred, not successes.
28 focused durable/controller tests passed after adding bounded rechecks. The prior signed application
and images are retained for rollback to `dd70cd0`; the earlier
`8009954` rollback artifacts remain verified.

The isolated controller is running with no network, a read-only root and
read-only durable mount. Its persisted qualification epoch and 10-video gate
survived restart. The 50/100/500 gates and unrestricted local catalog pass
remain pending until their existing checks pass. A mounted-script hash check
caught an incomplete old bind mount; restart remounted the verified script
before resumption. Cloud-only deferrals can be rechecked after seven days or
when newer positive local evidence arrives, at most 20 per rolling day.
Legacy unclassified retries remain separately bounded. No cloud-only result
is counted as a prepared video.

At the initial post-cutover observation, the store held 13 verified manifests
(160,798,237 bytes), versus 3 objects (45,656,771 bytes) before the
qualification epoch. This is approximately 0.0756% of 17,188 catalog videos;
the catalog count is not a count of proven client-compatible videos.
The direct MCP size/duration test found 2 complete eligible objects; prefix
readiness and actual widget presentation are separate qualification signals.
The controller-only recheck changes are `3f2546a` and `799e52f`; they do not
change the running application revision. The latter prioritizes current
qualification and unattempted local hints over stale historical retries. The post-restart sample recorded 31 confirmed
cloud-only deferrals in the qualification epoch and 44 still unclassified;
the worker remained active with no additional verified videos at that snapshot.

The 10-video gate completed in about 225 seconds of active pilot time
(~160 videos/hour for that short sample). The later gross rate includes
pauses, build and recovery time and is not a sustained throughput estimate.

The local worker created zero source leases for its attempts. Six leases
from the pre-existing indexing path occurred before its acquisition policy
was paused; that policy remains paused with the 20 GiB daily ceiling
unchanged. One partial measurement reported 757,554 bytes before the pause.
Lease count is not wire-byte measurement. No ledger was reset, and no new
iCloud acquisition is enabled. Confirmed cloud-only assets require a
separately authorized acquisition path or an independently local source.

The staged controller can be inspected with the existing
`blackbox-local-materialization` container and its `/worker.py status`
command using `--state /catalog/local-materialization`. Use its
`pause` and `resume` commands for operator suspension; a fault pause
requires diagnosis before resumption. Container restart retains the
progress database. Do not enable the built-in catalog scanner or remove
durable objects to advance a gate.

The current release does not qualify desktop migration or actual iPhone
presentation. Continue local-only preparation while monitoring the gate
receipts, capacity and ledger. The desktop serving/authentication design
above remains a future requirement.


## Production convergence and worker commissioning

The worker now interleaves historical local hints with an independent full
catalog cursor. Historical observations are hints, not proof of current video
availability. Existing stage gates, network-off PhotoKit requests, single
ownership and storage admission remain in force.

The old worker was scanning historical hints first. An isolated replay against
an in-memory copy of the live progress database selected 28 catalog and 12 hint
candidates in 40 simulated selections, in approximately 29 seconds. No
PhotoKit jobs were issued. This is not encoding throughput.

The old container's file bind exposed a truncated source prefix after the review
checkout changed. A fresh mount had the correct bytes. Production worker images
now contain the source at build time and verify its SHA-256 at startup. A
read-only schema and storage preflight passed against the live catalog.

The worker initially paused with an unclassified controller fault after rollout.
A rollback-only admission replay succeeded without publishing a queue record;
the original exception was not recorded, so its cause is unproven. The
successor bounds SQLite busy/locked retries, records safe fault categories,
and allows a single guarded recovery of an unqueued nomination after
rechecking authorization, storage, source leases and queue ownership. The
guarded recovery succeeded. SIGTERM/SIGINT now stop the worker loop cleanly.

The Companion bridge and ingress remain at ec09306. The separate local worker
runs the b582fd9 source in image
sha256:7da1c715237055f31233a669b451ce71d63eaee5003a1c68ad8566886e0bef12
with networking disabled, read-only root and durable storage, the existing
catalog volume, and a 512 MiB / one CPU limit. Its previous immutable worker
container is stopped and retained for rollback. The source SHA-256 is
9e7a70412060397ea3cf2d47e0bce5058561fec3b4b3503a02edba018ae71ac1.

At the post-recovery observation the worker was running, unpaused, at stage 1
with 11 verified and 2 reused assets, 578 confirmed cloud-only deferrals,
96 unclassified deferrals, one prior-attempt deferral and one queued
nomination. No new verified asset had appeared in the preceding hour. The
last five-minute ledger observation before recovery had no source leases;
this is not a measurement of unrelated iCloud traffic. Continue monitoring
actual verified coverage and fault state rather than treating selection as
successful preparation.

Use the worker's status action with `--state /catalog/local-materialization`
to inspect progress. Pause and drain before replacing the worker. Resume only
an owner pause; `recover-fault` is limited to a single unqueued nomination
and rechecks admission. Preserve the progress volume and use the previous
immutable image for rollback. Never run two workers on the same state. Do not
restart a worker bound to a mutable review checkout.

### Real-media probe

A network-disabled, read-only probe found 17,188 catalog videos, 13 matching
durable manifests and two direct MCP size/duration candidates. Across three
trials on each of those two real assets, adapter assembly p50/p95 was
141.28/165.05 ms; intent to FFmpeg decoded frame was 244.57/335.00 ms.
All six decoded. One longer asset decoded three windows in 1623.79, 1482.47
and 124.19 ms (the last was replay). No source acquisition was requested.
These are isolated adapter/decoder measurements, not actual presented frames,
continuous playback or ChatGPT/iOS qualification.

### Optional desktop transport

Canonical complete media remains the preferred web delivery source. For
fragmented startup windows, the existing proxy worker can remux compatible
keyframe-aligned H.264/AAC streams without re-encoding; other streams and
nonzero seek offsets use the existing encoder. Arbitrary MP4 byte slices are
not independently playable.

The optional desktop adapter resolves explicitly published immutable objects
through a scoped authenticated service, with range validation and a private
loopback gateway for the existing encoder. It never publishes on search or
initiates PhotoKit access. The publisher retains the local copy. No private
media was transferred during qualification.

Before activation, verify the desktop physical volume and mount identity,
provision the private namespace and distinct scoped credentials behind approved
TLS, test capacity and range responses, and qualify rollback. Configure
BLACKBOX_DESKTOP_ORIGIN, BLACKBOX_DESKTOP_STORE_ID, BLACKBOX_DESKTOP_READ_TOKEN
and, only for an authorized publisher, BLACKBOX_DESKTOP_WRITE_TOKEN. The
media-sync README describes server settings. Do not use the existing
unauthenticated LAN HTTP endpoint for credentials.

The explicit publisher checks local integrity and combined storage ceiling,
resumes uploads, verifies remote identity and range, and writes a location
record atomically. It does not remove the local copy. Roll back by disabling
desktop configuration while retaining verified local copies and accounting.
Physical desktop SSD capacity, live MCP/web presentation and sustained
library-wide coverage growth remain unqualified.

### Production convergence follow-up

The native generic abort previously returned HTTP 422, leaving claims open
until expiry. The compatible abort fix was released as 64a7c7d with the
existing guarded rollback procedure. Release 40bb029 then added a network-
disabled original fallback only for a single original video resource; edited
or ambiguous resources continue to use the current representation. The
fallback has a resource policy test, but its benefit on real assets remains
unproven.

The worker at 758354f prioritizes revision- and agent-matched historical
original inspections as hints, not proof of current residency. Eleven such
inspections had resolved an original with networking disabled; none had a
prior durable attempt at the time of the audit. A read-only replay selected
four original hints, eight catalog candidates and four frame hints in sixteen
selections. The signed agent rechecks every source without network access.
The worker runs from a checksum-verified immutable image with no network,
read-only durable storage and the existing resource limits. Its predecessor
remains stopped for rollback.

After the guarded release and worker switch, the observed total remained
13 durable assets, two directly eligible for MCP. Recent attempts were
classified cloud-only and no new verified asset had appeared in the last hour.
The worker was unpaused and advancing its examination cursor. A subsequent
read-only reconciliation found all four unique revision-matched original
inspection hints had been attempted and deferred as cloud-only by the native
local-only path. No new durable asset was verified. Sustained coverage growth
remains unproven.
Historical frame observations do not prove full video availability. No new
source leases were observed in the preceding ten minutes. No desktop media
was transferred or production desktop service changed.

The optional desktop implementation is tracked separately in media-sync-api
PR 178. Physical SSD capacity and authenticated deployment remain unqualified.

### Intelligence and media reuse audit

The catalog and intelligence remain independent of local PhotoKit residency.
The SQLite inventory stores revision-linked retrieval records, observations,
relationships and lineage; Qdrant stores separate vector collections. The
source availability observation is disposable. Revision changes invalidate
derived evidence, whereas a failed local sample removes the local observation
without deleting valid vectors. The revision is based on PhotoKit modification
metadata, not a content hash; a metadata change can therefore require
revalidation even if the video bytes did not change.

The native thumbnail broker is bounded memory, and lineage is not itself a
playable video. Check staged bytes and verified derivative manifests before
claiming reuse. Durable media and the hot proxy cache remain separate from
the inventory and vector volumes.

Online SQLite and Qdrant snapshots were restored in isolation and checked.
They are independent snapshots, not a coordinated point in time; reconcile
the SQLite vector outbox after restoration. Keep backup data private and
verify restoration before any migration.

The local materialization worker now uses bounded, expiring explicit
interaction hints for a fair share of new candidates. It matches source
revision, active agent and visibility, and may recheck a deferred cloud-only
asset after a newer interaction and a one-hour cooldown. This only changes
local-only scheduling: it does not authorize network access or establish
local residency. Catalog scanning and existing admission limits remain in
force. Desktop objects reference the existing BlackBox identity; no second
intelligence store is required.

The desktop client can use a private CA by setting
BLACKBOX_DESKTOP_CA_FILE and BLACKBOX_DESKTOP_CA_SHA256 together. The latter
is the SHA-256 of the DER certificate, obtained through the trusted enrollment
checkpoint. The client checks the exact CA bytes and still validates the TLS
hostname; incomplete or mismatched configuration fails closed. Credentials
remain server-side. This does not enroll or activate a desktop store.

After a verified pilot, BLACKBOX_DESKTOP_PREFER=1 selects a published desktop
representation ahead of its verified local replica. Transient transport
failures use the retained local replica; identity, authorization and range
validation failures remain visible. The default remains local-first.


### Post-commissioning operations

The authenticated `GET /api/media/durable/operations` endpoint reports
catalog eligibility, historical locality observations, manifest readiness,
desktop publication, duplicate payload bytes, recent verification throughput,
and presented-frame telemetry. Set `probe_desktop=true` for an authenticated
capacity check. Publication markers are not a fresh integrity check; use the
bounded replica audit for that evidence. Locality observations are historical,
and direct MCP eligibility is not proof of widget presentation.

The local-only worker maintains a bounded, resumable cloud planning inventory.
It does not acquire cloud media or reserve retrieval bytes. The existing
acquisition policy supplies a read-only budget preview; background cloud
execution remains disabled. No completion date is promised without sustained
measured throughput and authorization for cloud-dependent work.

The desktop publisher persists retry backoff and advances its cursor after
failure. Local copies are retained. `tools/playback_eviction_audit.py` checks
both copies and current catalog authorization in bounded pages; its output
requires separate deletion authorization and playback quiescence. It never
deletes files. Run it only with the enrolled private credentials and CA pin.

### ACQUISITION-02 representative qualification

The first accepted gate qualifies the functional pipeline only. Gates 3 and 10
use separate, revision-bound cases, excluding recordings shorter than ten
seconds. Gate 3 requires three distinct duration bands; gate 10 requires all
five (10–<30 s, 30–<120 s, 120–<300 s, 300–600 s, and >600 s).
If a band has no admissible candidate the pilot waits; it does not relax the
budget or silently substitute a short clip. The original failed 7:10 case
remains unresolved and is never automatically reacquired.

The native agent records monotonic request duration, first delivered resource
byte, delivered bytes and bounded PhotoKit progress samples. These are
application observations, not wire-byte measurements. The managed host runner
verifies the canonical hash, authenticated range response and full decode,
then measures first, seek and replay presented frames in Chrome without a new
source lease. This qualifies Chrome presentation, not physical iPhone or
ChatGPT widget presentation. Historical observations that were not collected
remain unknown.

A typed timeout may be followed by one distinct source within the unchanged
pilot allocation; the failed reservation remains charged. Other failures,
overshoot and a second timeout stop the pilot. The existing known-size worker
remains independently eligible. Restart and rolling-budget waits do not grant
additional authority.

### PLAYBACK-01 / UX-01: explicit preparation intent

The web player and MCP widget offer **Prepare for playback** after resolving
existing representations. An authenticated request records the asset revision
in `playback_preparation_intents`; repeated requests join the same record.
The existing durable worker prioritizes that intent, and the existing cloud
worker may prioritize it only if its own policy admits the source. Neither
the status endpoint nor a preview open authorizes a cloud download. The UI
reads status and reopens playback when a complete representation is ready.
Partial cached windows remain previews, not complete playback.

For a failed cloud job, the UI offers a separate network-disabled local-copy
check when the local worker is enabled. It does not clear the cloud job or
its lease, restart the unknown-size pilot, or change budgets. Local checks
are limited to one per five minutes. If the original is still cloud-only,
make it available in Photos on the Mac or obtain separate authorization under
the existing acquisition policy. An unavailable source is never a playable
poster. A pending intent survives a bridge restart; worker availability and
authorization still determine whether it can progress.

The catalog has a 430-second candidate matching the identifier in the earlier
source-evidence screenshot. The latest screenshot contains no identifier, so
its identity is not independently established. The candidate's recorded cloud
job failed after about 90.4 seconds from worker start, with zero received
resource bytes and a conservative 512 MiB reservation. No first-byte or wire
measurement establishes why Photos delivered no bytes. The Swift worker uses
`PHAssetResourceManager.requestData`; Apple documents asynchronous delivery and
cancellation, and permits network downloads when enabled. `PHImageManager`
also offers `requestAVAsset` with progress and network options, but may itself
download the video and does not guarantee a smaller transfer or faster first
byte. Do not switch APIs or retry the failed resource without qualifying and
authorizing the attempt. See Apple’s [resource request documentation](https://developer.apple.com/documentation/photos/phassetresourcemanager/requestdata(for:options:datareceivedhandler:completionhandler:)) and [video asset request documentation](https://developer.apple.com/documentation/photos/phimagemanager/requestavasset(forvideo:options:resulthandler:)).
