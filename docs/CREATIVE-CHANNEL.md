# Creative channel: Cut and Keep contract

## Compatibility-first product direction

Companion remains a source-referenced, incremental media intelligence and production system. A Cut is an additive presentation contract, not a replacement for retrieval, editorial profiles, private review, relationships, virtual clips, composition revisions, native playback or render admission.

Existing producer paths emit one or many source intervals into a common private Feed. A Keep stores the exact canonical Cut manifest in the persistent bridge database. A project is still an editable production revision; rendering and delivery retain their separate authority.

## Implemented vertical slice

- `GET /api/media/cuts/feed`: bounded projection of private destination review, saved current-evidence discoveries and current composition revisions. Kept exact manifest IDs are omitted; destination review pagination is independent of the limited narrative and composition lists.
- `POST /api/media/cuts/keep`: resolve the server-owned producer again, require the exact expected content digest, validate current source references, and insert an immutable JSON manifest. Repeated requests are idempotent. No client-supplied manifest is accepted.
- `GET /api/media/cuts/shelf`: list retained manifests, independently evaluate current source revision and registry availability, and preserve missing or changed sources without substitution. Original access is never asserted by reference availability.
- Assets > Discoveries > Your creative channel: common Cut presentation, ordered beat strip, source-by-source review using existing media cards, Keep and My Keeps. Existing discovery, private review and production views remain available.

The v1 manifest records a contract version, producer identity, title, director note, one or more exact integer-microsecond source intervals, source asset IDs and revisions, and available evidence/selection provenance. Composition Cuts retain the full immutable composition content including audio, captions, timeline and output settings. Unverified roles are explicitly unclassified. Destination proposals retain sampled evidence and unresolved clearance, not technical or creative quality assertions.

## Safety and persistence

The new routes use the existing operator authorization boundary. A Keep is a private database metadata write, never a source copy, scope designation, render, release, upload or publication. No change to PhotoKit access or indexing admission is required. The saved manifest is content-addressed independently from mutable availability states and its insertion timestamp. Retain and back up the persistent bridge database to protect Keeps; recipe retention does not ensure deleted originals or historical renderer binaries remain available.

## Second increment

The channel supports sequential source-interval playback using existing bounded browser previews, with explicit per-session cloud acquisition approval and cleanup. Fresh Capture projects recent UTC capture days and shared creator topics from current evidence. Story-role hypotheses are lexical evidence cues, not verified editorial judgments. Explicit reversible preferences are stored separately from immutable Keeps. Narrowing a beat in a non-composition Keep produces a new child Keep; parent recipes and other beats are unchanged. Composition timing remains under existing production controls.

## Third increment

The feed now applies bounded, profile-scoped reranking using explicit more/less preferences and shared descriptive terms. The score is a taste signal, not creative quality or confidence; candidates are never removed by it, and exact Cut identities remain unchanged. Later destination pages no longer repeat the first-page narrative and composition producers.

`GET /api/media/cuts/{parent_cut_id}/alternatives` returns up to eight distinct, current evidence-linked replacements with matching interval duration. `POST /api/media/cuts/replace` revalidates the selected alternative digest and stores a new child Keep, preserving all other beats and the original recipe. This is lexical descriptive retrieval, not vector similarity, verified continuous coverage or automatic source substitution. Composition edits remain governed by production timing contracts. The Shelf exposes alternate review and explicit replacement controls.

## Subsequent increments

Seamless composition playback, stronger semantic alternatives and ranking, daily/ambient channel delivery, historical runtime reproducibility and recovery/substitution for composition-specific settings require additional implementation. Existing native playback and production contracts should be reused, not bypassed. Do not score emotional reactions or rights from sparse frame evidence, and do not automatically grant permission to publish.

## Live commissioning — 2026-12-08

The source checkpoint `36193f6350ef5396a8d0edda59fa8125c9a2bc5a` was built using the verified offline overlay utility (job `c1286ed5ee514c299902707719e63b3f`), from the running image `sha256:10c04a4fde1c1b9dbb83b7c141d401f7ed021fb75f0b3572380d737e2196ffb6`. Candidate `sha256:dd23aeb1dd618ba45238dfd4d9b820028ed465eb9fc228d7559b3f3bc10bb817` verified all 21 source overlays, image configuration and import smoke tests. Guarded bridge-only cutover job `161e733d9e1449f4862bb326ac913acf` exited zero. It waited for the active sampling lease, preserved all 15,984 pre-cutover vector identities, 750 prepared-caption lineage identities and four queued/sampling job identities, the policy, activation, environment, mounts and other services. The previous compose override is retained as `prior-creative-channel-36193f6.yaml`. The runtime restart had a transient connection refusal; readiness recovered, maintenance was released.

The served dashboard SHA-256 matches the source manifest. Live authenticated probe `6ab0655108534816847cfc163e5fd45e` returned HTTP 200 for health (0.36 s), performance (0.37 s), Shelf (0.38 s; zero retained Cuts) and BlackBox Feed (7.93 s; 14 proposals, eight multi-beat; composition, destination review and discovery producers). An earlier post-cutover performance probe timed out; intermittent control-plane stalls are unresolved. The host encoder reported ready, MLX, caption capability and normal pressure. No new Photos permissions or original acquisitions were authorized. Native binary still predates the latest source, with the completed 66,010-reference discovery cursor and canonical updater path intact. Browser end-to-end playback, Keep with real media, caption throughput recovery and sustained acquisition coverage remain acceptance gates. Do not equate a successful API probe with those gates.

## Control-plane scalability increment

The live inventory at investigation contained 6,821 analysis jobs. SQLite EXPLAIN QUERY PLAN showed full scans for revision-specific completed-job lookup and active-state time range lookup, and an index scan for editorial profile filtering. Additive, idempotent schema indexes now cover `(asset_id, revision, state)`, `(state, updated)` and editorial `(profile, asset_id)`. Feed requests for six discoveries validate small ordered batches rather than enriching every saved plan. The full discovery view retains its prior semantics; stale prefixes are skipped and evidence is validated before a plan is returned. Query-plan and bounded-batch regressions protect these contracts. Actual production latency and acquisition throughput must be measured after a subsequent guarded deployment.

### Live optimization commissioning

Source `f0b31ef7a2be4cdd4909750aaf613d05631b5a40`; 436 Python tests and 180 subtests passed. Offline overlay job `ecb879475971458faed3485b1ee53877` produced image `sha256:cf482f44fa60ccdb1018ca19c89d284e287ab3926b47980e2c60b76fa72910ee`. Guarded cutover `5963d2fd83114bbd82cff0082935b58d` exited zero, preserving 15,984 vector IDs, 750 caption lineage IDs, four queued/sampling identities, zero existing Keeps, policy, activation, mounts, environment and other containers. Previous override retained at `prior-creative-latency-f0b31ef.yaml`. Startup transient connection refusal recovered; admission resumed. Probe `cbc45446070c412f91f17914750ee812` confirmed HTTP 200 health 0.116 s, performance 0.118 s, Shelf 0.119 s, and BlackBox Feed 0.373 s (14 Cuts), versus earlier 7.93 s. Both scheduler query plans use the new covering indexes. This is a point measurement, not a sustained throughput qualification.

Host log diagnostic job `7da572a8a51d48ac9830a0f615a44843` found 54 load-phase and 18 batch-phase RuntimeError markers and three older unclassified cleanup markers. Installed service, MLX provider and caption provider lag source: the installed versions lack visual weight suspension/reload, pressure recovery and partial caption handling. Host qualification baseline remains six 256-D vectors and the existing registered Standard LaunchAgent. No host files, cloud permissions or source access settings were modified in this increment; synthetic parity and caption commissioning remain outstanding. The source-local observation table was empty at audit, with 815 acquisition deferral records; source accessibility remains a separate hydration constraint.

### Host recovery attempt and acquisition deferral repair

Guarded host-only cutover job `c73eaa035a6e47c893638f637806761b` staged the source checkpoint `0352b217260328c6b027e9a703eab595650c6b80` in a separate local release. It preserved the registered model and qualification markers, video capability, Standard process type and prior launch registration. The candidate reached ready, but a six-frame synthetic caption request returned HTTP 503. The prior encoder was restored and verified ready, and maintenance admission was restored. No successful candidate commissioning or numerical parity is claimed. The diagnostic tail indicates batch-phase RuntimeError markers as well as older load failures; the exact synthetic failure cause is not established. The staged release and prior registration receipt remain available for investigation.

Added bounded direct generation for missing caption slots, without overwriting valid results or relaxing the normal-memory-pressure gate. The existing checkpoint, prompt digest and caption contract are retained. Direct fallback is limited to six attempts per worker and the worker deadline remains 75 seconds. Runtime qualification remains outstanding. Base and semantic reconciliation now distinguish exact revision/owner-bound local source acquisition deferrals from inference failures, retaining source cooldown and restoring the consumed inference attempt. No existing exhausted work is blindly reset and no network permission is granted. Other acquisition lanes and legacy retry exhaustion remain to be audited.

Catalog audit `aa386dfc6ef94596ade21693497c1434`: 17,065 video references, 48,954 image references, 15,984 vectors across 4,388 assets, 857 network-required acquisition deferrals, zero local-source observations and 18,131 prepared-cache rows (not all ready frames). These are observed counts, not evidence of complete semantic coverage.
