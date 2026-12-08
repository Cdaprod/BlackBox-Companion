import Foundation

let space = EmbeddingSpace(model: "fixture", revision: "1", signature: "a", dimensions: 3)
func model(_ latency: Double?, residency: ModelRuntimeEvidence.Residency = .unknown, space: EmbeddingSpace? = space) -> ModelRuntimeEvidence {
    .init(id: "runtime", model: "fixture", revision: "1", runtime: "test", modalities: ["vision"], space: space,
          residency: residency, activeRequests: nil, lastBatchSize: nil, lastInferenceMilliseconds: latency, residentMemoryBytes: nil)
}
let now = Date()
let entry = model(nil)
precondition(entry.valid && entry.residency == .unknown)
precondition(!model(-1).valid && !model(.infinity).valid)
let wrong = EmbeddingSpace(model: "other", revision: "1", signature: "a", dimensions: 3)
precondition(!model(2, space: wrong).valid)
let snapshot = ModelRuntimeSnapshot(observedAt: now, models: [entry])
precondition(snapshot.valid && !snapshot.isStale(at: now))
precondition(snapshot.isStale(at: now.addingTimeInterval(31)) && snapshot.isStale(at: now.addingTimeInterval(-1)))
precondition(!ModelRuntimeSnapshot(observedAt: now, models: [entry, entry]).valid)
let a = AgentAssetReference(localIdentifier: "a", revision: "r1")
let b = AgentAssetReference(localIdentifier: "b", revision: "r1")
let vector = EmbeddingEvidence(recordID: "v", assetRevision: "r1", space: space, coordinates: [1, 0, 0])
let evidence = SelectedIntelligenceEvidence(reference: a, embedding: vector, temporal: nil, relationships: nil)
precondition(evidence.currentEmbedding(for: a) == vector)
precondition(evidence.currentEmbedding(for: b) == nil && evidence.currentEmbedding(for: nil) == nil)
let stale = EmbeddingEvidence(recordID: "v", assetRevision: "r0", space: space, coordinates: [1, 0, 0])
precondition(SelectedIntelligenceEvidence(reference: a, embedding: stale, temporal: nil, relationships: nil).currentEmbedding(for: a) == nil)
print("9 model runtime and selection checks passed")
