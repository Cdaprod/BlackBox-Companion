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

