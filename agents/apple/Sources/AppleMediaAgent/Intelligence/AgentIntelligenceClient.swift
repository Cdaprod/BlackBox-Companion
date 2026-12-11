import Foundation
import AppleMediaCore

/// Reuses the native agent's scoped bearer, without access to the operator token.
struct AgentIntelligenceClient: Equatable {
    let client: CompanionClient

    func discovery() async throws -> AgentDiscoveryEvidence {
        let response = try await client.post("api/media/agent/discovery/status", timeout: 8)
        try Task.checkCancellation()
        return try decode(AgentDiscoveryEvidence.self, response)
    }

    func inspect(_ reference: AgentAssetReference) async throws -> AgentAssetEvidence {
        let response = try await client.post("api/media/agent/inspect", [
            "assets": [["local_identifier": reference.localIdentifier, "revision": reference.revision]]
        ], timeout: 8)
        try Task.checkCancellation()
        return try decode(AgentEvidenceEnvelope.self, response).verified(for: reference)
    }

    func selectedEvidence(_ reference: AgentAssetReference) async throws -> SelectedIntelligenceEvidence {
        let result = try await client.post("api/media/agent/intelligence/v1/selected", [
            "local_identifier": reference.localIdentifier, "revision": reference.revision
        ], timeout: 8)
        try Task.checkCancellation()
        return try decode(SelectedEvidenceEnvelope.self, result).verified(for: reference)
    }

    func overview() async throws -> IntelligenceOverview {
        let result = try await client.post("api/media/agent/intelligence/v1/overview", timeout: 25)
        try Task.checkCancellation()
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .secondsSince1970
        let value = try decoder.decode(IntelligenceOverview.self, from: JSONSerialization.data(withJSONObject: result))
        guard value.valid else { throw SelectedEvidenceEnvelope.ContractError.invalid }
        return value
    }

    func search(_ query: String, level: String?) async throws -> StudioSearchResult {
        var body: [String: Any] = ["query": query]
        if let level { body["level"] = level }
        let result = try await client.post("api/media/agent/intelligence/v1/search", body, timeout: 45)
        try Task.checkCancellation()
        let value = try decode(StudioSearchResult.self, result)
        guard value.matches.count <= 50, value.elapsedMs.isFinite, value.elapsedMs >= 0,
              Set(value.matches.map(\.id)).count == value.matches.count,
              value.matches.allSatisfy(\.valid) else { throw SelectedEvidenceEnvelope.ContractError.invalid }
        return value
    }

    private func decode<T: Decodable>(_ type: T.Type, _ response: [String: Any]) throws -> T {
        try JSONDecoder().decode(type, from: JSONSerialization.data(withJSONObject: response))
    }
}

struct StudioSearchResult: Decodable {
    let matches: [StudioSearchHit]
    let elapsedMs: Double
    let ranking: String
    let degraded: Bool
    let routes: [String: StudioRoute]?
}
struct StudioRoute: Decodable {
    let retrieval_ms: Double?
    let degraded_reason: String?
    let metrics: StudioRouteMetrics?
    let space: StudioRouteSpace?
}
struct StudioRouteMetrics: Decodable {
    let query_ms: Double?
    let total_ms: Double?
}
struct StudioRouteSpace: Decodable {
    let model: String?
    let dimensions: Int?
    let modality: String?
}
struct StudioHitRoute: Decodable { let rank: Int }
struct StudioSearchHit: Decodable, Identifiable {
    let id: String
    let localIdentifier: String
    let revision: String
    let filename: String
    let level: String
    let predicate: String
    let coverage: String
    let text: String
    let score: Double
    let routes: [String: StudioHitRoute]?
    let start: Double?
    let end: Double?
    var valid: Bool {
        !id.isEmpty && !localIdentifier.isEmpty && !revision.isEmpty && ["L0","L1","L2","L3"].contains(level) &&
        score.isFinite && score >= 0 && text.count <= 2000 &&
        (start.map { $0.isFinite && $0 >= 0 } ?? true) &&
        (end.map { $0.isFinite && $0 >= (start ?? 0) } ?? true)
    }
    var reference: AgentAssetReference { AgentAssetReference(localIdentifier: localIdentifier, revision: revision) }
}
