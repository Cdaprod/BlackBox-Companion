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

    private func decode<T: Decodable>(_ type: T.Type, _ response: [String: Any]) throws -> T {
        try JSONDecoder().decode(type, from: JSONSerialization.data(withJSONObject: response))
    }
}
