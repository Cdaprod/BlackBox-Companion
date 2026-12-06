# Build 9 — consolidated commissioning contract

Scope: P05/P06/P07a/P07b.1–4/P08a–d.3, existing bridge/dashboard and Apple Library Agent build 9. This document is a commissioning contract, not successful deployment evidence. Use the commit introducing this document or a later reviewed fix on main. No rendering, original export, Photos mutation, new services, dependencies, CI, broad inference or database reset. Preserve existing deployment configuration, private tokens, persistent discovery state and all media originals.

## 1. Establish baseline and test source

- Verify local checkout status and main HEAD; preserve unrelated/uncommitted work. Fast-forward only. Inspect installed macOS, SDK, current agent build and bridge deployment. Record versions and baseline index/discovery state without exposing private locators.
- Run targeted Python tests in the existing bridge environment, including composition/recipe/render/capability cases in test_native_agents.py, plus test_render_plan.py, test_render_request.py, test_media_preflight.py, test_capability_inspection.py, test_playback_plan.py, test_playback_sessions.py and test_native_metadata.py and test_metadata_observations.py (if present). Use existing applicable regression coverage, not new CI.
- Run node tests/test_composition_review.js, node tests/test_capability_polling.js and node tests/test_playback_controls.js.
- Compile/run Foundation-only Swift tests from the repository root:

```sh
swiftc -swift-version 5 agents/apple/Sources/AppleMediaCore/CapabilityContract.swift agents/apple/Tests/CapabilityContractTests.swift -o /tmp/companion-capability-tests
/tmp/companion-capability-tests
swiftc -swift-version 5 agents/apple/Sources/AppleMediaCore/PlaybackContract.swift agents/apple/Tests/PlaybackContractTests.swift -o /tmp/companion-playback-tests
/tmp/companion-playback-tests
```

Fix actual defects only. Record failing and passing evidence.

## 2. Deploy and build once

- Inspect existing compose configuration; use its normal bridge/dashboard deployment path. Preserve mounted registry, Qdrant and media/discovery state. No volume removal or new infrastructure.
- Verify HTTP startup, owner/native authentication, unauthorized-call rejection, private/no-store responses, no locator exposure and unchanged render blockers.
- If M01.1 is present, verify the owner-only GET /api/media/assets/{asset_id}/native-metadata?revision={expected_source_revision} on an authorized registered Photos asset. Check revision mismatch rejection, native/semantic/commercial authority separation, explicit not_collected states and absence of agent/local/cloud locators. No new Photos reads, shared MCP exposure or metadata writes.
- Build with agents/apple/build.sh. Confirm Apple-framework compilation, bundle build 9, signing and existing configuration. Relaunch with user present; verify Photos authorization (ad-hoc signing may require a new grant), persistent discovery-token reuse and normal sampling. Do not restart a completed baseline without documented need.
- Stop on unresolved build/startup failure. Do not claim commissioning or initiate media review until prerequisites pass.

## 3. Supervised functional acceptance

Use only owner-selected authorized recordings. No actual session is initiated by this document.

- Exercise trims, manual captions, immutable revision updates, SRT/VTT export and sampled-frame review. Verify prior revisions and originals unchanged. Sidecar text only, no media export.
- Prepare a personal render plan/request; check execution evidence; explicitly request one local capability inspection. Confirm measured scalar evidence, freshness, cancellation and unavailable/cloud-only behavior without a network-enabled fallback. Rendering must remain unauthorized.
- In Companion saved sequence review, check native sequence preparation, verify saved timeline and common-agent count, explicitly confirm and request native playback. Do not use unsaved edits. Verify queued/claimed/playing/completed telemetry against Mac UI. Browser must not stream media; no video output file.
- Review two or more local sources, distinct aspect ratios, a rotated source and a repeated interval. Verify contained canvas, correct cuts/order/duration, preserved audio and silent segment, remove-audio revision, timed captions at boundaries. Assess audio continuity and source-frame boundary accuracy separately; do not presume HDR/color fidelity.
- Test native play-once/stop, explicit browser cancellation during preparation and playback, expiry, connection loss, unavailable original, unsupported track layout, revision/authorization invalidation (safe synthetic equivalent where needed), duplicate request, reload/status recovery and ignored late telemetry. Confirm normal sampling resumes. Record actual cancellation latency and resource observations. Do not mutate originals to simulate failures.
- Validate mobile and desktop layouts, touch, overlapping controls and truthful unknown/failure status. Test ambiguous POST recovery without submitting a duplicate. Closing the panel or navigating away must stop browser polling, not cancel native work.
- Verify no network-enabled original retrieval, media export or render admission. All render/media-write/publication flags remain false. Agent completion is telemetry; only actual supervised review supports faithful-playback acceptance.

## 4. Exit

Record tested commit, build/SDK, commands/results, deployment identity, observed timings/resources, actual-media acceptance and explicit blocked/unverified cases in docs/IMPLEMENTATION-STATUS.md. Do not store private locators or media in logs/docs. Commit only necessary commissioning fixes directly to main after verifying branch lease. Stop before P08e; no final render approval or execution. P09 derivative registration, P10 destination preparation and native metadata projection/enrichment remain separate milestones.


## Addendum — M01.3 / source build 10

If commissioning at M01.3 or later, the native bundle source version is 10. Do not interpret this increment as passing build 9 acceptance: either commission the original build 9 baseline or execute every preceding build 9 criterion on the current build 10-or-later source. Record installed SDK/OS and compile-probe output, test the compatibility fallback and, only if publicly supported, extended metadata read access. Run the Foundation metadata regression: `swiftc -swift-version 5 agents/apple/Sources/AppleMediaCore/MetadataContract.swift agents/apple/Tests/MetadataContractTests.swift -o /tmp/companion-metadata-tests && /tmp/companion-metadata-tests`. With an owner-selected asset and exact current revision, request a narrow field scope using the authenticated observation API, verify empty/unsupported/unavailable/observed distinctions, cancellation/expiry and revision invalidation without editing Photos. No broad collection. Do not store actual private captions/keywords in commissioning logs. Verify normal sampling/playback/capability polling after observation. No writeback or rendering.


## Addendum — M01.4 inspector

Run `node tests/test_metadata_inspector.js` and verify the existing Assets card inspector on desktop and mobile. Check native registered facts, current semantic context and separately labeled commercial scope, without duplicating toolbars or altering preview cards. Opening the panel must not POST an observation. Select a narrow scope and explicitly confirm only on an owner-selected asset; verify observed false, empty, unsupported, unavailable, revision invalidation, five-minute expiry, status recovery after an ambiguous request, cancellation and late-response suppression on navigation/lock. Use synthetic fixtures for destructive or privacy-sensitive cases. Verify no collection outside selected scope, no media retrieval, no caption/keyword mutation, no shared MCP exposure, no rendering. Record actual build 10 SDK/OS and all prior build 9 acceptance evidence before P08e.


## Addendum — M02.1 semantic proposals

If present, run `python -m unittest discover -s tests -p test_metadata_proposals.py -v`. On a selected authorized existing asset, check the owner-only GET /api/media/assets/{asset_id}/metadata-proposal?revision={expected_source_revision} against current semantic evidence. Verify identity reproducibility, source revision mismatch, inactive operator context exclusion, bounded abstention, attribution and no model/media access or native/commercial changes. Do not edit originals or initiate broad inference to create fixtures; use synthetic records where needed. No render authorization, publication or Photos writeback. Build 10 must pass all previous build 9 criteria.


## Addendum — M02.2 metadata comparison

Run `python -m unittest discover -s tests -p test_metadata_comparison.py -v`, `node tests/test_metadata_comparison.js` and the existing inspector regression. Verify owner-only private/no-store comparison against an explicitly selected asset with fresh scoped caption/keyword evidence (or supported synthetic fixtures). Check preservation of nonempty captions, empty-only addition, unknown/unsupported blocking, case/Unicode/whitespace duplicate additions, retention of all existing terms and the 64-term cap. Verify no field selection by default, local-only preview, changed comparison identity and native expiry clear selections, failed recheck and navigation/lock remove evidence, unchanged identity retains selection within the bounded review window. Verify no POST from review controls, no new observation on comparison, no model/media access, no commercial or native modifications. Do not mutate Photos to manufacture a test. Build 10 must satisfy all earlier build 9 acceptance criteria before P08e.


## Addendum — M03.1 record-only field approval

Run `python -m unittest discover -s tests -p test_metadata_authorizations.py -v` and existing metadata regression. Verify new routes are owner-only and private/no-store, and POST returns 403 with the server recording setting absent/false. Use synthetic fixture only for recording-enabled tests: exact fresh comparison/native pins, explicit selected additions, caption preservation, keyword retention/dedup/capacity, expiry, cancellation, stale rejection, audit hashes and absence of native claim/execution routes. The opt-in records intent only; all execution/writeback/Photos mutation/render/publication flags must remain false. Do not enable production recording or mutate Photos during build 10 commissioning. All previous build 9 production acceptance criteria remain mandatory before rendering.


## Addendum — M03.2 native mutation contract (synthetic only)

Run `swiftc -swift-version 5 agents/apple/Sources/AppleMediaCore/MetadataMutationContract.swift agents/apple/Tests/MetadataMutationContractTests.swift -o /tmp/companion-mutation-tests && /tmp/companion-mutation-tests`. Check compile-only public SDK mutation probe output; normal build must never define COMPANION_PHOTOS_METADATA_MUTATION. Verify no native mutation claim route, no production caller, no execution grant issuance and unchanged M03.1 false execution flags. Exercise synthetic provider conflict, cancellation, uncertain completion, repeat rejection and exact verification only. Keep existing read-only native worker and build 10 acceptance unchanged. Actual Apple adapter typecheck, SDK availability, provider concurrency and cancellation timing remain unverified; no actual Photos mutation or opt-in build during this commissioning. A later separate execution gate must address non-atomic provider precondition, durable single-use grant consumption, existing worker reservation and post-mutation audit before any live test; live test requires explicit separate operator authorization. All build 9 production acceptance requirements remain mandatory before rendering.


## Addendum — M03.3 synthetic receipt reconciliation

Run `python -m unittest discover -s tests -p test_metadata_audit.py -v` and all existing metadata regressions. Exercise the isolated synthetic ledger only: reported match without independent verification, pre-submission rejection/conflict, uncertain completion, separate read identity and exact expected/actual field hashes, changed and unchanged post-revision, metadata conflict, expiry, duplicate receipt/verification rejection, durable reopen and capacity fail-closed. Verify recommendation to invalidate prior evidence on attempted handoff/conflict and refresh via normal discovery, never promote synthetic revision to registry authority. No runtime installer, agent route, grant issuance, native mutation dispatch, real Photos writes or production audit table creation. Do not enable M03.1 recording or dormant M03.2 mutation adapter as part of commissioning. Record all original build 9 acceptance evidence for build 10 and later before P08e. Live mutation requires separate explicit admission, SDK support, concurrency review, durable consumption, worker integration and actual post-read reconciliation; not part of this run.


## Addendum — V01 real-schema integration

Before deploying, run `python -m unittest discover -s tests -p 'test_metadata_schema_integration.py' -v` and `python -m unittest discover -s tests -p 'test_metadata_integration.py' -v` from a complete checkout, using disposable synthetic inventory databases only. The latter has not yet run in a full checkout. Verify local/cloud identity reassignment detaches only superseded same-agent references, preserves catalog/history, invalidates pending/completed metadata, retains independent agents, and persists terminal expiry after rejected late results. Verify actual retrieval/context writers, cached concept classification, owner-only metadata route chain, default denial and isolated audit without calling models or Photos. No production recording, mutation or rendering. All original build 9 acceptance criteria remain mandatory.


## Addendum — V02 Python/Swift interoperability

From repository root run `python -m unittest discover -s tests -p test_metadata_interop.py -v` and both existing Foundation metadata tests, then:

```bash
swiftc -swift-version 5 agents/apple/Sources/AppleMediaCore/MetadataContract.swift agents/apple/Sources/AppleMediaCore/MetadataMutationContract.swift agents/apple/Tests/MetadataInteropTests.swift -o /tmp/companion-metadata-interop-tests
/tmp/companion-metadata-interop-tests tests/fixtures/metadata_interop_v1.json
```

Verify exact UTF-8 preservation, distinct composed/decomposed values, scalar whitespace, strict integer/boolean/null types, byte boundaries, canonical plan binding bytes and rejection of altered encodings on the installed Apple runtime. Record actual runtime/Unicode behavior; fixture coverage is not exhaustive Unicode parity. Do not use actual Photos metadata to manufacture these tests. Preserve prior evidence digests and all execution gates. V01 full constructor suite still required. No production grant issuance, execution admission or actual writes; all build 9 acceptance criteria remain mandatory.
