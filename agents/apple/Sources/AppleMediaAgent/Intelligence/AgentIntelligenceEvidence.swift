import Foundation

/// Only data exposed by the existing agent-scoped endpoints. No operator credential.
struct AgentDiscoveryEvidence: Decodable, Equatable {
    let processed: Int?
    let total: Int?
    let complete: Int?
    let eligibleAssetCount: Int?
    enum CodingKeys: String, CodingKey {
        case processed, total, complete
        case eligibleAssetCount = "eligible_asset_count"
    }
    var fraction: Double? {
        guard let processed, let total, total > 0, processed >= 0, processed <= total else { return nil }
        return Double(processed) / Double(total)
    }
}

struct AgentAssetReference: Encodable, Equatable {
    let localIdentifier: String
    let revision: String
    enum CodingKeys: String, CodingKey {
        case localIdentifier = "local_identifier", revision
    }
}

struct AgentAssetEvidence: Decodable, Equatable {
    let localIdentifier: String
    let revision: String
    let assetID: String?
    let perceptionState: String
    let understandingState: String
    let description: String?
    let keywords: [String]?
    let semanticSource: String?
    enum CodingKeys: String, CodingKey {
        case localIdentifier = "local_identifier", revision, assetID = "asset_id"
        case perceptionState = "perception_state", understandingState = "understanding_state"
        case description, keywords, semanticSource = "semantic_source"
    }
    var provenanceLabel: String {
        switch semanticSource {
        case "persisted_current_revision_observation": return "Current revision · sampled evidence"
        case "historical_revision_observation": return "Historical revision · not current evidence"
        case "zero_shot_candidate_tags": return "Unverified candidate concepts"
        case "zero_shot_abstention": return "Classification inconclusive"
        default: return "Provenance unavailable"
        }
    }
}

struct AgentEvidenceEnvelope: Decodable {
    let assets: [AgentAssetEvidence]
    enum ContractError: Error { case identityMismatch }
    func verified(for reference: AgentAssetReference) throws -> AgentAssetEvidence {
        guard assets.count == 1, let asset = assets.first,
              asset.localIdentifier == reference.localIdentifier,
              asset.revision == reference.revision else { throw ContractError.identityMismatch }
        return asset
    }
}
