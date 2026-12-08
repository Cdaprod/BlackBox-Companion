# Native semantic visualization

The draft adds isolated presentation components: a rotating orthographic 3D point cloud (SwiftUI Canvas, bounded 10,000 projected points), a revision-bound temporal evidence timeline with separate evidence lanes, and an evidence-backed relationship adjacency inspector. No inference, Photos reads, database access, or new services.

The existing Blender exporter at tools/blender/export_semantic_points.py already implements deterministic seeded Gaussian projection of stored vectors. Its v2 showcase data is anonymized, grouped by dimensionality only, clipped and scaled, and has no selectable asset IDs or model-space signatures. It is a useful visual reference, not a live identity-safe contract. Do not import that snapshot as current agent telemetry or infer asset matches from it. A production projection must identify exact model space, projection method, projection ID, population, observation time, and scoped opaque point IDs. Distances in a 3D projection are approximate. No PCA or UMAP claim.

Temporal evidence must supply actual source revision and duration; frames, inferred changes, transcript observations and suggested intervals are separate types. Relationship edges must supply both revisions and evidence identifiers; never generate edges from plot proximity. Authorization and current target revision must be verified by the producer before delivery.

## Verification

Reran six existing agent evidence checks and eight embedding checks in Linux Swift. Ten additional Foundation contract checks passed using VisualizationEvidence.swift and the new test main.swift. These validate malformed coordinates, duplicate identities, inconsistent population, temporal bounds/revision, and relationship revision/identity. The SwiftUI views have not been compiled on macOS; native navigation and live authorized projection/evidence delivery remain pending.

    swiftc agents/apple/Sources/AppleMediaAgent/Intelligence/EmbeddingEvidence.swift agents/apple/Sources/AppleMediaAgent/Intelligence/VisualizationEvidence.swift agents/apple/Tests/VisualizationEvidence/main.swift -o /tmp/companion-visualization-check
    /tmp/companion-visualization-check

All changes isolated to PR #2. No merge, installation, runtime changes or shared entrypoint edits.
