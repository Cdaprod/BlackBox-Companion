# Engineering continuity and release discipline

These repository instructions apply to every human-assisted or autonomous engineering session, including Handoff Codex work.

## Preserve progress before changing state

- Fetch origin and inspect the actual branch, HEAD, index, working tree, linked worktrees, and active engineering jobs before editing or updating runtimes.
- Treat `main` as the integration baseline. If local and remote diverge, preserve all reviewed source changes, including relevant untracked files, in a named Git checkpoint before reconciliation.
- Never discard, overwrite, reset, force-push, or clean another session's work. Preserve unrelated staging. Verify checkpoint contents before switching or fast-forwarding; resolve conflicts explicitly rather than silently preferring an entire older tree.
- Commit coherent increments after verification. Work interrupted before verification must have a named recovery commit with its outstanding validation and integration requirements recorded. A stash or an anonymous detached worktree is not the sole durable record of progress.
- Do not commit credentials, private media, runtime databases, caches, or transient build output merely to obtain a clean status. Keep sensitive material under the applicable local storage policy.

## Integrate and verify

- Reconcile recovery changes against the current remote baseline; a saved checkpoint is not evidence that its changes are integrated or deployed.
- Run relevant tests and report exact outcomes and any untested paths. Publish reviewed, verified increments to `main` with non-force pushes; fetch again and confirm the remote commit. If a push is rejected, reconcile rather than force it.
- Before closing a milestone, verify the intended checkout is clean and synchronized, enumerate any outstanding recovery refs, and record the source commit, tests, and runtime revision. Do not imply a clean checkout means all work is merged.
- Keep runtime releases immutable and attributable to their source commits. Build and verify replacements before switching, use checkpointed drain/resume and rollback, and verify the running revision independently of Git HEAD.
- Keep the updater tied to the canonical maintained checkout or an explicitly selected, versioned release; do not silently commission an obsolete scratch worktree.
- Preserve catalog records, acknowledged discovery cursors, semantic evidence, embeddings, job state, pairing, and existing permission boundaries during updates. Do not reindex or download originals as a side effect of source synchronization.

## Handoff receipt

Report local HEAD, fetched remote HEAD, push result, working-tree state, checkpoint refs, validation evidence, deployed revision (or not deployed), and unresolved blockers. Never claim that unfinished jobs, unverified recovery commits, or stale runtime versions are complete.

## Selective Codex inference: browser frontend only

When the owner delegates a browser UI/UX task to Codex, keep the inference-enabled
session strictly within visual presentation, browser interaction, accessibility,
responsive layout, client-side state, authenticated API consumption, and browser
acceptance tests. All other engineering uses Handoff Codex MCP without Codex
inference. This scope does not prohibit Handoff from making reviewed frontend
changes; it limits the expensive Codex session.

- Reconcile the actual project `blackbox-companion-2ef1b24556` and current
  checkout through Handoff before edits. Preserve pending Music Review files and
  do not let two workers edit the same file concurrently.
- Browser scope: `blackbox-portable-dashboard.html`, its browser-facing JS/CSS
  modules/assets and relevant browser tests. Refactor toward coherent, maintainable
  components and real mobile/desktop interactions; do not create a second app.
- Discovery-to-composition: begin with a chosen video, search or saved project.
  Present all eligible current source candidates and adaptive scene counts,
  evidence-backed intervals, missing-source status, reviewable ordering, chapter
  plans, and existing draft revisions. Never force exactly two clips or fabricate
  extra scenes, observed intervals, synchronization, or completed renders.
- Playback: use the existing authenticated media/preview contracts. Preserve
  selections, scrub/seek, next-clip preparation, cancellation and resource bounds.
  Measure click-to-first-frame, seek and transition latency on actual video;
  show meaningful pending, unavailable, stale and retry states instead of
  substituting poster animation for playback. Do not silently acquire originals.
- Rendering: surface actual backend job states, source blockers, exact revision
  and approval requirements, progress, cancellation and real deliverables.
  Do not change render authorization, source resolvers or worker execution to
  make the interface appear complete. Review-only manifests are not playable
  compositions or export authorization.
- Out-of-scope: Python bridge services, PhotoKit/Swift, vector inference,
  acquisition policies, source resolution, editorial planning algorithms, render
  workers, infrastructure, deployment, database schemas, and MCP internals.
  Record a precise reproducible API-contract gap for Handoff instead of
  implementing a replacement backend. Do not spend Codex inference on those gaps.
- Work in bounded visual increments. Reuse current contracts; test desktop and
  iPhone-sized browser layouts, real playback when authorized, multi-source
  projects with more than two clips, keyboard/touch controls and failures.
  Report untested paths and backend blockers separately from frontend completion.
  Publish only coherent reviewed changes under the existing release discipline.

## MATERIALIZE-01 owner directive

- Intentional semantic searches, explicit fetch, selection and Play create persistent,
  revision-bound materialization intents. Passive Home, scrolling and prefetch do not.
- Resolve existing CAS and in-flight work first. Preserve full source media and its
  provenance in desktop CAS; publish a compatible full-duration representation only
  when needed. Keep semantic intervals as references into the full video.
- The existing PhotoKit governor remains authoritative. Preserve reservations,
  retrieval limits, qualification and failed-retry restrictions; never expand access
  or silently reacquire a source. Publish only through the authenticated desktop
  contract after qualification. Keep originals and unrelated retained media intact.

## Owner product scope — 2026-12-13

- AUD-05 (uninterrupted musical passages across recordings) is out of scope, not a verified or required feature. Do not schedule music-specific work or use it as a completion gate. Retain existing optional read-only music evidence; no music UI when qualifying evidence is absent.
- Audio playback, speech intelligence, general acoustic alignment and preservation of original audio remain supported. Silent and speech-free recordings must remain eligible for visual discovery, composition and rendering.
- Focus completion on seed-driven related discovery, adaptive multi-clip composition, real video playback, source resolution, rendering and usable browser workflows. Do not invent library use cases.

## Owner engineering priority — 2026-12-13

- P0: Authorized revision-bound PhotoKit source resolution and actual synchronized
  audiovisual rendering. Preserve original audio when requested, including valid
  silent sources; measure real playback and output fidelity. Do not widen source
  access or bypass execution consent.
- P1: Revision-bound, source-anchored semantic relationship discovery.
- P1: Adaptive composition manifests supporting larger, chapter-based productions.
- P2: Persistent render-job discovery and cross-session recovery.

P0 is the critical production dependency. Advance independent P1/P2 work when
blocked without consuming Codex inference or inventing another media pipeline.
Music-specific reconstruction remains outside scope. Acceptance requires real
current-source evidence, not fixtures alone, and exact deployed revision receipts.
