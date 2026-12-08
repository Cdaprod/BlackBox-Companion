import Foundation

/// A UI projection, not a catalog or an inference engine. Missing measurements stay unknown.
struct IntelligenceSnapshot: Equatable {
    enum Layer: String, CaseIterable, Identifiable, Decodable {
        case l0 = "L0", l1 = "L1", l2 = "L2", l3Visual = "L3 visual", l3Text = "L3 text", l3 = "L3 union"
        var id: String { rawValue }
    }

    struct Coverage: Equatable, Identifiable, Decodable {
        let layer: Layer
        let present: Int
        let eligible: Int
        var id: Layer { layer }
        var fraction: Double? {
            guard eligible > 0, present >= 0, present <= eligible else { return nil }
            return Double(present) / Double(eligible)
        }
    }

    struct Stage: Equatable, Identifiable, Decodable {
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

    /// An L3 union must be explicitly measured; never add overlapping visual/text counts.
    func coverageFor(_ layer: Layer) -> Coverage? {
        let rows = coverage.filter { $0.layer == layer }
        guard rows.count == 1, let row = rows.first, row.fraction != nil,
              let eligibleVideos, eligibleVideos == row.eligible else { return nil }
        return row
    }

    func isStale(at now: Date, maximumAge: TimeInterval = 30) -> Bool {
        let age = now.timeIntervalSince(observedAt)
        return !age.isFinite || age < 0 || age > maximumAge
    }
}
