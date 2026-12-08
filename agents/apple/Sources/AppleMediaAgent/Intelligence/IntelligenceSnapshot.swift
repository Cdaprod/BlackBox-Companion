import Foundation

/// A UI projection, not a catalog or an inference engine. Missing measurements stay unknown.
struct IntelligenceSnapshot: Equatable {
    enum Layer: String, CaseIterable, Identifiable {
        case l0 = "L0", l1 = "L1", l2 = "L2", l3 = "L3"
        var id: String { rawValue }
    }

    struct Coverage: Equatable, Identifiable {
        let layer: Layer
        let present: Int
        let eligible: Int
        var id: Layer { layer }
        var fraction: Double? {
            guard eligible > 0, present >= 0, present <= eligible else { return nil }
            return Double(present) / Double(eligible)
        }
    }

    struct Stage: Equatable, Identifiable {
        let id: String
        let title: String
        let active: Int?
        let queued: Int?
    }

    let observedAt: Date
    let eligibleVideos: Int?
    let committedVectorsPerHour: Double?
    let coverage: [Coverage]
    let stages: [Stage]

    func isStale(at now: Date, maximumAge: TimeInterval = 30) -> Bool {
        let age = now.timeIntervalSince(observedAt)
        return age < 0 || age > maximumAge
    }
}
