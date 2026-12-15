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
