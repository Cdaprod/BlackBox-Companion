import Foundation

struct SelectedEvidenceEnvelope: Decodable {
    let schemaVersion: Int
    let localIdentifier: String
    let revision: String
    let embedding: EmbeddingEvidence?
    let temporal: TemporalEvidence?
    let relationships: RelationshipSnapshot?
    let inferenceHistory: [HistoricalInferenceEvidence]?
    let preparedCaptions: [PreparedCaptionEvidence]?
    let posterEmbedding: EmbeddingEvidence?
    let posterDescription: PosterDescriptionEvidence?

    enum ContractError: Error { case invalid }
    func verified(for reference: AgentAssetReference) throws -> SelectedIntelligenceEvidence {
        guard schemaVersion == 1, localIdentifier == reference.localIdentifier, revision == reference.revision,
              embedding.map({ $0.valid && $0.assetRevision == revision }) ?? true,
              temporal.map({ $0.valid && $0.revision == revision }) ?? true,
              relationships.map({ $0.valid && $0.sourceRevision == revision }) ?? true,
              posterEmbedding.map({ $0.valid && $0.assetRevision == revision }) ?? true,
              posterDescription.map({ $0.valid && $0.embedding.assetRevision == revision && posterEmbedding != nil }) ?? true,
              HistoricalInferenceEvidence.validHistory(inferenceHistory ?? []),
              PreparedCaptionEvidence.validSet(preparedCaptions ?? [], revision: revision),
              temporal.map({ timeline in (preparedCaptions ?? []).allSatisfy { $0.seconds <= timeline.duration } }) ?? true else { throw ContractError.invalid }
        return SelectedIntelligenceEvidence(reference: reference, embedding: embedding, temporal: temporal, relationships: relationships, inferenceHistory: inferenceHistory ?? [], preparedCaptions: preparedCaptions ?? [], posterEmbedding: posterEmbedding, posterDescription: posterDescription)
    }
}
