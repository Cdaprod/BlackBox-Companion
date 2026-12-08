import Foundation
let decoder = JSONDecoder()
func decode<T: Decodable>(_ type: T.Type, _ json: String) throws -> T { try decoder.decode(type, from: Data(json.utf8)) }
let discovery = try decode(AgentDiscoveryEvidence.self, #"{"processed":5,"total":10,"complete":0,"eligible_asset_count":7}"#)
precondition(discovery.fraction == 0.5 && discovery.eligibleAssetCount == 7)
let invalid = try decode(AgentDiscoveryEvidence.self, #"{"processed":11,"total":10}"#)
precondition(invalid.fraction == nil)
let missing = try decode(AgentDiscoveryEvidence.self, "{}")
precondition(missing.fraction == nil && missing.eligibleAssetCount == nil)
let envelope = try decode(AgentEvidenceEnvelope.self, #"{"assets":[{"local_identifier":"a","revision":"r1","perception_state":"completed","understanding_state":"pending","semantic_source":"historical_revision_observation"}]}"#)
let evidence = try envelope.verified(for: .init(localIdentifier: "a", revision: "r1"))
precondition(evidence.provenanceLabel.contains("not current"))
do { _ = try envelope.verified(for: .init(localIdentifier: "a", revision: "r2")); fatalError("accepted wrong revision") } catch AgentEvidenceEnvelope.ContractError.identityMismatch {}
let absent = try decode(AgentEvidenceEnvelope.self, #"{"assets":[]}"#)
do { _ = try absent.verified(for: .init(localIdentifier: "a", revision: "r1")); fatalError("accepted missing asset") } catch AgentEvidenceEnvelope.ContractError.identityMismatch {}
print("6 contract checks passed")
