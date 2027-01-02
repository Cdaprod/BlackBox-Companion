import Foundation

struct IntelligenceOverview: Decodable {
    let schemaVersion: Int
    let observedAt: Date
    let eligibleVideos: Int
    let coverage: [IntelligenceSnapshot.Coverage]
    let stages: [IntelligenceSnapshot.Stage]
    let projection: SemanticProjection?
    let captionProjection: SemanticProjection?
    let posterEvidence: PosterEvidence?
    let unifiedCoverage: UnifiedCoverage?
    let vectorThroughput: VectorThroughput?
    let playbackPreparation: PlaybackPreparation?

    struct PlaybackPreparation: Decodable {
        let eligible: Int
        let complete: Int
        let desktop: Int
        let directMcp: Int
        let cloudVerified24h: Int
        var valid: Bool {
            eligible >= 0 && complete >= 0 && complete <= eligible &&
            desktop >= 0 && desktop <= complete && directMcp >= 0 && directMcp <= complete &&
            cloudVerified24h >= 0
        }
    }

    struct VectorThroughput: Decodable {
        let ratePerHour: Double
        let spanSeconds: Double
        let netVectors: Int
        let basis: String

        var valid: Bool {
            basis == "current_video_source_scoped_net_vector_growth_v1" &&
            ratePerHour.isFinite && ratePerHour >= 0 &&
            spanSeconds.isFinite && spanSeconds >= 1_800 && spanSeconds <= 3_600 &&
            netVectors >= 0
        }
    }

    struct UnifiedCoverage: Decodable {
        struct Count: Decodable, Identifiable {
            let id: String
            let count: Int
        }
        let contract: String
        let eligible: Int
        let missing: Int
        let withEvidence: Int
        let tiers: [Count]
        let facets: [Count]
        let history: [HistoryPoint]?
        struct HistoryPoint: Decodable, Identifiable {
            let observedAt: Date
            let eligible: Int
            let withEvidence: Int
            let poster: Int
            let description: Int
            let sampled: Int
            let summary: Int
            var id: Date { observedAt }
            var valid: Bool {
                observedAt.timeIntervalSince1970.isFinite && eligible >= 0 &&
                [withEvidence,poster,description,sampled,summary].allSatisfy { $0 >= 0 && $0 <= eligible }
            }
        }
        var valid: Bool {
            guard contract == "current-video-evidence-v1", eligible >= 0,
                  missing >= 0, missing <= eligible, withEvidence == eligible - missing,
                  tiers.count == 5, Set(tiers.map(\.id)) == Set(["missing","posterVisual","posterDescription","summary","sampled"]),
                  facets.count == 4, Set(facets.map(\.id)) == Set(["poster","description","summary","sampled"]),
                  (tiers + facets).allSatisfy({ $0.count >= 0 && $0.count <= eligible }),
                  tiers.first(where: { $0.id == "missing" })?.count == missing,
                  (history.map { $0.count <= 121 && $0.allSatisfy { $0.valid } } ?? true) else { return false }
            var remaining = eligible
            for tier in tiers {
                guard tier.count <= remaining else { return false }
                remaining -= tier.count
            }
            return remaining == 0
        }
    }


    struct PosterEvidence: Decodable {
        let present: Int
        let eligible: Int
        let vectors: Int
        let committedLastHour: Int
        let projection: SemanticProjection?
        var valid: Bool {
            eligible >= 0 && present >= 0 && present <= eligible &&
            vectors >= present && committedLastHour >= 0 && committedLastHour <= vectors &&
            (projection.map { $0.valid } ?? true)
        }
    }

    var valid: Bool {
        schemaVersion == 1 && observedAt.timeIntervalSince1970.isFinite &&
        eligibleVideos >= 0 && coverage.count <= 6 &&
        Set(coverage.map(\.layer)).count == coverage.count &&
        coverage.allSatisfy { $0.eligible == eligibleVideos && $0.present >= 0 && $0.present <= eligibleVideos } &&
        stages.count <= 16 && Set(stages.map(\.id)).count == stages.count &&
        stages.allSatisfy { !$0.id.isEmpty && ($0.active.map { $0 >= 0 } ?? true) && ($0.queued.map { $0 >= 0 } ?? true) } &&
        (projection.map { $0.valid } ?? true) && (captionProjection.map { $0.valid } ?? true) &&
        (posterEvidence.map { $0.valid && $0.eligible == eligibleVideos } ?? true) &&
        (unifiedCoverage.map { $0.valid && $0.eligible == eligibleVideos } ?? true) &&
        (vectorThroughput.map { $0.valid } ?? true) &&
        (playbackPreparation.map { $0.valid } ?? true)
    }

    var snapshot: IntelligenceSnapshot {
        .init(observedAt: observedAt, eligibleVideos: eligibleVideos,
              committedVectorsPerHour: vectorThroughput.flatMap { $0.valid ? $0.ratePerHour : nil },
              coverage: coverage, stages: stages)
    }
}
