import Foundation

/// Measurements from an authorized producer. Configuration alone never implies residency.
struct ModelRuntimeEvidence: Codable, Equatable, Identifiable {
    enum Residency: String, Codable { case loaded, unloaded, unknown }
    let id: String
    let model: String
    let revision: String
    let runtime: String
    let modalities: [String]
    let space: EmbeddingSpace?
    let residency: Residency
    let activeRequests: Int?
    let lastBatchSize: Int?
    let lastInferenceMilliseconds: Double?
    let residentMemoryBytes: Int64?

    var valid: Bool {
        !id.isEmpty && !model.isEmpty && !revision.isEmpty && !runtime.isEmpty &&
        modalities.count <= 16 && modalities.allSatisfy { !$0.isEmpty } &&
        (space.map { $0.valid && $0.model == model && $0.revision == revision } ?? true) &&
        (activeRequests.map { $0 >= 0 } ?? true) &&
        (lastBatchSize.map { $0 > 0 } ?? true) &&
        (lastInferenceMilliseconds.map { $0.isFinite && $0 >= 0 } ?? true) &&
        (residentMemoryBytes.map { $0 >= 0 } ?? true)
    }
}

struct ModelRuntimeSnapshot: Codable, Equatable {
    let observedAt: Date
    let models: [ModelRuntimeEvidence]
    var valid: Bool {
        observedAt.timeIntervalSince1970.isFinite && models.count <= 64 &&
        Set(models.map(\.id)).count == models.count && models.allSatisfy(\.valid)
    }
    func isStale(at now: Date) -> Bool {
        let age = now.timeIntervalSince(observedAt)
        return !age.isFinite || age < 0 || age > 30
    }
}

/// Scope the selected-asset panels to BOTH local identity and revision.
/// A revision string alone is not a substitute for an asset identity.
struct SelectedIntelligenceEvidence: Equatable {
    let reference: AgentAssetReference
    let embedding: EmbeddingEvidence?
    let temporal: TemporalEvidence?
    let relationships: RelationshipSnapshot?
    var inferenceHistory: [HistoricalInferenceEvidence] = []
    var preparedCaptions: [PreparedCaptionEvidence] = []
    var posterEmbedding: EmbeddingEvidence? = nil
    var posterDescription: PosterDescriptionEvidence? = nil

    func matches(_ selection: AgentAssetReference?) -> Bool {
        selection == reference && !reference.localIdentifier.isEmpty && !reference.revision.isEmpty
    }
    func currentEmbedding(for selection: AgentAssetReference?) -> EmbeddingEvidence? {
        guard matches(selection), let embedding, embedding.valid,
              embedding.assetRevision == reference.revision else { return nil }
        return embedding
    }
    func currentTemporal(for selection: AgentAssetReference?) -> TemporalEvidence? {
        guard matches(selection), let temporal, temporal.valid, temporal.revision == reference.revision else { return nil }
        return temporal
    }
    func currentRelationships(for selection: AgentAssetReference?) -> RelationshipSnapshot? {
        guard matches(selection), let relationships, relationships.valid,
              relationships.sourceRevision == reference.revision else { return nil }
        return relationships
    }
}

struct HistoricalInferenceEvidence: Codable, Equatable, Identifiable {
    enum Kind: String, Codable {
        case encoderService, encodingTransport, semanticWall
        var title: String {
            switch self {
            case .encoderService: return "Encoder service time"
            case .encodingTransport: return "Encoding + transport"
            case .semanticWall: return "Semantic job wall time"
            }
        }
    }
    let id: String
    let model: String
    let revision: String
    let runtime: String?
    let completedAt: Double
    let kind: Kind
    let elapsedMilliseconds: Double
    let batchImages: Int?

    var valid: Bool {
        !id.isEmpty && !model.isEmpty && !revision.isEmpty &&
        completedAt.isFinite && completedAt > 0 &&
        elapsedMilliseconds.isFinite && (0...86_400_000).contains(elapsedMilliseconds) &&
        (batchImages.map { (1...256).contains($0) } ?? true)
    }
    static func validHistory(_ history: [Self]) -> Bool {
        history.count <= 16 && Set(history.map(\.id)).count == history.count && history.allSatisfy(\.valid)
    }
}

struct PreparedCaptionEvidence: Codable, Equatable, Identifiable {
    enum AdmissionMode: String, Codable { case reviewed, model_inferred }
    let id: String
    let seconds: Double
    let caption: String
    let producer: String
    let admissionMode: AdmissionMode
    let qualificationDigest: String?
    let embedding: EmbeddingEvidence

    var valid: Bool {
        !id.isEmpty && seconds.isFinite && seconds >= 0 &&
        !caption.isEmpty && caption.count <= 400 && !producer.isEmpty &&
        embedding.valid && embedding.recordID == id &&
        (admissionMode == .reviewed ? qualificationDigest == nil :
            qualificationDigest.map { $0.count == 64 && $0.allSatisfy { "0123456789abcdef".contains($0) } } == true)
    }
    static func validSet(_ values: [Self], revision: String) -> Bool {
        values.count <= 24 && Set(values.map(\.id)).count == values.count &&
        values.allSatisfy { $0.valid && $0.embedding.assetRevision == revision }
    }
}

struct PosterDescriptionEvidence: Codable, Equatable {
    let embedding: EmbeddingEvidence
    let caption: String
    var valid: Bool { embedding.valid && !caption.isEmpty && caption.count <= 400 }
}
