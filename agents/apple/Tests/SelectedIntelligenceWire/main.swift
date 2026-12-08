import Foundation
let reference = AgentAssetReference(localIdentifier: "a", revision: "r1")
let decoder = JSONDecoder()
decoder.dateDecodingStrategy = .secondsSince1970
let good = try decoder.decode(SelectedEvidenceEnvelope.self, from: Data(#"{"schemaVersion":1,"localIdentifier":"a","revision":"r1","embedding":null,"temporal":null}"#.utf8))
let verified = try good.verified(for: reference)
precondition(verified.reference == reference)
do { _ = try good.verified(for: .init(localIdentifier: "b", revision: "r1")); fatalError("accepted wrong asset") } catch SelectedEvidenceEnvelope.ContractError.invalid {}
let overview = try decoder.decode(IntelligenceOverview.self, from: Data(#"{"schemaVersion":1,"observedAt":1796744000,"eligibleVideos":10,"coverage":[{"layer":"L3 visual","present":8,"eligible":10}],"stages":[],"projection":null}"#.utf8))
precondition(overview.valid && overview.snapshot.coverageFor(.l3Visual)?.present == 8)
precondition(overview.snapshot.committedVectorsPerHour == nil)
let malformed = try decoder.decode(IntelligenceOverview.self, from: Data(#"{"schemaVersion":1,"observedAt":1796744000,"eligibleVideos":10,"coverage":[{"layer":"L3 visual","present":11,"eligible":10}],"stages":[],"projection":null}"#.utf8))
precondition(!malformed.valid)
let history = HistoricalInferenceEvidence(id: "job", model: "fixture", revision: "1", runtime: nil, completedAt: 1796744000, kind: .encoderService, elapsedMilliseconds: 42, batchImages: nil)
precondition(HistoricalInferenceEvidence.validHistory([history]))
precondition(!HistoricalInferenceEvidence.validHistory([history, history]))
let bad = HistoricalInferenceEvidence(id: "job", model: "fixture", revision: "1", runtime: nil, completedAt: 1796744000, kind: .semanticWall, elapsedMilliseconds: -1, batchImages: nil)
precondition(!bad.valid)
print("8 scoped wire checks passed")
