# Intelligence Studio workspace

The native visualization track now contains one host-composable workspace with seven sections: Activity, Catalog, Models, Embedding, Semantic universe, Temporal and Relationships. Only Catalog invokes the existing agent-scoped discovery and inspection endpoints. Other views receive authorized evidence from the host; the periodic TimelineView updates age labels only, not network data or inference. No new model, database, media acquisition or background task is introduced.

Model runtime evidence distinguishes observed residency from configuration and rejects malformed dimensions, model identity, latency and negative counters. A selected asset evidence bundle checks local identity and revision before exposing any selected-asset panel. This prevents an old selection from becoming valid merely because another asset shares a revision string.

Mount the workspace from the existing Library Agent when shared entrypoint ownership is coordinated. Global data and raw embeddings still require the scoped backend contract in NATIVE-INTELLIGENCE-TELEMETRY.md. No global credentials are needed or accepted here. Missing data stays unavailable. No deployment or app replacement in this branch.

Verification: run the Foundation-only test using AgentIntelligenceEvidence.swift, EmbeddingEvidence.swift, VisualizationEvidence.swift, ModelRuntimeEvidence.swift and Tests/ModelRuntimeEvidence/main.swift as the swiftc inputs. Native compile status will be recorded separately.
