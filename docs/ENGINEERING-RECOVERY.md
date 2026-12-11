# Engineering recovery — December 10, 2026

## Objective and baseline

Restore autonomous, useful current-revision intelligence growth while preserving
the catalog, evidence, pairing, permissions, original media, and unrelated edits.
The canonical checkout is `/Users/davidcannan/Projects/BlackBox-Companion`,
`https://github.com/Cdaprod/BlackBox-Companion.git`, branch `main`.
Initial local and fetched remote HEAD: `2e3480f05bcb10898ac387022c10f92a101f8762`.
The modified `dashboard-preview-with-clip.png` predates this work and is excluded.

Read-only measurements at Unix time 1796926904 (one-hour window ending then):

| Measure | Observed |
| --- | ---: |
| Discovered current native references | 66,063 |
| Images / videos | 48,996 / 17,067 |
| Eligible videos with evidence | 10,095 |
| Poster / description / sampled / summary facets | 6,630 / 5,431 / 3,465 / 921 |
| New poster / poster-description lineage in hour | 15 / 87 |
| New prepared captions / prepared summaries in hour | 0 / 0 |
| Analysis rows updated: completed / error / queued | 6 / 99 / 2 |
| Network jobs updated: completed / queued | 6 / 1 |
| Current duration-eligible network-dependent assets | 9,033 |
| Temporal jobs required by current 20-second-window policy | 85,152 |

Facets overlap. Hourly analysis counts are latest row states by `updated`, not an
append-only event history. Do not compare them as attempt counters across windows.
The six network completions are included in the six analysis completions.
Earlier in this investigation 28,269 non-null vectors were all synchronized:
L0 13,195; L1 585; L2 469; L3 14,020. Raw retrieval row counts include filename
metadata without vectors and must not be reported as vector counts.

9,437 source-network-required failure identities existed at another nearby
snapshot; 9,033 were current and duration-eligible. At the existing, explicitly
described 12 attempts/hour permission, 9,033 distinct sources require at least
752.75 hours (31.36 days) with perfect acquisition and continuous operation.
The native preference explicitly promises this rate and a two-minute maximum;
neither limit is broadened by this repair.

## Reproduced coordination defects and first repair

* A health response took 36.496 seconds although Docker reported healthy.
* Automatic cloud offer selection executes catalog SQL inside an async handler;
  a full read-only candidate replay took 5.986 seconds. Move the read phase to
  a worker thread; retain transaction-level admission and grant revalidation.
* Aggregate evidence invoked nested SQL twice per poster description. Reuse
  already-authorized parent cohorts and a pure immutable-payload validator.
  Preserve owner, revision, active context, source provider, vector-space,
  vector-size, input digest, producer, qualification and evidence identity checks.
* A budget interrupt inside a nested SQLite callback was wrapped as
  `OperationalError: user-defined function raised exception`, yielding HTTP 500
  and repeated coverage measurement failures. Track the actual progress-handler
  interruption to return the existing bounded-inspection error. Unrelated SQL
  failures remain errors.

Same production SQLite read snapshot, candidate modules loaded in an isolated
read-only process: coverage counts identical; baseline 1.447 seconds, candidate
1.118 / 1.016 / 1.115 seconds. Three complete candidate overview queries under
the existing two-second budget: 1.681 / 1.702 / 1.718 seconds. This is still a
narrow margin under contention, not proof of reliable UI behavior.

## Validation and release status

Isolated container based on the actual bridge image; no production volumes,
no network, read-only source mount and executable temporary test workspace.
Python suite: 501 passed, 180 subtests passed, one macOS-only test skipped.
The remaining Blender test initially lacked its docs fixture in the temporary
copy; rerun with the real read-only docs: 2 passed. Earlier harness failures
were read-only screenshot/bytecode paths, insufficient advertised cache capacity,
no-exec tmpfs and missing Playwright browser lookup; no product changes were
made to hide those failures. Existing system Chromium runs the browser tests.
Source syntax and `git diff --check` passed.

Release verification and source/remote identities are recorded below after
commissioning. No claim of complete library hydration or 7,000 vectors/hour.

First release: source `86ce2b3f18ee5ac03bc8fd091d1660b16b5d5185`, image
`sha256:0db891cc2c5e160e716d724a358334180e9b8714a1bddc25a62bf3037c2edeb2`.
Guarded bridge-only commissioning verified retention of 28,281 vectors, 753
caption lineage identities, 6,633 poster identities, 5,432 poster descriptions,
pending job identity, policy, activations, mounts, environment and other service
identities. Existing PhotoKit binary/signing and host encoder were unchanged.
The release receipt is private under `.runtime/mvge-caption-20261208/`.

## Second iteration: eliminate repeated priority scans

Read-only execution of ordinary semantic candidate selection exceeded 30
seconds. `EXPLAIN QUERY PLAN` identified the historical-priority subquery
using the state/time index, scanning completed jobs for each candidate asset.
The saved-clip priority also scanned all 1,111 JSON clip records per candidate.
Neither was inference, media acquisition or a slow Qdrant query.

Add `(asset_id,state,revision)` for historical analysis lookup, and a partial
JSON expression index for valid saved clip source/revision identities. The clip
expressions must explicitly carry TEXT affinity; without it SQLite scans the
expression index instead of searching it when joined to TEXT source identities.
Keep malformed historical clip rows stored but exclude them from priority hints.
The bounded-VM regression caught this affinity problem during implementation.

Production records copied only into connection-local temporary tables, with
the new indexes: full semantic selection 0.275 / 0.243 / 0.228 seconds; both
historical and clip subqueries independently verified as index SEARCH plans.
Replay holds owner references eligible regardless of heartbeat to measure the
full workload rather than an artificially empty stale-agent result. No
persistent production database changes occurred in these benchmarks.

Cloud selection also joined materialized eligible and flag cohorts with an
unindexed nested loop. Carry existing source columns through the authoritative
flags CTE and select directly. Same-snapshot full selection replay: 8.296
seconds before; 1.110 / 1.225 / 1.394 seconds after, with identical chosen
source. Only replay rate/active-work probes were bypassed to exercise the
expensive branch; production rate, active-work and authorization checks remain.

Second release: source `141ebb27ca4abcc45e4ae97ece73ce5caa2c643a`, image
`sha256:8f449453e66973676f5eb0767f7e2e744892c5cad2b8cef0661f57105fc8b97d`.
Guarded commissioning retained 28,290 vectors and existing lineage, policy,
activations, jobs and service isolation. Both new indexes were independently
observed in the live saved SQLite schema. Native heartbeat age: 0.515 seconds.
The long drain was an outstanding native sampling lease, which expired normally;
no forced job cancellation or evidence deletion was used.

Actual native-authenticated HTTP verification: three selected-evidence requests
returned 200 with real embeddings in 0.267 / 0.014 / 0.014 seconds and no-store.
Three aggregate requests still exceeded the two-second SQLite budget and
returned bounded errors. The read-only microbenchmark did not establish
aggregate UI reliability; further recovery is required.

## Third iteration: retain already-acquired cloud derivatives

Successful consented cloud samples were rejected by `PreparedMedia.frames`
solely because the job used network acquisition. This discarded the inputs
needed by the existing prepared-caption and sampled-summary workers. Their
recovery routes could repeatedly run successfully without finding new work.

Permit the existing private derivative cache to retain these already-accepted
three-frame samples, only with the enabled prepared-media policy, an exact
persisted job payload, active source/owner/revision, the explicit v1 retry
marker, a finite unexpired grant and the existing 120-second source limit.
This does not create a source request, retain originals, populate the transient
source-sharing queue or expand download permissions/rate/duration. Existing
source revocation and revision invalidation apply to the cached derivatives.

Integration regression exercises actual consented lease claim and frame
acceptance, forged/expired/missing grants, revoked owner, inference failure,
retained derivatives, no additional analysis job, and revision invalidation.
Full isolated suite: **504 passed, 180 subtests passed, one macOS-only skip**.
That skipped native Swift context test independently passed on macOS (seven
assertions). Production caption/summary publication from this repair remains
an explicit release-verification requirement, not a synthetic test claim.

## Fourth iteration: actual aggregate HTTP recovery

Profiling the remaining live overview failure measured 2.238 seconds, including
0.507 seconds rebuilding the poster cohort already materialized in the first
statement. Remove that second catalog query: poster counts and projection
identities now come from the same authoritative statement as coverage.
Same-snapshot replay: 2.084 seconds before; 1.197 / 1.119 / 1.130 seconds after;
coverage facets and all poster counters identical. A trace regression requires
exactly one poster-cohort statement. Remove the unused duplicate query helper.

The aggregate route now has a five-second SQLite budget, matching the existing
coverage collector and providing contention headroom inside the unchanged
25-second native HTTP deadline. Selected evidence retains its two-second SQL
and eight-second native HTTP deadlines. Budget failures remain bounded 503s;
unexpected SQL faults are not disguised as empty telemetry.
Focused native/inspection/preparation/summary regression: 122 passed.

## Fifth iteration: measured model residency contention

Bridge `231a4d254c62d2cc3c6708c3a84f4c92a0d696f2` was commissioned as image
`sha256:f351f35040eb5c05ca5ab06636d940322b05b11d8b7cba2ab9e3ba40ee1f4f90`.
The existing native application visibly loaded Studio Activity coverage.
Native authenticated overview HTTP: 200 in 1.845 / 2.027 / 2.030 seconds;
selected evidence: 200 in 0.024 / 0.019 / 0.023 seconds. All no-store.
Health: 0.116 / 0.117 seconds. Search: five results, no degraded reason,
0.239 seconds first request and 0.137 seconds repeated (not model-cold boot).
All 28,308 current active vectors passed dimension/finite/norm checks; twelve
points across three spaces independently matched Qdrant payloads and vectors.

Live PhotoKit UI counts: 48,997 images and 17,072 videos, total 66,069.
The backend had 66,063 registered references. Its older completed full-scan
checkpoint still says 66,010; incremental discoveries are not reflected in that
historical checkpoint total. The exact reason six visible references are not
registered remains unverified (native discovery excludes invalid dimensions,
zero-duration videos and other invalid metadata). Do not substitute eligible
video totals when calculating the actual Photos image count.

Fixed-window observation then found no new captions/summaries despite healthy
control planes. Host logs identified repeated caption model load/batch errors.
The poster-description worker misclassified every HTTP 503 as admission busy,
masking inference failures as error-free deferrals. Distinguish the explicit
busy/pressure responses from generic inference failure; the latter must drive
error metrics, batch reduction and bounded backoff.

Controlled synthetic isolation (same pinned model, prompt and runtime):

* Resident visual host present: caption load failed with `host_pressure`,
  measured warning state; no inference under elevated pressure.
* Existing visual host temporarily stopped: 3/3 valid synthetic captions,
  3.538 seconds inference, 5.442 seconds including model load, normal pressure.
  Original LaunchAgent, capabilities and bridge admission restored afterward.

The initial diagnostic incorrectly used the legacy registration interpreter;
it failed before loading MLX. The service intentionally re-execs its configured
isolated MLX environment. The corrected experiment used that exact interpreter;
this was not registration drift or evidence of model failure.

Candidate consolidation reuses the exclusive inference process after releasing
visual weights, rather than adding a second Python/Metal runtime. Caption
weights are released on every exit. Preserve pinned producer, qualification,
spaces, prompt, pressure guards and the existing inference semaphore. A bounded
75-second watchdog exits a wedged inference process; the already configured
KeepAlive LaunchAgent restarts it. The bridge owns durable jobs and evidence.
The release preflight now requires that supervision and committed host source.
No new daemon, scheduler, model, port, permission or dependency.

Tests cover hard termination of a real deliberately stuck subprocess, watchdog
cancellation, no duplicate termination, lossless input object reuse, identity
validation and inference-failure/busy classification. Local macOS host HTTP and
release regressions: 23 passed. Candidate runtime commissioning remains required;
the single-model synthetic experiment alone is not a production release proof.

The next full isolated suite passed **506 tests and 180 subtests** (one
macOS-only skip). Three completed consented cloud acquisitions and a fourth
running acquisition were independently observed with retained current frame
derivatives after the cache repair. This verifies acquisition-to-cache behavior;
caption/summary publication still awaited the residency repair.

## Delivered engine and operating artifacts

Host release `.runtime/releases/encoder-caption-recovery-fb81414e74ba` is
verified, sourced from `961b7fcab0512516a5b87c50c264b5448ca5e56a`.
Seven synthetic captions and repeated bidirectional residency transitions
passed under normal pressure. Visual/query/sequence cosines versus existing
qualified spaces: 0.9999379 / 0.9999801 / 1.0000001; repeated visual 0.9999379.
Bridge image for that source:
`sha256:86a5f8f6880b59dd0f505487aa2bbe08e095c4a3e9ace52ca924c6cedcab81ff`.
No native binary, signing identity or Photos permission was replaced.

Fixed interval **1796930635.170–1796930941.966**, 306.796 seconds:

| Stage | New current records or completed sources | Short-window hourly equivalent |
| --- | ---: | ---: |
| Cached captions (frame and poster descriptions) | 33 | 387 |
| Cached sampled summaries | 3 | 35 |
| Completed local analysis sources | 0 | 0 |
| Completed cloud analysis sources | 1 | 11.7 |
| Visual vectors | 3 | 35 |
| Temporal vectors | 0 | 0 |
| All current vectors / synchronized | 39 / 39 | 458 |

These categories overlap; do not sum them as independent knowledge. Sources
count distinct asset/revision completions, not every acquisition attempt.
No current vector was retired during the interval. Coverage rose by one
sampled source, three summarized sources and 24 poster descriptions. Summary
coverage reached **928**, up from 921 at investigation start. Zero caption,
poster-description or summary worker errors; normal pressure throughout;
observed native heartbeat ages 0.99–10.03 seconds. This is a five-minute
observation, not a sustained-hour benchmark or proof of 7,000 meaningful/h.

The nine-frame production caption batch measured 4.209 seconds inference and
8.249 seconds through publication. That is approximately 7,699 captions/h
inference-only or 3,928/h active-batch publication capacity, before scheduling
and source delays. The observed whole-engine rate was 458 current records/h.
At 9,033 cloud-dependent eligible sources, the 12/hour consent remains a
31.36-day acquisition lower bound; full-library completion has no established
finite ETA while inaccessible/out-of-policy sources and temporal gaps remain.

The final scoped-query refactor starts owned-job reads from eligible source
revisions, restricts caption/summary validation to that source cohort and checks
the three cached timestamp slots together. Same production read snapshot:
72 individual checks took 6.360 seconds; 24 equivalent bulk checks took
0.086 / 0.065 seconds, with exact result and aggregate coverage parity.
Unrelated-history work is bounded in a 5,000-job regression. Full isolated
suite: 508 passed, 180 subtests passed, one macOS-only skip; the corresponding
native Swift test passed separately. The operating launcher passed shell
syntax, configured-origin and installed-app checks.

Use `Open Companion.command` and `docs/USING-COMPANION.md` when this chat is
offline. They use the existing shared engine and installed releases, not a
second scheduler or a fresh checkout.

Actual Chrome verification found a remaining access blocker:
`ERR_CERT_AUTHORITY_INVALID` for the existing Caddy HTTPS certificate. No
warning was bypassed or trust store changed. The public Companion CA has been
exported to ignored `.blackbox/companion-root.crt` for explicit owner approval.
Native UI, native authenticated APIs, backend search and isolated browser flows
were verified; authenticated live browser acceptance remains gated by trust.

All three retained recovery branches and both detached worktree commits were
verified as ancestors of current main; they contain no unintegrated commits.
They remain untouched. The pre-existing modified dashboard screenshot remains
excluded from source commits.

## Completion and outstanding investigation

Completion must be based on authorized current source revisions and validated
evidence, not raw vector totals or successful worker invocations. Track each
eligible source's visual samples, admitted descriptions, sampled summary and
policy-required temporal windows; explicitly account for denied, inaccessible,
failed, stale and stopped work. Existing automatic policy excludes images.
Do not silently treat those 48,996 images as processed or grant new image work.

The historical 180,000-vector target is not an authoritative denominator:
the active temporal policy alone expects 85,152 jobs, with different outputs
for visual and semantic work and conditional change evidence. Count actual
missing evidence requirements before calculating a completion ETA.

Qdrant contains persisted points with zero HNSW-indexed vectors and healthy
optimizers. Its 10,000 threshold is **kilobytes per segment**, not collection
point count: https://qdrant.tech/documentation/operations/optimizer/ . Inspect
segment distribution before calling this corruption or rebuilding collections.
A historical two-dimensional test-space collection is also present; establish
its provenance and reachability without deleting data speculatively.

Continue profiling synchronous scheduling queries, acquisition/retention
boundaries and real publication rates separately for cached evidence, local
sources, cloud sources, visual encoding, captions, temporal work and sync.
The aggregate inspection SQL budget is now five seconds; native HTTP remains
25 seconds. Confirmed, bounded cloud acquisitions now retain their existing
accepted frame derivatives under the prepared-media policy and exact grant
validation described above.

## Recovered MLX performance and remaining scheduling gap

Bridge source `52a75d14ee020efddc21b8ecd06896469b3df642` was commissioned
with verified image
`sha256:af7fd34748750693d4414326bea7378e12f2266442b03421b240a5a41b1a5c74`.
Its receipt retained all 28,590 vectors, restored normal admission and preserved
the existing activation and indexing policies. Health measured 0.116 seconds;
host ready, normal memory pressure. Host source remains `961b7fc` above.

Historical receipts corroborate the operator's compute benchmarks:

| Scope | Measured work and time | Hourly equivalent | Publication? |
| --- | --- | ---: | --- |
| Warm MLX HTTP visual | 6 images / 3.059 s | 7,061 | No |
| Warm staged visual | 6 images / 3.01435 s | 7,166 | No |
| Real-frame caption qualification | 24 captions / 11.19281 s | 7,719 | No |
| Real-catalog staging compute | 144 candidates / 68.466 s | 7,572 | No |
| Real-catalog staging wall time | 144 candidates / 127.594 s | 4,063 | No |

The local qualification receipt independently retains six real visual inputs,
3.60328 s MLX versus 59.68947 s reference, minimum cosine 0.9999343, query
0.9999801 and sequence 0.9999601. The private caption review retains 24 valid
captions, 22/24 same-cohort top-one matches; this is producer qualification,
not human truth. Private captions, identifiers and vectors remain outside Git.
See the dated receipts in `COMPANION-CONVERGENCE-AND-HYDRATION.md` for job IDs.
The supplied 4,320 and 1,651 rates have not yet been independently matched to
their exact historical observation intervals.

After the scoped-query release, an actual nine-frame production caption run
reported 3.81875 s inference and 8.30787 s through publication: approximately
8,484/h compute and 3,900/h active-batch publication. These are batch capacity,
not sustained system throughput. No encoder checkpoint, visual token budget,
embedding space or mathematical implementation was changed.

A separate confirmed restriction capped poster descriptions at three frames,
despite using the same qualified caption service with physical batches of 12.
The next increment retains a three-frame start, grows 3 → 6 → 12 only after
three complete publications at each size, and resets to one on failure with
the existing bounded backoff. All exact-derivative, source-revision, consent,
stopped-state and publication rechecks remain. Batch timing is now reported
alongside publication counts. A regression publishes 39 unique authorized
descriptions through the complete growth sequence, rejects 13-frame requests,
checks every lineage and proves no media acquisition jobs were created.
Full isolated suite: 509 passed, one macOS-only skip, 180 subtests passed.

Recovery refs retained: `recovery/local-progress-b717f50596d4`,
`recovery/native-update-eb83f963c76b`, `recovery/reconciled-34f96a367f18`.
Linked detached worktrees at `c855020` and `dce4585` remain untouched.


## Continued production recovery after Codex handoff

Canonical checkout was clean at `2f1842da80173bb1d142ade0d4fb040dfb32e266`
(the Studio and baseline scheduler changes). Previous deployed image remains
`sha256:bab7877f6eb4304e255e65118f591a67877ac11c2966909b0ac932d6c3279fef`.

Read-only production observation, Unix time 1796934942: 29,991 non-null vectors,
zero pending synchronization; L0 14,767, L1 585, L2 469, L3 14,170.
Current video coverage: 10,298/17,067 with evidence, 6,806 poster, 6,806
description, 3,492 sampled, 941 summary. Approximately one hour earlier,
description coverage was 5,578 (growth 1,228 in roughly 60 minutes). These
are coverage facets, not a sustained vector benchmark. Native heartbeat 2s.
Retained automatic cloud jobs: 38 completed, 3 errors, 1 expired consent.
Temporal completed jobs remained 2,584; 10,098 source-network-required
failure identities included 4,767 repeat attempts and 4,083 due records.

### Exact short-window cloud visual reuse

All 38 completed cloud jobs had short sources and accepted direct perception,
but temporal perception slot zero remained pending. Thirty-seven had
retry-pending baseline progress; one had no baseline progress. The existing
whole-window visual reuse required an indexed local baseline and explicitly
excluded network acquisition. The revised existing recovery path admits only
completed consented cloud jobs with recorded v1 consent, finite expiry at or
after recorded completion, exact whole-source fractions, compatible space,
current authorized source and three active visual records. No extra acquisition,
inference, duplicate vector or overwrite of stopped temporal work is permitted.
A bounded keyset sweep now includes those completed cloud jobs even without
indexed baseline progress. Read-only replay of the exact candidate SQL on
production selected 38 qualified cloud jobs in 0.6121 seconds. This is
eligibility verification, not a claim that production has linked them yet.

Commit `614d01ebf0430fd664b450fdb4d167669b864161`; full Python suite 514
passed, 180 subtests passed, four deprecation warnings. Candidate image
`sha256:579f5d759859c0fe19abb7b0e9bc7125bfb5290d01bdc4dcd12a8fcee1fc0ec8`
passed guarded read-only preflight with 29,998 vectors retained and two
outstanding jobs. This candidate has not been commissioned.

### Temporal admission responsiveness and source-state protection

Read-only production SQL timings: seeding 0.195s, visual selection 0.2478s,
semantic selection 0.2183s. The previous async temporal scheduler executed
these catalog reads and reconciliation on the HTTP event loop. Move them
to a shielded worker, release reconciliation/seed writer transaction before
ranking, and reserve only after the selection returns. Recheck policy snapshot,
current source revision, eligible online owner, cooldown, media scope, and
current temporal job state before reservation. Pass expected revision to
native analysis. Cancellation during selection must not leave a starting lease.

Bound temporal and baseline reservation writer waits to 250ms, deferring
rather than masking unexpected database errors. Baseline reservation also
rechecks current source availability, explicit frontier stops and pending
work and only updates eligible retry rows; stopped/indexed rows cannot be
overwritten after selection. Regressions exercise worker responsiveness,
policy changes, cancellation, concurrent stops and actual competing SQLite
writer locks. Focused scheduler suite 59 passed; full suite job
`9a6fb69420e64ca1a83a7004b571b3e4` completed: 518 passed, 180 subtests
passed, four deprecation warnings, zero failures (104.95s).

Remaining bottleneck: cloud acquisition rate is still bounded by existing
consent; production has nearly exhausted description backfill over existing
poster evidence. Temporal understanding remains a separate gap. A read-only
observation found 20 short assets with active prepared-summary lineage and
pending or absent temporal understanding. Evaluate exact timestamp,
producer, parent evidence and scope contracts before any semantic interval
projection or job reconciliation; do not fabricate a completed native
analysis. No changes to cloud permissions, policy, model or vector spaces.

Final read-only observation at 1796935675: 30,046 synchronized vectors,
10,318 videos with evidence, 6,823 posters and 6,823 poster descriptions,
3,495 sampled and 945 summarized videos; 41 completed cloud acquisitions,
heartbeat 5s. Temporal jobs: 2,584 completed, 79,641 pending, 2,925 retry
pending, 11 review required, 6 failed, 1 queued. The pending release has not
yet affected these counts.

## Native library retrieval increment — December 11

Source `e67ea7da4a02a147618e73fbbade064df74037e3` is pushed and its
bridge image `sha256:c550aee755a2ba7d79759cc8afe6bf442032817144af39397ccb636679054989`
is deployed with 31,037 vectors retained. Full isolated Python suite: 519
passed, one macOS-specific skip, 180 subtests passed. Swift built and linked.
Native search now routes the existing text and shared visual spaces, fuses
ranks (not cosine values), preserves scoped authorization and lineage checks,
and falls back with a degraded indicator when visual inference is busy.
Sixteen representative natural-language requests each returned authorized hits
from both routes in a short production check (107–608 ms); this verifies routing,
not semantic relevance or supported metadata/temporal interpretation. Search is
bounded to 50 evidence hits and 20 visual candidates; date and duration filters
are not implemented. Sequence relevance remains unvalidated.

Native changes reuse the existing grid/list and Studio selection, but the new
ad-hoc-signed build lost existing Photos access upon relaunch. The prior bundle
was restored and visibly showed 17,127 authorized videos and a live bridge
connection. The new build remains at `~/Library/Application Support/BlackBoxCompanion/agent-search-e67ea7d.app`;
it is not the installed running app. End-to-end UI search/playback and relevance
verification remain outstanding. A stable signing identity or explicit renewed
Photos authorization is needed before replacing the working bundle.

The owner-approved local Caddy CA is trusted in the user keychain. Chrome reached
Companion's sign-in screen without a certificate warning; authenticated web
flows remain unverified. The previous host inference release remains unchanged.

## December 11 runtime verification and remaining work

The installed and running Mac app binary now has the same SHA-256 as the
staged `agent-search-e67ea7d.app`, showing the local update installed the
search build. Photos access was present and the library displayed 17,127 videos.
A native search for a holiday band recital returned 29 recordings from 50
evidence hits, including relevant recordings and unrelated holiday results.
Selecting a relevant recording updated the inspector, playback advanced, and
Studio received matching evidence. This verifies a specific path, not search
precision or the requested event-cluster acceptance criteria.

Four selected recent video revisions each had one current
`source_network_required` failure from local-only sampling. Their observed
next local reprobes ranged from approximately 78 minutes to five hours.
PhotoKit's network-required response does not prove permanent unavailability.
A separate selected video played through the user-initiated preview path, which
allows Apple-managed network access; that does not establish local availability
for automatic sampling. The current fixed first network reprobe is six hours.
Recency-aware scheduling, truthful retry progress, event-level inference and
invalidation remain to be designed and verified against the existing contracts.

The web operator login handler clears the password after POST success before
confirming the cookie via `/auth/operator/check`; the polling function can
return early if another poll is in flight. These are code-level hypotheses for
the reported loop, not a reproduced root cause. The saved password is separately
stored and cannot be derived from configuration. Preserve credentials and
reproduce the failure in a controlled browser session before releasing a fix.

The running bridge remains source `e67ea7d`, image
`sha256:c550aee755a2ba7d79759cc8afe6bf442032817144af39397ccb636679054989`.
Maintenance is off and the encoder reported ready with normal memory pressure.
The native app is ad-hoc signed and no valid code-signing identity is installed;
future rebuilds can trigger renewed Photos authorization. Existing trust and
catalog data were preserved. Product-wide commissioning, authenticated browser
acceptance, retrieval precision, full event reasoning and lifecycle repairs
remain outstanding.

## Verified operator-session repair

Source `4f082bb0eb028839c5c322da78f3b4c962634b9b` serializes authentication
refresh callers onto one promise. Login waits any prior refresh, verifies the
cookie independently, and completes app initialization before clearing the
password. Cookie rejection and session expiry produce actionable visible errors.
Enrollment uses the same session check; logout drains an in-flight refresh.
No credential, session duration, cookie security attribute or database changed.

Browser regressions reproduced two failures against the old source (silent
cookie rejection and expiry) and passed against the candidate. Combined focused
browser/onboarding check: four passed. An actual Chromium instance over the
configured HTTPS origin validated the CA, persisted a valid owner-minted cookie,
initialized the authenticated app, and recovered to sign-in after cookie removal.
This does not test the owner's unknown saved password. Live HTTPS checks returned
200 for valid-session verification/status/inventory and 401 for an invalid cookie.
The original reason for production cookie rejection remains unproven.

Caddy had served older bytes from its bind mount despite canonical source updates.
Restarting the existing Caddy container remounted the page, with unchanged image,
configuration and volumes. The hosted page SHA now matches the committed source.
Bridge remains source e67ea7d; native app and model releases were not changed.
M2–M4 remain active work, not delivered by this authentication increment.

## Recent-source recovery — consolidated processing increment

Source `8bfc4fcd558737a06aee19c0f8b4ea5a22befb86` is deployed as image
`sha256:08576848df0b4cfbc198a140d6d3f4cdab7e47c459caa5f8bcb3c92f87b57edd`.
523 Python tests and 180 subtests passed, one macOS-only skip. The release
retained all 31,113 existing vectors and activation policies.

Recent captures (48 hours, excluding future timestamps) receive bounded
local-only reprobes at 5 minutes, 30 minutes and 2 hours, then the established
historical backoff. The existing controller reconciles up to 128 current,
owned revisions once per minute, using recorded failure time, preserving attempts
and stopped work. Production candidate selection found 55 revisions in 150ms.
All four investigated recent recordings subsequently had eligible reprobe
deadlines rather than future multi-hour deferrals. Acquisition completion is
not established by this observation. Heartbeat age 4.6s, encoder ready,
maintenance false, zero pending vector sync at verification.

Inspection now exposes acquisition reason, attempt count and retry eligibility.
Existing recent-priority/fairness and cloud consent limits remain in force.
No model, native binary, Photos grant, original download or database was added.
Next: observe actual retry recovery, render the existing retry fields in both
interfaces, and extend existing RelationshipLedger session candidates with
query-time contextual expansion. Event intelligence and delivery are unfinished.

## Bounded demand-driven hydration

Source `58caf7c55fb97e8fd5139ac37ec8845313856852` is deployed as bridge image
`sha256:d6167635d4bccae8a0e70746793dfa5d6aa508f48154b27dac2b7eeaafadebbd`.
526 tests and 180 subtests passed, one platform skip; Swift built and linked.
The existing controller accepts an expiring, owner/revision-bound hint for up to
128 recordings per owner. Repeated interactions use maximum strength, not an
accumulating score. Search hints last five minutes; explicit interest lasts
thirty. Submitted searches offer at most three recordings with independent
text/visual semantic support; metadata and weak single-route hits do not qualify.
Demand receives at most one turn in four in existing base/semantic selection.
All original policy, cooldown, source and reservation checks remain. Cached
caption gaps use the existing bounded priority queue and publication validation.

The scoped interest HTTP endpoint recorded a live recital-reference request in
24ms. Existing Studio inspection also records interest. Performance API includes
retained demand count, poster TTFI and direct sampled-understanding timestamp
latency, with pending/unmeasured counts; pre-existing observations count as zero.
This is a bounded cohort, not a whole-library metric or proof of improvement.
The initial live cohort had two requests, one existing poster and no observed
direct-understanding timing. Sustained demand-to-publication improvement is not
yet verified. Raw counters must not substitute for this acceptance.

Native select/play signals and 15-second active-result context refresh compiled,
but the commissioned ad-hoc build did not retain Photos authorization. The
previous authorized bundle was restored and visibly showed 17,127 videos and
bridge connectivity. New native artifact remains locally at
`~/Library/Application Support/BlackBoxCompanion/agent-demand-58caf7c.app`.
Thus native select/play hooks and progressive refresh are staged, not delivered.
Search/Studio server-side hints are active with the existing native application.
No credentials, grants, models, source data or vectors were replaced. The bridge
cutover retained 31,169 vectors. Event-member expansion, browser interaction
signals, event reasoning and integrated delivery remain unfinished; extend
existing RelationshipLedger rather than introducing a parallel graph or worker.
