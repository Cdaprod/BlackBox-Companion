# Library Agent integration candidate

Draft PR #2 is reconciled to committed main cb299c75c21cc5182f4201393a3f9bc3478febca. The actual running checkout also has uncommitted ProbeApp.swift changes, which are deliberately not included or overwritten. The PR adds a small host adapter to the committed Probe and a button/sheet to LibraryBrowser. The existing native token is reused; the Catalog section opens first and uses the existing scoped discovery and selected-revision inspection calls. No live endpoint was called as part of authoring.

This first host mount passes unavailable values for operator-only telemetry, embeddings, projections, models and temporal/relationship evidence. Those views must not claim completion without data. The backend proposal will be separately reviewed and tested before installation. No merge or live app replacement is authorized by this branch alone.

Before merge: reconcile the other track's uncommitted entrypoint, review the scoped producer, run macOS build against the integrated revision, run all regression checks, and commission with existing permissions only. Keep the running agent and production database unchanged during isolated builds.
