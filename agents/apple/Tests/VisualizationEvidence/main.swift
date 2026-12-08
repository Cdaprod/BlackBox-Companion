import Foundation
let space = EmbeddingSpace(model: "fixture", revision: "1", signature: "a", dimensions: 256)
let point = ProjectedPoint(id: "p", position: [0, 1, -1], theme: "fixture")
func projection(_ points: [ProjectedPoint], population: Int = 2) -> SemanticProjection {
    .init(projectionID: "fixed", space: space, method: "test projection", observedAt: Date(), population: population, points: points)
}
precondition(projection([point]).valid)
precondition(!projection([point, point]).valid)
precondition(!projection([point], population: 0).valid)
precondition(!projection([.init(id: "bad", position: [0, .infinity, 1], theme: nil)]).valid)
let observation = TemporalObservation(id: "e", revision: "r", start: 3, end: 4, kind: .inferredChange, label: "fixture")
precondition(TemporalEvidence(revision: "r", duration: 10, observations: [observation]).valid)
precondition(!TemporalEvidence(revision: "other", duration: 10, observations: [observation]).valid)
precondition(!TemporalEvidence(revision: "r", duration: 3, observations: [observation]).valid)
let edge = RelationshipEvidence(id: "e", sourceRevision: "r", targetRevision: "r2", title: "fixture", predicate: "related", evidenceIDs: ["proof"])
precondition(RelationshipSnapshot(sourceRevision: "r", edges: [edge]).valid)
precondition(!RelationshipSnapshot(sourceRevision: "other", edges: [edge]).valid)
precondition(!RelationshipSnapshot(sourceRevision: "r", edges: [edge, edge]).valid)
print("10 visualization contract checks passed")
