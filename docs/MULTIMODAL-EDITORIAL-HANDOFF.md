# Multimodal editorial production — engineering handoff

Updated 2026-12-11. This is the continuation contract for the existing BlackBox Companion implementation, not a second media pipeline. Inspect current Git and runtime state before acting; telemetry below is a dated observation.

## December 11 browser delivery increment (supersedes older commissioning observations below)

- Reviewed the actual canonical working files and committed all seven previously pending paths in `813280bdd86d08c4cd82606cf2854da772d90489`; pushed and fetched remote equality. Local Handoff metadata was stale; its native checkpoint matched the seven-path inventory. No source was reconstructed from checkpoint patches. Existing recovery refs `recovery/local-progress-b717f50596d4`, `recovery/native-update-eb83f963c76b`, and `recovery/reconciled-34f96a367f18`, plus both linked recovery worktrees, remain preserved.
- Projects now has typed project/topic/story/tutorial/collection search, explicit save and persistent recall on the existing contextual relationship ledger. Current authorized speech excerpts and visual evidence participate together across capture dates. Titles are query labels, membership remains a candidate, and selected-evidence coverage does not claim full-library coverage. This is query-backed grouping, not autonomous project identification.
- Scene playback and posters are pinned to source revision and selected interval. Discovery ordering follows saved source order; duplicate scene intervals collapse in presentation. Titles use interval evidence and survive context refresh. Single visual frame observations produce explicitly labeled, bounded three-second review contexts; surrounding action is not asserted as observed. Spoken passages retain exact recognized bounds. Current evidence must support every explicit query concept; uncalibrated neighbors and partial matches such as gaming-controller footage for a CNC-controller query cannot independently establish membership.
- Native guards recheck live Photos/audio/speech consent and active lease after acquisition, serialize grant changes, honor low-power cancellation, and check task cancellation before ASR. A single bounded recognition window now spans separated confidently classified speech passages within its existing 30-second lease, rather than discarding all but the strongest window. No cloud speech fallback or new acquisition grant.
- Backend release `7f800c52be3753f716125070b200b83d190e3181` passed guarded drain/retention/readiness; image `sha256:ea48a9ddf7b6c71d05a918db8aba9696c146a8dc496382acec29f912a4364835`. Receipt: `.runtime/mvge-caption-20261208/poster-scheduler-7f800c5-receipt.json`. Hosted mobile/desktop tests loaded real source posters; live inspection caught unrelated partial query matches and prompted the correction above. A current two-source woodworking project candidate was explicitly saved and recalled through authenticated live endpoints. CNC-controller evidence currently supports only one source, so multi-source saving is correctly disabled for that query. Hosted HTML matched source, SHA256 `fc890426613a2d772d16e99e584f5ce7118cec160456d1947b35c132f27997bb`.

### Hydration evidence and remaining resource blocker

Observed 31,518 persistent vectors before release, 31,521 after the first cutover, and **31,545** after native commissioning, with zero pending synchronization and zero missing text-vector backfills. This is measured incremental advancement, not a sustained throughput benchmark. Initial backfill remains incomplete: 17,122 eligible videos, 13,743 visual-pending and 16,415 semantic-pending at inspection. Twelve of twelve configured hourly cloud jobs completed successfully. Local-only retries and semantic repairs respect source cooldowns; unavailable local media is not a vector publication failure. Existing cloud authorization and its 12/hour bound were retained.

Caption backfill has a separate resource blocker. A bounded synthetic-only probe under maintenance loaded the current checkpoint successfully, then observed memory pressure rise from normal to warning; the post-load guard refused inference. Repeated production caption attempts had fixed `load:RuntimeError` / HTTP 503 markers. The probe establishes a pressure-sensitive failure mechanism, not that every historical error had that cause. No caption was published by the probe; maintenance returned false and the host returned ready/normal. Retain memory safeguards and bounded cooldowns. Do not claim semantic hydration complete or treat a bridge restart's reset counters as a fix.

### Native signing and owner step

The installed app was already a dirty `4269477` build when this session inspected it, differing from the older staged-only checkpoint. After approved provisioning and owner unlock, the canonical commissioning helper installed and relaunched certificate-signed clean source `7f800c5`. Signature verification passed. Photos access was verified in the actual app with 17,127 authorized videos and bridge connected. Pairing and all three discovery checkpoint files were byte-identical through cutover. Rollback bundle: `~/Library/Application Support/BlackBoxCompanion/agent-backup-20261211-181850-3652.app`. The earlier staged `813280b` candidate remains a validation checkpoint, not the installed revision.

The owner explicitly approved local code-signing provisioning and installation in this session. Two provisioning bugs were corrected: a nonempty private PKCS12 transport password and `trustRoot` for the self-signed certificate, restricted to per-user `codeSign`. The single public certificate fingerprint is `1CF54262A09AF9FF1AA27F404638784A9DEF13DA`. Initial trust approval timed out while the Mac was locked; after owner unlock, exact-identity recovery succeeded and a mode-0600 signing pin was written. `security find-identity` reported one valid identity. Do not create another identity or rerun initial provisioning. The tested interrupted-trust recovery command is:

```sh
python3 agents/apple/local_signing.py --resume-trust 1CF54262A09AF9FF1AA27F404638784A9DEF13DA
```

Actual Settings subsequently showed local audio enabled, speech enabled, and on-device Speech authorized; backend confirmed enabled/speech grants. Four initial live audio receipts correctly reported network-required with no cloud grant or speech work; final speech records/vectors remain zero. A single recently successful, speech-relevant source received an expiring inspection priority hint for bounded local-only commissioning, but still required network access. Actual successful audio/speech receipt → vector → grouped scene acceptance still requires a locally available recording; permission state alone is not acceptance. Do not broaden cloud acquisition to force this check. No final rendering or media publication was performed.

### Validation scope

The final integrated source suite passed **580 Python tests and 180 subtests**; all JavaScript suites and two native AudioEvidence tests passed. Tests cover exact query anchors, unrelated neighbors, duplicate intervals, source-specific title refresh, explicit point review, speech provenance/revocation, exact-fingerprint signing recovery and diagnostic redaction. Final revisions and deployment receipt belong in the latest Handoff checkpoint. Synthetic tests are not live speech or musical-continuity acceptance.

Remaining larger roadmap: autonomous multimodal project refinement, channel/publication memory, speech/B-roll editorial planning, Companion editorial MCP, and rendered deliverables are still open; this increment does not claim the entire roadmap completed.

## Verified baseline

- Repository: Cdaprod/BlackBox-Companion; local checkout ~/Projects/BlackBox-Companion; branch main.
- At inspection, local HEAD and origin/main both 42694773d7003d545c689b2be01125abf61c4c81.
- Running bridge image sha256:d657484f0c3be9f7ed6f62ceb656e12063699269d9c8916d617208ae79d80eba, healthy.
- Live SQLite: 31,507 records with vectors, zero unsynchronized vectors, zero speech records; no authorized audio agents or audio chunks. BlackBox synchronization manual.
- Hosted dashboard matches local HTML (320804 bytes, SHA256 137612a42b55efb920751054f5d6d409a0ff1da1ddfd969b3a0863faad51f4a3).
- Native audio application staged at ~/Library/Application Support/BlackBoxCompanion/.agent-stage.audio-bb474ea/CompanionPhotosProbe.app; bundle and executable verified present, not installed or authorized by this handoff.
- Prior validation: 70 targeted backend tests and native Swift synthetic DSP test passed; 112 ms for two seconds of generated PCM signal, excluding acquisition/classification/ASR. No real personal speech processing or visual-throughput A/B verified.
- First audio bridge candidate bb474ea failed startup and rolled back; 4269477 fixes flat-layout rendering import and passed guarded deployment.
- Prior live recital discovery: 51 video references, five chapters, 1492.063328 seconds, 36 location-corroborated sources. Last validated zero eligible highlights and zero audio evidence. Event identity is a likely match, not independently established.

## Preserve outstanding local work

These paths were dirty at handoff; do not reset, overwrite, stash blindly, or recreate them from redacted checkpoint patches:

- agents/apple/Sources/AppleMediaAgent/ProbeApp.swift — native audio opt-in, empty-visual-claim polling, lease watchdog, Speech authorization controls. Compiled into staged app; not committed.
- blackbox-portable-dashboard.html — deployed local-first portal behavior, shared media cards, cinematic diagonal scene strips, chapter/event review, short/extended/full review, audio toggle, enrichment priority.
- bridge/Dockerfile.runtime-overlay and bridge/operator_auth.py — pending persistent, revocable operator sessions; not deployed.
- tests/test_commissioning.py — pending local-first portal behavior test corrections.
- tests/test_shared_media_delivery.py — mobile/desktop cinematic layout regressions.
- tests/test_operator_sessions.py — untracked persistent-session tests.

Handoff's source classification has rejected commits of several of these files. Respect the guard; a locally authorized Codex/operator review must resolve and commit the actual changes. Do not treat the hosted working-tree dashboard as reproducible from Git alone. Preserve unrelated work and verify the full suite before commissioning.

## Implemented architecture

Use the existing canonical asset/revision/authorization contract, SQLite, Qdrant, retrieval index, native PhotoKit agent, resource governor, recovery graph, and production engine. Speech and visual branches progress independently. No duplicate databases or encoder services.

- bridge/transcription.py: atomic speech receipts, validated segment publication and bounded recovery into existing text embedding space; NativeAudio owner-bound grants, epochs, leases, local-only 30s windows, retry and revocation.
- agents/apple/Sources/AppleMediaCore/AudioEvidence.swift: bounded 16 kHz PCM signal observations (RMS, zero crossings, eight Goertzel bands), optional SoundAnalysis, selective en-US on-device Speech, no cloud speech fallback.
- bridge/retrieval.py, progressive.py, recovery_graph.py: validated private speech retrieval, independent bounded recovery.
- bridge/discovery_plans.py and production.py: capture-session candidates, event enrichment priority, evidence-backed short/highlight plans, chronological chapter archive, recognized-speech provenance, acoustic boundary and coarse overlap candidates. Do not treat those candidates as verified musical continuity.
- Existing discovery_plans and compositions tables and creator-profiles-v1.json are foundations, not a complete channel memory.
- Existing dashboard cinematic component must be reused for all multi-scene presentations, with actual source-interval posters and progressive details, not generic portrait cards or new disconnected UIs.

## Owner's requested product outcome

Grouping and audio refine one another continuously. Use existing visual/time/context signals now, then incrementally admit speech and acoustic evidence to cross-date projects, events, topics, tutorials, stories, and production opportunities. Do not wait for full library hydration to deliver useful content.

Assets > Discoveries > Projects and related types must show meaningful project titles, evidence-based explanations, actual selected source thumbnails, intelligible editorial ordering, and embedded playback. For speech-led YouTube productions, form a narrative spine from complete authentic spoken passages, retrieve relevant A-roll and B-roll, maintain meaning and source timing, then propose distinct short/long formats. Music-led event productions preserve performances and avoid duplicate overlapping audio only when supported by alignment evidence. BlackBox outputs are independently useful stock intervals, with rights, quality, duplicate and metadata review; never automatically approve or upload family/private content.

Persist semantic evidence, project membership, channel knowledge, and revision-bound composition manifests. Media bytes, proxies and rendering intermediates belong in bounded ephemeral production workspaces. Deterministic identity must include source revisions, intervals, ordering, tracks, policy and render configuration. Reuse unchanged valid outputs, invalidate stale inputs, and clean up temporary derivatives. Export optional; preview within the app.

## Global editorial reasoning and recall

Keep the tool boundaries: Handoff MCP supplies engineering context; Companion should expose authorized media/editorial operations; BlackBox MCP reads existing synchronized portfolio, workspace, metadata and earnings. Do not repeatedly access the external portal for reasoning. An ordinary ChatGPT conversation or optional reasoner can orchestrate these tools without invoking Codex for routine editorial operations. Do not invent independent agents if tooling cannot instantiate them.

Add persistent channel/creator memory on existing contracts: verified published content and source lineage, potential content, project history, series/episodes, editorial choices, accepted/rejected scenes, production manifests and publication evidence. Separate observed publication from planned or proposed content. Recall prior usage and flag duplicate candidates, not automatically prohibit reuse. Creator profiles are not proof of actual publication history.

Proposed Companion MCP capabilities: search_media, search_speech, discover_projects, get_project_context, get_channel_memory, discover_content_opportunities, plan_storyline, select_scenes, align_dialogue_and_broll, create_composition, preview_composition, find_stock_candidates, recall_productions. Reuse existing authenticated endpoints, expose stable IDs/revisions and evidence references, bounded retrieval, explicit mutation approvals, and no secret leakage. These tool names are proposals; current Handoff and BlackBox tools do not implement this workflow.

## Next vertical slices (integrate continuously)

1. P0: resolve local source commit blockers with authorized review; validate and install the staged native agent without losing Photos access. Verify signing, runtime version, explicit local audio and separately authorized on-device Speech. Do not enable cloud acquisition implicitly. Confirm actual native receipts, speech vectors, and semantic query results.
2. P0: protect visual throughput: measure eligible visual backlog and rolling baseline (owner objective 7000 vectors/hour, not a verified sustained rate), compare with audio admitted; implement hysteresis, memory pressure and fair bounded scheduling, cooperative cancellation and shared acquisition reuse. Existing lane admits only after empty visual claim, one lease, 30s per lease, 60s per owner, thermal checks. Avoid starving audio forever or delaying vision; tune from measurements, not assumptions.
3. P0/P1: enrich project graph with validated cross-modal evidence; independent acoustic fingerprints, chroma, onset/tempo, temporal alignment and uncertainty; automatic event-member demand replenishment respecting cooldown, scope, fairness and consent. Separate no track, no words, unavailable and incomplete. Use real evidence to title projects/chapters; do not fabricate narratives.
4. P1: unify creator memory and editorial planning; produce source-backed project deliverables from existing visual evidence immediately, then upgrade to speech-driven sequencing. Persist reviewable editable manifests and separate dialogue and B-roll tracks. Preview precise source intervals with existing cinematic strips, including multi-chapter event playback; surface missing evidence rather than misleading placeholder edits.
5. P2: expose narrow editorial MCP operations, connect recall to channel-specific production planning, integrate web and Swift Intelligence Studio evidence/coverage and timeline views. Add independently useful YouTube and BlackBox proposals, no external publication without approval.
6. P3: idempotent preview/render pipeline and publication preparation. Verify actual browser/iPhone playback, audio continuity, source timing and destination rules. Use authorized ephemeral media retrieval and safe cleanup.

## Acceptance and release discipline

Use actual live catalog and a synthetic 51-recording fixture, the December 10 recital for event continuity, and a cross-date engineering project for speech-led video narrative. Prove real native audio receipt -> transcript -> persistent compatible embedding -> retrieval -> selected interval -> thumbnail -> embedded playback. Verify revocation, stale revision, deduplication, restart recovery, stop states, no unauthorized acquisition, no redundant work, bounded resource costs, and no loss of existing visual vectors. Validate genuine browser screenshots rather than only CSS classes. No claim of musical continuity without supported alignment or actual review.

Commit verified increments to main and push non-force; use guarded immutable bridge commissioning with rollback and preserved runtime state. Record actual deployed SHA/image, live counts, tests, and remaining blockers in Handoff. Keep credentials and private media out of documentation. This handoff is a documentation update, not a new runtime deployment.
