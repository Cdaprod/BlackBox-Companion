import Foundation

struct ProjectedPoint: Codable, Equatable, Identifiable {
    let id: String
    let position: [Double]
    let theme: String?
    var valid: Bool {
        !id.isEmpty && position.count == 3 && position.allSatisfy { $0.isFinite && abs($0) <= 1_000_000 }
    }
}

struct SemanticProjection: Codable, Equatable {
    let projectionID: String
    let space: EmbeddingSpace
    let method: String
    let observedAt: Date
    let population: Int
    let points: [ProjectedPoint]
    var valid: Bool {
        !projectionID.isEmpty && space.valid && !method.isEmpty && population >= points.count &&
        points.count <= 10_000 && points.allSatisfy(\.valid) && Set(points.map(\.id)).count == points.count
    }
    var themes: [String] { Array(Set(points.compactMap(\.theme))).sorted() }
}

struct TemporalObservation: Codable, Equatable, Identifiable {
    enum Kind: String, Codable { case sampledFrame, preparedCaption, inferredFrame, inferredInterval, inferredChange, transcript, suggestedInterval }
    let id: String
    let revision: String
    let start: Double
    let end: Double
    let kind: Kind
    let label: String
}

struct TemporalEvidence: Codable, Equatable {
    let revision: String
    let duration: Double
    let observations: [TemporalObservation]
    var valid: Bool {
        !revision.isEmpty && duration.isFinite && duration > 0 && observations.count <= 2000 &&
        Set(observations.map(\.id)).count == observations.count && observations.allSatisfy {
            !$0.id.isEmpty && $0.revision == revision && $0.start.isFinite && $0.end.isFinite &&
            $0.start >= 0 && $0.end >= $0.start && $0.end <= duration
        }
    }
}

struct RelationshipEvidence: Codable, Equatable, Identifiable {
    let id: String
    let sourceRevision: String
    let targetRevision: String
    var targetLocalIdentifier: String? = nil
    let title: String
    let predicate: String
    let evidenceIDs: [String]
}

struct RelationshipSnapshot: Codable, Equatable {
    let sourceRevision: String
    let edges: [RelationshipEvidence]
    var valid: Bool {
        !sourceRevision.isEmpty && edges.count <= 500 && Set(edges.map(\.id)).count == edges.count && edges.allSatisfy {
            !$0.id.isEmpty && $0.sourceRevision == sourceRevision && !$0.targetRevision.isEmpty &&
            !$0.predicate.isEmpty && !$0.evidenceIDs.isEmpty && $0.evidenceIDs.allSatisfy { !$0.isEmpty }
        }
    }
}
