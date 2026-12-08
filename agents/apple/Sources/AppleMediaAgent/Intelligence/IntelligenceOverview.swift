import Foundation

struct IntelligenceOverview: Decodable {
    let schemaVersion: Int
    let observedAt: Date
    let eligibleVideos: Int
    let coverage: [IntelligenceSnapshot.Coverage]
    let stages: [IntelligenceSnapshot.Stage]
    let projection: SemanticProjection?
    let captionProjection: SemanticProjection?

    var valid: Bool {
        schemaVersion == 1 && observedAt.timeIntervalSince1970.isFinite &&
        eligibleVideos >= 0 && coverage.count <= 6 &&
        Set(coverage.map(\.layer)).count == coverage.count &&
        coverage.allSatisfy { $0.eligible == eligibleVideos && $0.present >= 0 && $0.present <= eligibleVideos } &&
        stages.count <= 16 && Set(stages.map(\.id)).count == stages.count &&
        stages.allSatisfy { !$0.id.isEmpty && ($0.active.map { $0 >= 0 } ?? true) && ($0.queued.map { $0 >= 0 } ?? true) } &&
        (projection.map { $0.valid } ?? true) && (captionProjection.map { $0.valid } ?? true)
    }

    var snapshot: IntelligenceSnapshot {
        .init(observedAt: observedAt, eligibleVideos: eligibleVideos, committedVectorsPerHour: nil, coverage: coverage, stages: stages)
    }
}
