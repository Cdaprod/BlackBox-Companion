import Foundation

struct EmbeddingSpace: Codable, Equatable {
    let model: String
    let revision: String
    let signature: String
    let dimensions: Int
    var valid: Bool {
        !model.isEmpty && !revision.isEmpty && !signature.isEmpty && (1...8192).contains(dimensions)
    }
}

struct EmbeddingEvidence: Codable, Equatable {
    let recordID: String
    let assetRevision: String
    let space: EmbeddingSpace
    let coordinates: [Double]
    var valid: Bool {
        !recordID.isEmpty && !assetRevision.isEmpty && space.valid && coordinates.count == space.dimensions && coordinates.allSatisfy(\.isFinite)
    }
    var maxMagnitude: Double? {
        guard valid else { return nil }
        return coordinates.map { abs($0) }.max()
    }
    var normalizedCoordinates: [Double]? {
        guard let scale = maxMagnitude else { return nil }
        if scale == 0 { return coordinates }
        return coordinates.map { $0 / scale }
    }
    func cosineSimilarity(to other: Self) -> Double? {
        guard space == other.space, let a = normalizedCoordinates, let b = other.normalizedCoordinates else { return nil }
        let normA = a.reduce(0) { $0 + $1 * $1 }.squareRoot()
        let normB = b.reduce(0) { $0 + $1 * $1 }.squareRoot()
        guard normA > 0, normB > 0 else { return nil }
        let dot = zip(a, b).reduce(0.0) { $0 + $1.0 * $1.1 }
        return min(1, max(-1, dot / (normA * normB)))
    }
}
