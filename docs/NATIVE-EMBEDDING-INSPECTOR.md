# Native embedding inspector

The standalone view consumes a previously generated, revision-bound embedding with explicit model, model revision, space signature and dimensionality. It displays a signed coordinate heatmap using SwiftUI Canvas, exact coordinate values and the model identity. No model is loaded. Missing or invalid input is unavailable; the UI does not generate demo data. The color scale is per-vector maximum absolute magnitude, not probability, confidence or human-readable feature identity.

Foundation-only comparison rejects invalid coordinates, mismatched spaces and zero-length vectors. Max-absolute scaling avoids overflow for large finite values. Do not use this helper as a replacement for Qdrant search or compare projections as if they were original vectors.

The source of a selected embedding must be authorized and revision-matched by the backend/host integration. The existing agent inspection response does not expose raw vectors. No backend or credential modifications in this PR; wiring to actual vector evidence awaits the agreed agent-scoped endpoint. SwiftUI compilation and accessibility testing on macOS remain open.

## Verification

Eight standalone Foundation checks passed in Linux Swift. Run from repository root:

    swiftc agents/apple/Sources/AppleMediaAgent/Intelligence/EmbeddingEvidence.swift agents/apple/Tests/EmbeddingEvidence/main.swift -o /tmp/companion-embedding-check
    /tmp/companion-embedding-check

Checks cover signed normalization, identical/opposite/orthogonal vectors, zero-norm rejection, malformed data, incompatible spaces, and very large finite coordinates.
