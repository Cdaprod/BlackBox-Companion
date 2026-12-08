import SwiftUI

/// Presentation-only vector inspector. Receives previously generated evidence;
/// never loads a model or requests another embedding.
struct EmbeddingInspectorView: View {
    let evidence: EmbeddingEvidence?
    @State private var coordinate = 0

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                Text("Embedding inspector").font(.title2.bold())
                if let evidence, let values = evidence.normalizedCoordinates {
                    GroupBox("Model space") {
                        VStack(alignment: .leading, spacing: 8) {
                            LabeledContent("Model", value: evidence.space.model)
                            LabeledContent("Model revision", value: evidence.space.revision)
                            LabeledContent("Dimensions", value: evidence.space.dimensions.formatted())
                            LabeledContent("Space signature", value: evidence.space.signature)
                            LabeledContent("Asset revision", value: evidence.assetRevision)
                        }.textSelection(.enabled)
                    }
                    GroupBox("Signed coordinates") {
                        VStack(alignment: .leading, spacing: 8) {
                            VectorCoordinateCanvas(values: values, selected: safeCoordinate(values.count))
                                .frame(height: 280)
                                .accessibilityLabel("Embedding coordinate heatmap")
                                .accessibilityHint("Use the coordinate selector to inspect an exact value.")
                            HStack {
                                Label("Negative", systemImage: "square.fill").foregroundStyle(.indigo)
                                Label("Positive", systemImage: "square.fill").foregroundStyle(.teal)
                                Spacer()
                                Text("Relative magnitude").foregroundStyle(.secondary)
                            }.font(.caption)
                            Stepper(value: Binding(get: { safeCoordinate(values.count) },
                                                   set: { coordinate = $0 }), in: 0...(values.count - 1)) {
                                Text("Coordinate \(safeCoordinate(values.count) + 1) of \(values.count)")
                            }
                            Text(evidence.coordinates[safeCoordinate(values.count)].formatted(.number.precision(.significantDigits(1...9))))
                                .font(.title3.monospacedDigit()).textSelection(.enabled)
                            Text("Colors are normalized within this vector, not model confidence or individual named concepts.")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                    }
                } else {
                    ContentUnavailableView("Embedding unavailable", systemImage: "square.grid.3x3",
                        description: Text("No valid, revision-bound embedding was supplied."))
                }
            }.padding(24)
        }
    }
    private func safeCoordinate(_ count: Int) -> Int { min(max(0, coordinate), max(0, count - 1)) }
}

private struct VectorCoordinateCanvas: View {
    let values: [Double]
    let selected: Int

    var body: some View {
        Canvas { context, size in
            guard !values.isEmpty else { return }
            let columns = Int(Double(values.count).squareRoot().rounded(.up))
            let rows = (values.count + columns - 1) / columns
            let width = size.width / CGFloat(columns)
            let height = size.height / CGFloat(rows)
            let gap = min(2, min(width, height) * 0.15)
            for (index, value) in values.enumerated() {
                let rect = CGRect(x: CGFloat(index % columns) * width + gap / 2,
                                  y: CGFloat(index / columns) * height + gap / 2,
                                  width: max(0, width - gap), height: max(0, height - gap))
                let path = Path(rect)
                let color: Color = value == 0 ? .secondary : value < 0 ? .indigo : .teal
                context.fill(path, with: .color(color.opacity(0.12 + 0.88 * abs(value))))
                if index == selected { context.stroke(path, with: .color(.primary), lineWidth: 1.5) }
            }
        }
    }
}
