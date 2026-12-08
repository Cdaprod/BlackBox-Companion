# Intelligence Studio workspace

The native visualization track now contains one host-composable workspace with seven sections: Activity, Catalog, Models, Embedding, Semantic universe, Temporal and Relationships. Only Catalog invokes the existing agent-scoped discovery and inspection endpoints. Other views receive authorized evidence from the host; the periodic TimelineView updates age labels only, not network data or inference. No new model, database, media acquisition or background task is introduced.

Model runtime evidence distinguishes observed residency from configuration and rejects malformed dimensions, model identity, latency and negative counters. A selected asset evidence bundle checks local identity and revision before exposing any selected-asset panel. This prevents an old selection from becoming valid merely because another asset shares a revision string.

Mount the workspace from the existing Library Agent when shared entrypoint ownership is coordinated. Global data and raw embeddings still require the scoped backend contract in NATIVE-INTELLIGENCE-TELEMETRY.md. No global credentials are needed or accepted here. Missing data stays unavailable. No deployment or app replacement in this branch.

Verification: run the Foundation-only test using AgentIntelligenceEvidence.swift, EmbeddingEvidence.swift, VisualizationEvidence.swift, ModelRuntimeEvidence.swift and Tests/ModelRuntimeEvidence/main.swift as the swiftc inputs. 

## Mac verification (2026-12-08)

A separate shallow checkout under the existing ignored .runtime directory was compiled using /usr/bin/swift build --jobs 1, without launching or installing the executable. Commit 8f641972 passed native SwiftUI compilation and linking (incremental build 15.65 s). The prior full build at b65769ea also passed, with existing AVFoundation Swift 6 isolation warnings. Four Foundation script suites executed on the Mac successfully: 6 agent evidence, 8 embeddings, 10 visualization, 9 runtime/selection checks. No Photos access, production database access, live endpoint requests or service restarts. This result does not prove current main compatibility or signed app commissioning.

Coverage hardening: split L3 visual and text plus separately measured union, reject duplicate rows and mismatched denominators, and never derive a union from potentially overlapping counts. The new coverage suite must be run against this increment.
