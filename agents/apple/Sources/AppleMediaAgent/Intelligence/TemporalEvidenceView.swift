import SwiftUI

struct TemporalEvidenceView: View {
    let evidence: TemporalEvidence?
    let expectedRevision: String
    @State private var playhead = 0.0
    @State private var zoom = 1.0
    @State private var selected: String?
    private let kinds: [TemporalObservation.Kind] = [.sampledFrame, .preparedCaption, .inferredFrame, .inferredInterval, .inferredChange, .transcript, .suggestedInterval]
    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                Text("Temporal intelligence").font(.title2.bold())
                if let evidence, evidence.valid, evidence.revision == expectedRevision {
                    HStack {
                        Label(time(playhead) + " / " + time(evidence.duration), systemImage: "clock").monospacedDigit()
                        Spacer()
                        Text("\(evidence.observations.count) observations").foregroundStyle(.secondary)
                        Text("Zoom")
                        Slider(value: $zoom, in: 1...8, step: 1).frame(width: 100)
                        Button("Fit") { zoom = 1 }
                    }
                    Slider(value: $playhead, in: 0...evidence.duration).accessibilityLabel("Evidence playhead")
                    HStack(alignment: .top, spacing: 8) {
                        VStack(alignment: .leading, spacing: 0) {
                            Text("Source time").frame(height: 28)
                            ForEach(kinds, id: \.self) { kind in
                                HStack {
                                    Circle().fill(color(kind)).frame(width: 7, height: 7)
                                    Text(label(kind)).lineLimit(1)
                                    Spacer(minLength: 2)
                                    Text(evidence.observations.filter { $0.kind == kind }.count.formatted()).monospacedDigit().foregroundStyle(.secondary)
                                }.frame(height: 34)
                            }
                        }.font(.caption).frame(width: 170)
                        GeometryReader { geometry in
                            ScrollView(.horizontal) {
                                let width = max(240, geometry.size.width) * zoom
                                Canvas { context, size in
                                    let scale = size.width / evidence.duration
                                    for tick in 0...10 {
                                        let x = size.width * CGFloat(tick) / 10
                                        context.stroke(Path { path in
                                            path.move(to: CGPoint(x: x, y: 25))
                                            path.addLine(to: CGPoint(x: x, y: size.height))
                                        }, with: .color(.secondary.opacity(0.18)))
                                        context.draw(Text(time(evidence.duration * Double(tick) / 10)).font(.caption2),
                                                     at: CGPoint(x: min(max(x, 18), size.width - 18), y: 12))
                                    }
                                    for (index, kind) in kinds.enumerated() {
                                        let y = CGFloat(28 + index * 34)
                                        context.fill(Path(roundedRect: CGRect(x: 0, y: y + 3, width: size.width, height: 28), cornerRadius: 4), with: .color(.secondary.opacity(0.08)))
                                        for item in evidence.observations where item.kind == kind {
                                            let x = min(max(0, item.start * scale), size.width - 3)
                                            let w = max(3, (item.end - item.start) * scale)
                                            let rect = CGRect(x: x, y: y + 6, width: min(w, size.width - x), height: 22)
                                            context.fill(Path(roundedRect: rect, cornerRadius: 2), with: .color(color(kind).opacity(item.id == selected ? 1 : 0.68)))
                                        }
                                    }
                                    let x = playhead * scale
                                    context.stroke(Path { path in
                                        path.move(to: CGPoint(x: x, y: 23))
                                        path.addLine(to: CGPoint(x: x, y: size.height))
                                    }, with: .color(.red), lineWidth: 1.5)
                                }.frame(width: width, height: 28 + CGFloat(kinds.count * 34))
                                 .contentShape(Rectangle())
                                 .gesture(DragGesture(minimumDistance: 0).onChanged { value in
                                     playhead = min(evidence.duration, max(0, Double(value.location.x / width) * evidence.duration))
                                     let lane = Int((value.location.y - 28) / 34)
                                     if value.location.y >= 28, kinds.indices.contains(lane) {
                                         selected = evidence.observations.filter { $0.kind == kinds[lane] }.min {
                                             distance($0, playhead) < distance($1, playhead)
                                         }?.id
                                     }
                                 })
                            }
                        }.frame(height: 28 + CGFloat(kinds.count * 34))
                    }
                    if let item = evidence.observations.first(where: { $0.id == selected }) ??
                        evidence.observations.min(by: { distance($0, playhead) < distance($1, playhead) }) {
                        GroupBox("Evidence inspector") {
                            VStack(alignment: .leading, spacing: 6) {
                                Text(label(item.kind) + " · " + time(item.start) + " – " + time(item.end)).font(.caption).foregroundStyle(.secondary)
                                Text(item.label).textSelection(.enabled)
                                Text(item.id).font(.caption2).foregroundStyle(.secondary).textSelection(.enabled)
                            }.frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }
                    GroupBox("Chronological observations") {
                        LazyVStack(alignment: .leading, spacing: 7) {
                            ForEach(evidence.observations.sorted { ($0.start, $0.id) < ($1.start, $1.id) }) { item in
                                Button { selected = item.id; playhead = item.start } label: {
                                    HStack(alignment: .top) {
                                        Circle().fill(color(item.kind)).frame(width: 7, height: 7).padding(.top, 4)
                                        Text(time(item.start)).monospacedDigit().frame(width: 70, alignment: .leading)
                                        Text(item.label).frame(maxWidth: .infinity, alignment: .leading)
                                    }.padding(5).background(selected == item.id ? Color.accentColor.opacity(0.12) : .clear)
                                }.buttonStyle(.plain)
                            }
                        }.font(.caption)
                    }
                    Text("Evidence playhead, not video playback. Point samples do not establish continuous action. Empty lanes mean no supplied evidence, not verified absence.")
                        .font(.caption).foregroundStyle(.secondary)
                } else {
                    ContentUnavailableView("Temporal evidence unavailable", systemImage: "timeline.selection", description: Text("Select a recording with current-revision evidence."))
                }
            }.padding(24)
        }.onChange(of: evidence) { _, next in
            playhead = min(playhead, next?.duration ?? 0)
            if next?.observations.contains(where: { $0.id == selected }) != true { selected = nil }
        }.onChange(of: expectedRevision) { _, _ in playhead = 0; selected = nil; zoom = 1 }
    }
    private func distance(_ item: TemporalObservation, _ t: Double) -> Double { max(item.start - t, t - item.end, 0) }
    private func time(_ value: Double) -> String {
        let seconds = Int(max(0, value))
        return String(format: "%02d:%02d", seconds / 60, seconds % 60)
    }
    private func label(_ kind: TemporalObservation.Kind) -> String {
        switch kind {
        case .sampledFrame: return "Visual samples"
        case .preparedCaption: return "Prepared captions"
        case .inferredFrame: return "Frame descriptions"
        case .inferredInterval: return "Sampled intervals"
        case .inferredChange: return "Inferred changes"
        case .transcript: return "Transcript"
        case .suggestedInterval: return "Suggested clips"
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
