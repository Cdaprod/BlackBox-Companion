import Foundation
let space = EmbeddingSpace(model: "fixture", revision: "1", signature: "space-a", dimensions: 3)
func vector(_ values: [Double], _ s: EmbeddingSpace = space) -> EmbeddingEvidence {
    .init(recordID: "fixture", assetRevision: "r1", space: s, coordinates: values)
}
precondition(vector([2, -1, 0]).normalizedCoordinates == [1, -0.5, 0])
precondition(vector([1, 0, 0]).cosineSimilarity(to: vector([2, 0, 0])) == 1)
precondition(vector([1, 0, 0]).cosineSimilarity(to: vector([-2, 0, 0])) == -1)
precondition(vector([1, 0, 0]).cosineSimilarity(to: vector([0, 1, 0])) == 0)
precondition(vector([0, 0, 0]).cosineSimilarity(to: vector([0, 1, 0])) == nil)
precondition(!vector([1, 2]).valid && !vector([1, .infinity, 0]).valid)
let other = EmbeddingSpace(model: "fixture", revision: "1", signature: "space-b", dimensions: 3)
precondition(vector([1, 0, 0]).cosineSimilarity(to: vector([1, 0, 0], other)) == nil)
precondition(vector([Double.greatestFiniteMagnitude, 0, 0]).cosineSimilarity(to: vector([1, 0, 0])) == 1)
print("8 embedding checks passed")
