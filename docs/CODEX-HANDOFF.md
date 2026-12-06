## Local integration closeout — 2026-12-06 (current authority)

Objective: complete the authorized offline release-candidate integration; actual-media production acceptance remains separate. Reconciled clean local main `7181da7` with all 55 upstream commits through `8b592b64b7f2485578c43da9bf7cdbab51b50230` using a fast-forward. No unpublished source changes were discarded. Verified code milestone: `868011b31c1bb31600b1050712e86cefc58c80e0` (pushed, `[skip ci]`). This checkpoint supersedes historical source-only verification limitations below where explicitly tested.

Implemented: relationship discovery now requires supporting concept samples inside the selected source interval; read reconciliation also checks interval boundaries and strict cached timestamp lists. Cached boolean/string/nonfinite timestamps cannot masquerade as numeric evidence. Existing embeddings, observations and source records are not rewritten. Two real-runtime regression cases reproduced failures before correction; they instantiate NativeAgents/Runtime with the actual production DDL in temporary SQLite, rather than extracting method bodies. The older discovery fixture now supplies realistic selection bounds.

### Executable acceptance evidence

| Subsystem | Offline evidence / readiness |
| --- | --- |
| Registry, revisions, discovery, reuse and indexing policies | Actual Runtime/NativeAgents synthetic SQLite tests pass, including delta preservation, unchanged discovery reuse, video-first policy and existing-vector concept backfill. Live change-history commissioning is not repeated. |
| Search, cards, previews, privacy and interval state | Actual API tests pass for operator scope, revision-pinned storyboards/previews, context refresh, relevance and deduplication. No real Photos frames were requested. |
| Relationships and compositions | Actual module tests pass for interval evidence, private/nonexclusive relationships, revision binding, ordered edits, trims, captions and saved revisions. No invented transcript or continuity claim. |
| Render preparation / P08e | Actual production API and synthetic producer-chain tests pass for immutable plans, request lifecycle, read-only media preflight, conflict/denial and producer interoperability. Execution authority remains denied. |
| P09 / P10 | Actual pure lineage/deliverable modules pass synthetic producer interoperability and canonical identity tests. These are draft contracts, not registered rendered files or downloadable videos. |
| Browser | Existing Playwright tests pass on the standalone HTML using synthetic fixtures: desktop/mobile navigation, local synthetic clip metadata editing, saved workspace/template behavior, inventory pagination and failure/onboarding states. All five JavaScript suites pass. Screenshots visually inspected; test-generated tracked screenshots restored, not shipped. Composition-specific visual commissioning remains unverified. |
| Native | Dependency-free Swift package compiles in `/tmp/companion-closeout-swift-build`, with no install, app launch or Photos access. All five Foundation suites pass: capability, playback, metadata observation, mutation contract using a fake provider, and Python/Swift metadata fixture interoperability. |

Complete checkout Python regression: **255 passed, 172 subtests passed**, 3 upstream httpx upload deprecation warnings, 22.63 s on final source. The 55-case actual native/backend integration file is included in this total. All existing `tests/test_*.js` scripts passed. Separate actual pure producer/P09/P10 runs: 5/18/13 tests passed (also included in Python total).

Reproduction history: 2 actual-runtime failures before the fix; the first complete suite then found two reduced discovery fixtures missing interval bounds (253 passed / 2 failed). Final complete suite passed after fixture correction. The first native package compile reported a source-mtime change during compilation; an unchanged-source retry linked successfully in 5.03 s. Swift 5 mode still emits Sendable/main-actor migration warnings; Swift 6 migration is an enhancement, not claimed complete.

Reproducible local Python command (no installation):
```sh
PORTAL_BROWSER_ENABLED=false METADATA_BACKEND=legacy INVENTORY_DB=/tmp/companion-closeout-final.sqlite3 .venv/bin/python -c "import sys;sys.path.append('.blackbox/perception-venv/lib/python3.13/site-packages');import pytest;raise SystemExit(pytest.main(['-q','--tb=short','-p','no:cacheprovider','tests']))"
```
The existing main venv lacks Pillow; the command appends the existing same-Python perception environment as a fallback, preserving main-venv precedence. No dependencies were installed. Test logs: `.blackbox/closeout-final.log`, `closeout-js.log`, `closeout-swift.log`, `closeout-metadata-swift.log`, `closeout-swift-build.log` (local ignored diagnostics).

### Remaining work and authority

- Reachable reproduced defects from this closeout: corrected; available local regression passes. No deployment or live-product certification implied.
- Commissioning dependencies: separately verified Photos authorization; current native build/OS commissioning; exact source/revision selection and original-quality access; bounded explicit playback grant; separate rendering approval and configured output storage; real output validation, canonical registration/reindexing and video download. No production grant issuance, live media read, render, actual-media export, publication or production database write was performed.
- Product acceptance remains **open** for actual BlackBox and multi-source personal rendered deliverables. P09/P10 synthetic manifests must never satisfy actual-media acceptance. Runtime adoption of these draft contracts and rendered/downloadable artifacts must be verified under the separate execution gate; no renderer was enabled here.
- Resource evidence: tests use temporary SQLite and synthetic media. No live RSS/cache/WAL/vector measurements were collected, and historical production resource measurements below are not current readings. No new persistent media caches or services introduced. Native output stayed in `/tmp`.
- Enhancements deferred: Swift 6 concurrency migration, additional visual polish and broad performance optimization. No new model, vocabulary or indexing experiment.

Exact continuation: commission the existing review/preflight path on explicitly authorized source revisions, keeping build 9/10 and M03 gates denied until their exact prerequisites pass. Verify source-aware composition review, then separately authorize and demonstrate the actual render → validate → register → download path for both release workflows. Do not rerun full discovery, regenerate existing embeddings or interpret these synthetic tests as a grant. Current local/offline code has no known failing regression; further live acceptance is blocked by the current explicit commissioning restrictions.

No `.github` workflow files changed or CI/Actions invoked. Native installation, production configuration, databases, credentials and running services were left unchanged.

# Codex handoff — consolidated build 10 commissioning

**State:** Source implementation through M03.3; live build 10 commissioning pending.
**Baseline source checkpoint:** `77a527978dee302c23015e3ac5e06436ae7b4d63` (main).
**Repository:** Cdaprod/BlackBox-Companion.

This file is the entry point for a new local Codex session. It is not a record of successful commissioning. Read the latest main HEAD and subsequent checkpoints before acting; the baseline above is a minimum reviewed source reference, not a directive to reset the checkout.

## Start a new Codex session with this instruction

Read docs/CODEX-HANDOFF.md, docs/BUILD-9-COMMISSIONING.md, docs/IMPLEMENTATION-STATUS.md and docs/NATIVE-METADATA-CONTRACT.md in the existing BlackBox Companion checkout. Commission the latest reviewed main source on the existing MacBook deployment, retaining every build 9 acceptance requirement for build 10 or later. Run targeted portable regressions first; fix actual integration defects only. Preserve unrelated local changes, existing configuration, registry, credentials, persistent discovery/indexing state and all original media. Use the existing deployment and build path; rebuild the native agent once after source checks where feasible. Verify actual authorized media behavior, record results and commit necessary fixes directly to main after verifying its current HEAD. Stop before P08e rendering admission and production metadata writeback. Do not enable mutation or approval recording in production.

## Authoritative acceptance documents

- [Consolidated build 9/10 commissioning contract](BUILD-9-COMMISSIONING.md): complete acceptance procedures, including metadata addenda.
- [Implementation status](IMPLEMENTATION-STATUS.md): subsequent source checkpoints, test evidence and open issues.
- [Native metadata contract](NATIVE-METADATA-CONTRACT.md): metadata authority, scope, lifecycle, approval and synthetic execution/audit boundaries.
- [Release acceptance](RELEASE-ACCEPTANCE.md): final stock and personal production demonstrations, not yet satisfied.

## Local Codex responsibilities

1. Inspect local repository status, installed macOS/SDK, current native agent, deployed bridge/dashboard and persistent discovery baseline. Fast-forward only when safe; never discard local changes.
2. Run the targeted Python, JavaScript and Foundation Swift regressions listed in the commissioning contract. Confirm actual test filenames and prerequisites in the checkout. Distinguish portable tests from full integration tests.
3. Correct reproducible source/SDK/HTTP integration defects without architectural redesign. Keep existing dependencies and CI unchanged.
4. Use the current deployment configuration and native build script. Preserve database volumes, Qdrant/index state, pairing and discovery tokens. Do not reset or broadly reindex.
5. Verify signing, Photos authorization, persistent discovery resumption and normal sampling. Verify supervised native sequence playback, captions/audio/transforms, cancellation, capability inspection and render preflight. No final rendering.
6. Verify scoped read-only native metadata observation, inspector, semantic proposals and comparison using only owner-selected authorized assets. Confirm actual SDK availability; unsupported is a valid result, not empty. Test private/no-store owner endpoints and truthful status. No broad collection or private value logging.
7. Exercise M03 approval, executor and audit contracts with synthetic fixtures only. Keep production recording disabled and never define COMPANION_PHOTOS_METADATA_MUTATION. No production execution grants, dispatch or mutation.
8. Record tested commit, installed/deployed versions, commands, regression results, actual acceptance evidence, unresolved blockers and any changes in IMPLEMENTATION-STATUS.md. Commit necessary fixes directly to main when safe.
9. Stop before rendering or live metadata writeback admission. Record explicit pass/fail/not-tested results; source tests alone do not establish acceptance.

## Parallel GitHub development

ChatGPT can continue source-level work without using the MacBook's Codex allowance. Prioritize actual-schema integration regressions and cross-component consistency over adding new features to uncommissioned code. The immediate candidate is a metadata integration hardening pass: verify real registry schema and route installation, observation invalidation, proposal evidence/provenance, comparison/approval pinning, browser lifecycle and isolated audit boundaries. Reproduce defects before correcting them; test real existing schema rather than relying solely on simplified fixtures. No production changes or new infrastructure.

Other safe work includes offline regression/contract fixtures, documenting and testing Python/Swift normalization and plan-binding parity, and designing a fail-closed render admission contract with synthetic fixtures only. These are candidates, not permission to execute or bypass gates. Do not convert approval records into live mutation authority, connect the dormant adapter, implement a live dispatch path or initiate rendering while commissioning is outstanding. Actual P08e execution and production metadata writeback require separate admission and explicit operator authorization.

## Stop conditions

Unresolved Apple framework compilation, missing authorization, unexpected registry changes, failed actual-media playback, unresolved privacy/integration defects, or incomplete required acceptance evidence block the affected milestone. No new services, broad inference, database resets, original export, Photos mutation, rendering, publication, infrastructure or CI during this commissioning run. Do not treat a successful synthetic receipt, source commit or provider telemetry as proof of a live operation.


## V01 continuation

Source-level integration hardening reproduced and fixed ambiguous local reference aliasing and terminal metadata expiry rollback. Existing legacy ambiguity fails closed until authorized discovery repairs the reference; catalog history remains. See latest IMPLEMENTATION-STATUS entry for exact scope and test evidence. Before deployment, execute the full-constructor `python -m unittest discover -s tests -p 'test_metadata_integration.py' -v` (not yet run in a complete checkout), then `python -m unittest discover -s tests -p 'test_*metadata*.py' -v`. The separate schema suite and existing portable metadata tests passed in the isolated environment; full runtime acceptance has not. Next parallel source candidate: V02 Python/Swift interoperability fixtures, keeping all execution flags false. Do not commission live rendering or metadata mutation from source tests.


## V02 continuation

Shared Python/Swift metadata interoperability fixture and canonical disconnected plan binding are implemented; 37 isolated Python methods and three Foundation-only Swift executables passed on Linux. Before local deployment, run the V02 commands in IMPLEMENTATION-STATUS.md and BUILD-9-COMMISSIONING.md using the installed Apple SDK/Foundation runtime, plus the pending V01 full-constructor suite. Record actual Unicode/runtime discrepancies and do not silently normalize preserved values. Canonical plan bytes are not grants; no production caller or issuance added. Existing server hashes unchanged. Do not enable metadata recording/mutation or render execution. Next parallel source candidate V03 browser lifecycle integration hardening.


## V03 continuation (source checkpoint)

V03 browser inspector lifecycle and comparison fixes plus extended Node standalone regression entrypoints are documented in IMPLEMENTATION-STATUS.md. Four reproduced baseline failures were corrected: unpaired surrogate acceptance, late aborted observation response, late aborted comparison response and changed comparison evidence under an unchanged comparison_id. Scoped 401 handling closes the inspector; revised card context identity invalidates review on changes. These expanded scripts passed a JS V8 Node-compatible harness, NOT an actual Node CLI or live browser commissioning. Locally run `node tests/test_metadata_inspector.js && node tests/test_metadata_comparison.js`, remaining browser suites, V01 full-constructor integration and V02 Apple SDK/Foundation tests. Source-level V03 work does not commission the installed app or admit P08e rendering or production metadata writeback. Preserve existing gates and default-denied authority.

Next safe source milestone: V04 cross-component revision and evidence invalidation against real schemas, with all production gates preserved.

## V04 — source-level cross-component revision reconciliation

Checkpoint parent: `c55c19850afff4e5a590cc16421faf58f6a63c1e`. Availability is now restricted to unrevoked native agents whose reference revision matches the authoritative media asset revision. Search duration hydration rejects stale/revoked references and conflicting current values rather than choosing an arbitrary historical native payload. Rebuildable cached semantic relationships require two current source revisions, matching saved virtual selections, active evidence nodes and the exact label/time support used to infer each shared concept. Historical retrieval evidence, cached relationship provenance and immutable composition records are never deleted by the new read path.

Added `tests/test_revision_reconciliation.py`, which extracts production constructor DDL and the actual source methods with AST into an isolated SQLite runtime. The isolated three-case SQLite smoke run on 2026-12-05 completed successfully in the available Python tool; it tested source-derived availability/duration SQL plus relationship validation scenarios, **not** the repository test suite. The new source-pinned regression file still requires an independent checkout execution (`python -m unittest discover -s tests -p test_revision_reconciliation.py -v`). The GitHub connector cannot execute commands in the private checkout, so mark this as a source checkpoint, **not commissioned**. All build 9/10 acceptance gates, Photos protections, operator approval requirements, render admission and production-mutation prohibitions remain intact. Do not claim production runtime or SDK evidence.

### V04 follow-up verification boundary

After `24fe7cbc09e7b623634313bed59dbafe57ac15dd`, add guarded native JSON extraction and malformed semantic-candidate rejection, plus two regression cases. A local Python 3 SQLite reproduction of seven cases passed with production DDL and transcribed matching method bodies. Run `python -m unittest discover -s tests -p test_revision_reconciliation.py -v` against the actual checkout as the next independent validation step. Do not treat the isolated reproduction as full checkout integration or deployment acceptance. All previous commissioning and production safety gates remain intact.

## P08e read-only admission preparation checkpoint

A separate owner-authenticated `render-admission` GET now exposes read-only, deterministic blocked admission conditions using already-supported render-request and media-preflight snapshots. It does not create approval, grant tokens, leases, jobs or output and never authorizes rendering. Validate with `python -m unittest discover -s tests -p test_render_admission.py -v` and existing preflight/routes in the actual checkout. Seven isolated Python unit cases were executed on the pure source before commit; this is **not** a macOS commissioning result. Retain all original-access, capability, approval and execution commissioning gates; do not enable render execution on the basis of this contract.

P08e assessment identity refinement: require unique source revision identities and include them in the deterministic assessment hash. Nine isolated source-contract Python cases pass. No grant or approval is created; local checkout tests and commissioning remain outstanding.

## P09 synthetic derivative draft checkpoint (bbf171b9)

Standalone `bridge/derivative_lineage.py` and `tests/test_derivative_lineage.py` provide deterministic, content-addressed *unregistered* derivative lineage drafts. Source binding includes current asset revisions, saved selections, recipe revisions and content hashes, exact source intervals, composition content hash, plan/request IDs, and a synthetic output fingerprint. No output is created or verified. The synthetic-only SQLite table is never installed in the runtime. Immutable UPDATE/DELETE triggers protect its staged test records; replay is idempotent and a conflicting stored payload fails closed. Drafts explicitly refuse approval, media-written, artifact-verified and publication states. No routes or jobs reference this module.

Evidence: `python -m unittest discover -s tests -p test_derivative_lineage.py -v` executed in isolated portable local workspace: 13/13 passing. Exact executed local Git blob identities were checked against the committed sources: 14ba7670ed4884087bf6d599f910538fd49fcecb and 872a4613d99ed9c6e8e5c5307907473ecbde81ce. V04 isolated SQLite harness previously passed 7/7; P08e portable assessment passed 9/9. These do NOT establish full private-checkout regression, native macOS commissioning, Photos access or actual production acceptance.

Next safe source-only milestone: P10 destination/deliverable specification with immutable, default-denied export manifest contracts, synthetic fixtures and no external upload/publish/download implementation. Continue from verified main, preserve all build 9/10, M03 authority and original-media protections; avoid live deployment, render, Photos mutation, new CI, infrastructure, dependencies or production grants.

## Source-only P09/P10 complete for synthetic contract preparation

Latest implementation: `defc6219d7ca6eef92ae16c7f19790da4afb1689`, based on P09 `bbf171b9`, P09 validation `d90485b` and P10 `25a3572`. The P09 module creates unregistered, immutable source/plan/request-bound derivative candidate drafts; the P10 module creates permanently blocked personal-studio metadata/video/optional-caption deliverable *review manifests*. Neither is installed in production constructors or routes, and neither validates a real rendered file or authorizes a render, registration, download, FTP transfer or marketplace submission. No stock destination is supported by this personal-composition contract.

Verified portable test command: `cd /mnt/data/p09 && python -m unittest discover -s tests -p 'test_*.py' -q` — **28/28 passed** (16 P09, 12 P10). Committed Git blob identities match locally executed versions: P09 module `f0c55d98885f564816fad4ddee67c676e7f76163`, P09 tests `6be4bfaf15fef6e6ad4b8c1866a81c4a813d2587`; P10 module `573fef78f4d4611e3395166a5af7a8bbd098c212`, P10 tests `ae1355ee6b4bfd7d9aae5e1b5b4bc8bea02c9af4`. Previous V04 isolated SQLite 7/7 and P08e pure contract 9/9 were independently executed.

**Commissioning is not complete.** No full authenticated checkout/Apple SDK integration pass, native Photos original reading, renderer readiness, artifact integrity verification, deployed application preflight, rights clearance or deliverable demonstration has been performed. Keep all build 9/10 and M03 default-denied gates. Do not infer authorization or register synthetic artifacts in production. The next useful execution requires the existing operator-controlled MacBook commissioning environment; until then, only further independent portable contract verification or integration-test repair is safe. Preserve unrelated live state. No new infrastructure, CI, dependencies, live deployment, Photos access, mutation or production grants.

## Integration hardening — nested scalar identity

Reproduced acceptance of a nested boolean schema version in the exact committed P09 source using Python. P09/P10 now compare canonical serialized records instead of Python structural equality, preventing nested bool/int and float/int aliases. Added two regression methods. Local portable suite executed 30 tests, all passed; all four source/test Git blob hashes matched the executed files. Full checkout and commissioning remain unverified; no production authority changed.

## Producer digest interoperability

Reproduced Plan identity mismatch with a Unicode caption using the render_plan.digest serialization algorithm against exact prior P09 source. P09 now uses producer-compatible ASCII-escaped JSON for upstream plan/request identity verification while preserving existing derivative draft identity serialization. Portable P09/P10 suite: 31 tests passed, zero failures. Executed modified blob hashes: 59f1120d4701dbabec4538861a498a4fb563f785 and 0997c6c39bb54e815861c1930b477693ed056913. This regression uses the producer digest algorithm, not full producer execution or checkout integration. V04/P08e and commissioning remain outstanding; no authority changes.

## P08e snapshot/producer interoperability checkpoint (no CI)

The verified read-only path now uses a single SQLite snapshot: `production.media_preflight(revision,return_request=True)` returns the same request payload read to generate the preflight, and `production.render_admission` passes that pair to `assess_admission` without reopening `render_request`. The public media-preflight API remains unchanged (default false). Stored request status reads are revalidated against `build_render_request`, including canonical JSON scalar identities; invalid or superseded requests remain default-denied.

New portable tests: `tests/test_producer_pipeline_contract.py` (5 cases calling actual pure P08e/P09/P10 producer chain), `tests/test_render_admission_snapshot.py` (7 source-method SQLite cases, including two pre-patch defects and cancelled/current-revision gates). Local execution with existing P09/P10 suites: `python -m unittest discover -s tests -p 'test_*.py' -q` in the local reconstructed environment: 43/43 passed. Independent V04 isolated SQLite runner: 7/7 passed. Independent original P08e pure tests: 9/9 passed. Actual modified Production method bodies matched Git blob identities 19a540e1424da567837b93d9fccd305084238655, 8b2358f06df2a31135eb0e5b49f4fb4d4c67ffa0, 6c1afe06e00c9d781f4c1e6b10ea9cc0694f6394. The producer copies used in the tests matched the GitHub versions by blob SHA. No full private checkout service/native runtime or macOS commissioning has yet been executed. Preserve all build 9/10 gates; no production execution or output authorization. GitHub commit uses `[skip ci]`, with no CI configuration/workflow invocation.

Next: independently run full relevant source-pinned test discovery against the authorized MacBook checkout, address remaining V04 cross-component revision/race cases, and validate read-only preflight against actual existing registry schemas without acquiring any Photos or mutation grants. Do not loosen default-denied contracts.

## Latest V04 native duration scalar hardening — no CI

Source commit `672569d5b68714ad943d6f4e499997e890659a82` protects retrieval duration hydration from bool/string/nonpositive/invalid JSON values, retaining current asset-revision and non-revoked-agent reconciliation. Production SQL is verified in the executable local SQLite reconstruction (8/8 tests), with new AST source-pinned regression in `tests/test_revision_reconciliation.py`. Original independent P08e 9/9 and P09/P10 plus producer/snapshot harness 43/43 also passed in this turn. Full authenticated checkout, macOS original access, deployed service, CI, and all commissioning checks remain unverified. New commits use `[skip ci]`; no CI invocation/workflow modification, execution grants, Photos mutation, rendering, publishing, deployment, dependencies or infrastructure. Keep build 9/10 default-denied gates.

## V04/P08e follow-up: same-snapshot relationships and malformed-request conflicts (no CI)

Verified main implementation commits: `5e4f0f54604b3cda460dc9354f83e5c2fc03febb` (V04) and `1506badfde9e1c2632364c030570443b040f2c37` (P08e). V04 read-only `Production.relationships` now starts a SQLite read transaction and requires unique, nonblank string concepts plus explicit finite numeric evidence timestamps (no missing=0, boolean=1). Existing stale source/active context checks remain intact. The three newly reproduced malformed relationship fixtures failed before correction; an additional source test observes `BEGIN` before relational evidence queries. Portable SQL/AST analog ran 12/12; exact executed `relationships` method body SHA equals Git blob `774969114e7bf03bc0b4887482586c5f9ca4a0aa`.

P08e `Production.media_preflight` rejects nonobject, absent spec, inactive or incomplete saved preparation payloads with `ValueError` (HTTP 409 by existing route) instead of uncaught KeyError/TypeError (HTTP 500). Source-pinned fixture reproduces four malformed saved request shapes. Updated original AST method matched the locally executed body blob `8a8c2f0baed984a73ea6e46a4f0b70e471b05025`; portable suites: P08e/P09/P10/producer/snapshot **44/44**, V04 **12/12**, original P08e **9/9**, 65 total independently executed cases.

Still not a full checkout or live test. Continue read-only hardening against actual production DDL and router requests; keep all commissioning gates closed, do not access Photos or native media, make any production mutations, grant execution, install CI/dependencies, or deploy. Git commits use `[skip ci]`; no workflow changes or CI dispatch requested.

## Follow-up checkpoint — V04 source discovery and native registry consistency (no CI)

Latest code commits: `a13c90b922d9096294ae5f36f6ff7ee61e4ac2fe` (malformed/inactive concept discovery); `2d10e1d482db7a9becc13682b56655c4756be6a5` (safe original-agent cache parsing); `1ac755d90340a2b706500d01d601b4ecfd264918` (authoritative composition row identity); `1e7d9479a0da284c4771e231ae7b5a1c9b8100c9` (close synthetic SQLite test connections). `Production.discover_related` now skips malformed cached JSON, invalid concepts/timestamps and revoked context evidence before producing relationship suggestions. `bridge/native_reference.py` restricts native metadata to structurally valid JSON objects; `render_plan.eligible_video_reference`, `Production._render_plan` and `Production.media_preflight` exclude corrupt native rows and fast-representation caches without claiming original-media readiness. `Production.composition` and `_render_plan` refuse saved payloads attempting to override SQLite-owned composition/revision identity or reserved execution status fields.

Prepatch portable regression reproduced 4 failures and 5 errors from the 7-case discovery suite, plus 2 failures and 4 errors from the 5-case native-reference suite. Final local source-pinned tests: `cd /mnt/data/p09 && python -W error::ResourceWarning -m unittest discover -s tests -p 'test_*.py' -q` — **64/64 passed**. Independent previous V04 standalone SQLite regression: **8/8**. Exact Git blob matches: `discover_related` method 6bebabfd2d208ddef9e05dee94f71b2a619e45ea; `_render_plan` d19ebedd971eede070fd3c6380082e1d0d96812b; `media_preflight` f2c0d5ac67c3778e57ed887ea7c7aba438292f30; `composition` 8209d8f676fe18c8a01b44d0af83b6247fe56e01. Verified full-file hashes in IMPLEMENTATION-STATUS.md. These are reconstructed methods with portable synthetic SQLite and inert stubs, **not** a full authenticated repository checkout or production native evidence.

Next authorized safe work: source-driven DDL/route integration regression against production constructor schemas, strict relationship temporal evidence provenance and comparison against actual video interval boundaries, complete offline regression harness execution in the authenticated checkout when available, and proper output validation/authorization commissioning separately. Preserve all build 9/10 and M03 gates; **never** interpret synthetic artifact/deliverable/Photos source data as authorization. No CI workflow creation/modification/invocation, deployments, Photos access/mutations, production SQLite writes, render execution, publication, grants, new dependencies or infrastructure. Commits use `[skip ci]`. Report actual test evidence and remote HEAD, not implied runtime acceptance.
