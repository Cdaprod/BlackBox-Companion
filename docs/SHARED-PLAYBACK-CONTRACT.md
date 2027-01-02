# Shared playback contract

The core playback owner is `attachImmersiveMedia` in
`blackbox-portable-dashboard.html`. `mediaAssetCard` supplies the exact
`asset_id` and `revision` through `options.source`; interval cards use the
existing revision bound preview resolver. `decorateSceneGroup` can observe
events from descendant cards without owning a video or requesting media.

Listen for the bubbling `companion:playback` event on the card or an ancestor:

~~~js
card.addEventListener('companion:playback', ({detail}) => {
  // schema_version: 1
  // asset_id, revision, surface, state, source_seconds,
  // start_seconds, end_seconds
});
~~~

The surface is `inline` or `expanded`. States are `ready`, `playing`,
`paused`, `seeking`, `time`, `ended`, `error` and `closed`. Times
are seconds on the original source clock. Bounds describe the resolved
playable window; the end may be null when unknown. A temporary preview can
cover less than the requested interval. Treat the reported bounds as the
available window, not proof that the entire source or sequence is playable.
The native video clock drives these events; cached frame samples do not emit
them. A close or surface transition releases the old event binding.
For native previews longer than the 30 second transport window, inline
playback stops at the window boundary. The user can request the next exact
window explicitly; each window goes through the existing source and network
authorization checks.

Use the existing play and inspector controls to start or expand playback.
Expansion and return preserve the playhead and paused state when a preview
is already resolved. Switching inline cards, clearing a card, leaving its
visible host or hiding the document cancels the inline session. Native
previews are released through their existing transport. Network retrieval
requires the existing explicit approval flow; observing an event grants no
access. Do not use sampled scene state as evidence of continuous playback
or synchronization. Multitrack review remains on its synchronized contract.

Frontend PR #11 owns spatial presentation and cached sample animation.
Integrate its changes against this contract and retain the existing
`mediaAssetCard`, `attachImmersiveMedia` and `decorateSceneGroup` entrypoints.

## Qualification and visual baseline, 2026-12-30

The four protected visual tests used older workspace snapshots. The replacement
snapshots were captured at 390 × 844 and 1440 × 900 using the existing
synthetic and photographic fixtures. The same fixtures were rendered with
the approved HTML from b6c5d11764d286c6f450e80c48bdff1397550f6a.
All 40 corresponding candidate/reference captures matched pixel for pixel
at the visual comparison threshold. The old snapshots reflected obsolete
workspace layouts; the comparison included Home, Assets, Library, Projects,
Portfolio and the review flows. The comparison used the candidate test
harness with each revision's HTML. Updated only the snapshots exceeding the
existing 0.5% threshold; the threshold is unchanged.

The isolated source qualification used a signed, temporary entry point
around the unchanged native preview worker and a loopback candidate bridge.
A locally available Photos clip played and sought in the five-workspace web
application. The native AVFoundation decoder and MCP reader consumed the
same cached proxy. This did not exercise the native application UI or
ChatGPT iOS. The temporary entry point refused network retrieval.

One run measured 1.73 s to the web's first frame, 5.7 ms for browser replay,
29.2 ms for a server-cache reopen, and 204105 bytes for the proxy. Native
source resolution took 36 ms, native export 471 ms, proxy encoding 328 ms,
and proxy validation 71 ms. These stages overlap and are not additive.
Cloud acquisition remains unqualified while the production budget is
exhausted. Production was not activated by this isolated check.

A second run measured 1.80 s to first frame, 3.1 ms replay and 25.8 ms
server-cache reopen. Its sampled process-tree RSS peaked at 641968 KiB
(including the harness, browser, native worker and encoder; shared pages can
be counted more than once). This is not a per-process memory allocation figure.

## MATERIALIZE-01: intentional query to persistent CAS

The specialized Companion records explicit search results and selection/Play
as revision-bound intents through `POST /api/media/materialization/intents`.
Explicit fetch clients may use the same endpoint with action `fetch`. Home,
scrolling, hydration and prefetch do not create intents. Inspect state with
`GET /api/media/materialization/status`. Intent does not grant retrieval access.

The existing PhotoKit worker resolves local and in-flight sources under its
existing reservations. It stages an original before releasing the source,
reuses an authorized indexing source when possible, and publishes through the
private desktop original-upload and materialization receipt contract. Compatible
fast-start H.264/AAC MP4 originals can serve directly; other formats use the
existing full-duration canonical encoder. Edited assets are deferred by the
original-resource path until source/edited revision handling is qualified.

Original staging and publication are bounded by existing storage and retrieval
limits. A retained private source can resume after restart without another
PhotoKit request. `BLACKBOX_ORIGINAL_MATERIALIZATION=1` is an opt-in release
control; enable only after the desktop contract and joint qualification pass.
See media-sync-api issue 179 for its independently versioned contract. Existing
media, intelligence and acquisition accounting remain authoritative.
