# Editorial intelligence completion register

Updated 2026-12-11. Continuation through Handoff, without invoking Codex. This register is an acceptance plan, not a declaration of completion. Refer to docs/MULTIMODAL-EDITORIAL-HANDOFF.md and current Handoff checkpoint for architecture and release details. All checks must be based on current runtime evidence.

| ID | Status at baseline | Completion test |
|---|---|---|
| INF-01 | Verified | Immutable dashboard serves exact release bytes, TLS and auth preserved; repeat upgrade without truncation. |
| INF-02 | Partial | Authorized local commits for ProbeApp.swift, dashboard HTML and browser tests; build clean checkout and reproduce deployed artifacts. |
| AUD-01 | Blocked on signing | Install fallback-enabled signed native agent via interactive macOS session; verify signature, Photos access, audio and separate Speech permissions and live runtime identity. |
| AUD-02 | Partial | Local-only acquisition produces real bounded acoustic receipts; respect shared cooldown, revocation, no-track/no-words distinctions. |
| AUD-03 | Partial | Real recognized speech -> canonical receipt -> compatible persistent vector -> nonlexical retrieval; verify with actual authorized footage, not mocked embeddings. |
| AUD-04 | Partial | Calibrated acoustic fingerprints/chroma/onset/tempo and overlap alignment; validate against known overlapping performances, preserve uncertainty. |
| AUD-05 | Outstanding | Actual event review preserves complete musical passages and avoids duplicated overlapping audio only on verified alignment. |
| PERF-01 | Partial | Measure eligible backlog, visual throughput, memory pressure, audio admission and cancellation; benchmark before/after, no unbounded concurrency or starvation. Target 7000 vectors/hour is an aspiration, not measured throughput. |
| DISC-01 | Partial | Automatic multimodal grouping across dates, incremental membership refinement, stable identities, evidence-backed titles and chapter boundaries. Existing typed saved query groups are available. |
| DISC-02 | Partial | Demand-driven enrichment replenishment bounded by policy/cooldowns; verify event coverage improves without repeated acquisition. |
| EDIT-01 | Partial | Build speech-led review plans with exact passage timestamps, independent dialogue, base picture and candidate B-roll tracks; no unsupported continuity. |
| EDIT-02 | Partial | Persist editable multitrack revisions with deterministic identity, source/receipt revalidation, explicit edit approvals. |
| EDIT-03 | Partial | Implement bounded synchronized multitrack preview and render execution, ephemeral acquisition, safe cleanup, restart recovery, A/V sync and source interval fidelity. |
| EDIT-04 | Partial | Distinct destination policies, aspect, quality and rights review, personal/YouTube long/short and independent stock clips; verify real deliverables, no automatic publishing. |
| UI-01 | Partial | Web and Swift show ordered real interval posters, track plans, evidence details, playback and production recall; verify on iPhone and Mac, not just fixtures. |
| MEM-01 | Partial | Existing profiles, cached BlackBox history and saved project/draft recall work. Add durable source-linked publication observations, editorial decisions, content series, deduplication and candidate recall. |
| MEM-02 | Blocked on external evidence | Import or connect verified YouTube/Facebook publication history with explicit authorization; never infer publication from a profile or draft. |
| MCP-01 | Partial | Existing operator and scoped read-only editorial tools registered on server; verify actual connected ChatGPT plugin tool discovery, permissions and end-to-end plan/recall. |
| MCP-02 | Outstanding | Evidence-backed agentic storyline selection, bounded orchestration and review handoff across Companion/Handoff/BlackBox; no routine Codex sessions. |
| QA-01 | Partial | Full regression and actual source-backed acceptance: Dec 10 recital, cross-date engineering project, authorized speech example, distinct stock candidate. Record exact deployed revision, retained evidence and unresolved blockers. |

## Execution order

1. Keep existing hydration running; resolve native signing and local availability with owner participation. Independently measure actual memory and throughput constraints.
2. Deliver EDIT-01 with existing evidence; proceed to EDIT-02 and EDIT-03 only with exact source/track contracts and authorization. Never pass unimplemented overlay tracks to sequential renderer.
3. Advance grouping, event enrichment and acoustic alignment, using actual evidence and explicit missing states.
4. Complete creator memory, UI delivery and MCP integration using existing canonical SQLite/Qdrant/PhotoKit contracts. No parallel pipeline.
5. Commission actual deliverables and close QA-01 only after live tests. Keep private media private and public publication separately approved.

## Baseline

Latest verified deployed bridge d8f533947aced04017f4815f0cba830ff4ce45b1: 31,697 persistent vectors, zero pending synchronization, zero genuine speech records, one authorized audio agent, 17 blocked and 22 retry-pending audio chunks, one claimed. Seven creator profiles, one saved group, zero saved composition drafts, 59 cached submitted BlackBox videos, manual sync. Native agent still previous build. Three existing dirty files must be preserved. These counts are a dated observation and must be refreshed before release.

## EDIT-01 increment

Implemented a deterministic, private track review projection over current validated project plans. Exact recognized speech intervals form a dialogue spine with source-picture records. Distinct observed visual intervals with at least two shared concrete terms may become muted candidate B-roll overlays, bounded by the passage duration. Point-frame windows are excluded from overlays. No speech yields a visual-only sequential review and explicit missing-speech blocker. The proposal never claims verified semantic alignment, continuity or render readiness. `GET /api/media/relationships/collections/{key}/tracks?profile=...` and operator MCP `plan_editorial_tracks` expose this contract. Existing sequential composition and renderer contracts remain unchanged. EDIT-01 remains partial pending real speech evidence and review UI; EDIT-02/03 remain outstanding.

## EDIT-02 increment

Implemented an independent review-draft registry in the existing SQLite production database. Stable draft identity pins a validated track plan; immutable revision identity includes its parent and content. Explicit confirmation is required. B-roll candidates may be removed or repositioned within the same supported full dialogue passage, without changing the source interval or dialogue. Reject unknown/duplicate overlays, out-of-passage timing, stale expected revisions, invalidated source evidence, and tampered content. Identical retries return the same revision. HTTP POST/GET `/api/media/relationships/collections/{key}/track-drafts`, GET `/api/media/editorial/track-drafts/{draft_id}`, and private operator MCP `save_editorial_track_draft` / `recall_editorial_track_drafts` expose the review contract. This is not an executable composition schema: no existing sequential renderer or playback route consumes it. EDIT-02 remains partial pending UI editing and actual speech-backed review; EDIT-03 remains outstanding.

## DISC-01 expanded source discovery increment

Added bounded asset-diverse expansion over existing FTS and retrieval evidence (600 additional indexed records, at most 650 combined hits, up to 50 distinct candidate recordings). Exact query concepts still require grounding in qualified current source evidence. Prepared poster descriptions and sampled-frame summaries may establish candidate membership after lineage validation, but never a fabricated continuous interval. Supplement qualified members with other validated timed observations from that same source; prioritize sources with review intervals. Authenticated saved-group expansion GET/POST `/api/media/relationships/collections/{key}/expand` with exact reviewed expansion identity; distinct saved variant preserves original narrow project. Operator-only `expand_editorial_project` previews expansion without mutation. Web Find more recordings / Save expanded project and source-diverse cinematic previews separate membership-only evidence from time intervals. New search also supports explicit `expand=true`. The existing single-composition executor remains capped at 12 scenes; multi-chapter planning and execution beyond that cap remain outstanding. Tests cover a two-recording seed expanded to 16 sources (14 timed, 2 membership-only), duplicates, stale and unsupported sources, preserved original project, and browser preview/save. DISC-01 and UI-01 remain partial until automatic refinement, live playback and broader source coverage are verified.

## DISC-02 project-driven enrichment increment

Saving an explicitly reviewed expansion now submits at most 12 missing-timeline recordings as expiring hints to the existing intelligence scheduler. An authenticated POST to `/api/media/relationships/collections/{key}/interest` recomputes current candidate evidence and replenishes eligible demand without replacing the saved group. Operator MCP `prioritize_editorial_project` requires explicit confirmation and is absent from the shared read-only surface. GET expansion stays read-only. Already active hints are not refreshed, stopped work is skipped, paused indexing and disabled enrichment are respected, and current revision, authorized owner, video-only and screen-media scope checks precede admission. Existing acquisition and resource policies still determine execution; no new pipeline, cloud grant, media acquisition or job is created by this operation.

Targeted isolated regression: 25 passed, one browser test deselected, one existing dependency deprecation warning. This verifies actual SQLite demand entries, authentication, repeat suppression, stopped state, disabled policy, current source discovery and MCP registration. DISC-02 remains partial until live scheduler processing and increasing timed evidence are observed; automatic ongoing reconciliation of saved projects and multichapter planning remain unfinished. This increment does not close any full acceptance criterion by itself.

### Release readiness follow-up

First guarded cutover of `82a8fbf` timed out waiting for authenticated health on both the candidate and the rollback. Independent post-rollback verification established the prior image `sha256:7bea48da8a0666d9e15325e1012a18e87408063437e29c6cf76f7623829e6b06` running, authenticated API reachable, maintenance false, and retained counts of 31,862 vectors, 1,434 caption lineage records, 7,044 posters and 7,042 poster descriptions. Startup delay is a plausible explanation, not a proven root cause of the candidate failure. The host commissioning guard now permits up to 40 attempts with a 120-second retry deadline; individual authenticated probes still have their existing timeouts. Exact image identity, retention, isolation and rollback gates are unchanged. Seven release-unit tests passed, including delayed readiness beyond the former eight-attempt limit and bounded failure. No candidate deployment claim until the full guard succeeds.

## DISC-02 bounded SQLite interest admission reliability

The native interest admission path now retries a transient SQLite writer collision at most three times, each with a 100ms busy timeout and brief backoff. It continues to validate current source ownership and does not schedule jobs, expand permissions or override cooldowns. Distinct invalid source and terminal busy outcomes remain false; existing policy remains authoritative. An isolated contention regression succeeds after two simulated lock failures and verifies no inserted rows after persistent lock failure. The full relevant native agent, native audio and inventory suite passed (108 tests, one upstream Starlette deprecation warning). Production runtime not yet upgraded; independent live post-release acceptance remains necessary. Existing dirty files remain outside this increment.

## Consecutive completion run — first integrated increment

Current source passed 595 Python tests and 180 subtests, all existing JavaScript suites, native Swift compilation and two DSP tests. The three previous local edits were reviewed and preserved. Updated source now wires the existing local-only audio acquisition fallback and adds catalog-scale admission indexes: the 17,000-source regression reproduces the old timeout without the indexes and stays within the client deadline with them. No genuine terminal audio receipts are reset.

Native recognized speech is now read by the web narrative/transcript routes without depending on the separate legacy transcription adapter; every segment is checked against its current source, grant, receipt and active retrieval record. Revoked/replaced evidence is excluded. Saved-project demand is replenished by the existing relationship worker at most every five minutes, two groups and twelve hints per pass; active hints, pauses, stop states, cooldowns and consent remain authoritative.

Web multitrack review now shows independent picture/dialogue, exact source previews and candidate B-roll reposition/removal, with reviewed immutable saves and current-evidence recall. Mobile and desktop browser tests cover bounds, overlap, confirmation reset and revision conflicts. The existing render executor can lower validated track drafts into independent picture/dialogue streams, preserving dialogue through silent B-roll, with the same separately injected execution grant, source revalidation, job registry, cleanup, cancellation and recovery. Actual generated-media color/audio checks pass. Default production execution remains denied until a real source resolver and exact grant are commissioned; source tests do not close EDIT-03 or QA-01.

Live pre-release observations: caption inference had published 39 captions in the current runtime, but later resource/inference failures recurred; sustained recovery is not established. Vectors advanced to 31,979 with zero pending synchronization. Deployment and actual native/speech acceptance are the next checks; no new full objective is marked green from these tests alone.
