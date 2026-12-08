import SwiftUI

struct TemporalEvidenceView: View {
    let evidence: TemporalEvidence?
    let expectedRevision: String
    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                Text("Temporal intelligence").font(.title2.bold())
                if let evidence, evidence.valid, evidence.revision == expectedRevision {
                    Text("Duration: " + evidence.duration.formatted(.number.precision(.fractionLength(1))) + " s")
                    ForEach([TemporalObservation.Kind.sampledFrame, .preparedCaption, .inferredFrame, .inferredInterval, .inferredChange, .transcript, .suggestedInterval], id: \.self) { kind in
                        let items = evidence.observations.filter { $0.kind == kind }.sorted { $0.start < $1.start }
                        GroupBox(label(kind)) {
                            VStack(alignment: .leading, spacing: 6) {
                                Canvas { context, size in
                                    let background = Path(roundedRect: CGRect(origin: .zero, size: size), cornerRadius: 3)
                                    context.fill(background, with: .color(.secondary.opacity(0.12)))
                                    for item in items {
                                        let x = CGFloat(item.start / evidence.duration) * size.width
                                        let w = max(2, CGFloat((item.end - item.start) / evidence.duration) * size.width)
                                        let rect = CGRect(x: min(x, max(0, size.width - 2)), y: 2,
                                                          width: min(w, size.width - min(x, max(0, size.width - 2))),
                                                          height: max(0, size.height - 4))
                                        context.fill(Path(rect), with: .color(color(kind).opacity(0.7)))
                                    }
                                }.frame(height: 24).accessibilityLabel(label(kind) + " timeline")
                                if items.isEmpty { Text("No evidence supplied").foregroundStyle(.secondary) }
                                ForEach(items.prefix(50)) { item in
                                    HStack(alignment: .top) {
                                        Text("\(item.start.formatted(.number.precision(.fractionLength(1))))–\(item.end.formatted(.number.precision(.fractionLength(1)))) s")
                                            .monospacedDigit().foregroundStyle(.secondary)
                                        Text(item.label)
                                    }.font(.caption)
                                }
                                if items.count > 50 { Text("First 50 observations shown in list; timeline includes all.").font(.caption) }
                            }.frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }
                    Text("Bounded current-revision observations; inferred descriptions and changes do not establish continuous action. Suggested intervals require review.")
                        .font(.caption).foregroundStyle(.secondary)
                } else {
                    ContentUnavailableView("Temporal evidence unavailable", systemImage: "timeline.selection",
                        description: Text("Current-revision evidence is required."))
                }
            }.padding(24)
        }
    }
    private func label(_ kind: TemporalObservation.Kind) -> String {
        switch kind {
        case .sampledFrame: return "Sampled frames"
        case .preparedCaption: return "Prepared-frame captions · inferred"
        case .inferredFrame: return "Inferred frame descriptions"
        case .inferredInterval: return "Inferred sampled intervals"
        case .inferredChange: return "Inferred changes"
        case .transcript: return "Transcript evidence"
        case .suggestedInterval: return "Suggested intervals"
        }
    }
    private func color(_ kind: TemporalObservation.Kind) -> Color {
        switch kind {
        case .sampledFrame: return .blue
        case .preparedCaption: return .pink
        case .inferredFrame: return .indigo
        case .inferredInterval: return .mint
        case .inferredChange: return .purple
        case .transcript: return .teal
        case .suggestedInterval: return .orange
        }
    }
}
