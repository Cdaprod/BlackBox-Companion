# Native Intelligence Studio — parallel engineering track

Base checkpoint: 23fc4f4ed1892cc7dc4580ea8446df053d089d4c. This draft branch is isolated from the live main checkout. It does not change ProbeApp.swift, CompanionClient.swift, Package.swift, bridge, perception, Docker, CI definitions, permissions or deployed runtimes.

## Ownership and integration

- Native track: AppleMediaAgent/Intelligence/ and visualization-only tests and documentation.
- Main track: scheduler, media acquisition, inference, SQLite, Qdrant, backend contracts and deployment.
- Coordinate shared entrypoint/client integration and any install with the main track. Do not switch the shared checkout to this branch.

## First increment

A composable SwiftUI dashboard and a read-only in-memory snapshot model. Missing or invalid coverage remains unavailable, never zero or fabricated progress. The dashboard accepts observations supplied by its caller; no network polling, Photos access, model loading or persistent data changes occur. It is not yet reachable from the Library Agent navigation.

## Next milestones

- Map existing authenticated read-only endpoints to a versioned snapshot; agree on current-revision coverage denominators, timestamps, units and stage identity. Do not infer activity from queue size.
- Wire navigation and a cancellable bounded refresh task only after shared-file coordination.
- Add model inspector and per-vector signed-coordinate heatmaps; preserve model/space identity.
- Add sampled 2D/3D projections with fixed projection identity, bounded point count, selection and provenance. Never mix incompatible embedding spaces.
- Add temporal evidence tied to source revision and sampled intervals; distinguish observed, inferred and unavailable information.
- Add hydration gaps and relationship explorer. Keep all actions read-only.
- Validate with synthetic contract cases, macOS build and accessibility review; commission a signed-in native UI with approved read-only telemetry separately.

No merge, runtime restart, new model or install is implied. Swift compilation and live integration are still pending.
