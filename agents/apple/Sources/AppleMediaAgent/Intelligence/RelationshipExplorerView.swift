import SwiftUI

/// Radial adjacency graph of supplied edges only. Layout is not an embedding projection.
struct RelationshipExplorerView: View {
    let snapshot: RelationshipSnapshot?
    let expectedRevision: String
    var inspectTarget: ((AgentAssetReference) -> Void)? = nil
    @State private var selected: String?
    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                Text("Relationship explorer").font(.title2.bold())
                if let snapshot, snapshot.valid, snapshot.sourceRevision == expectedRevision {
                    Text("\(snapshot.edges.count) supplied relationships · current source")
                        .foregroundStyle(.secondary)
                    if snapshot.edges.isEmpty {
                        ContentUnavailableView("No relationships supplied", systemImage: "point.3.connected.trianglepath.dotted")
                    } else {
                        let edges = Array(snapshot.edges.prefix(12))
                        GeometryReader { geo in
                            let center = CGPoint(x: geo.size.width / 2, y: geo.size.height / 2)
                            let radius = max(25, min(geo.size.width, geo.size.height) / 2 - 75)
                            ZStack {
                                Canvas { context, _ in
                                    for (i, edge) in edges.enumerated() {
                                        let point = position(i, edges.count, center, radius)
                                        context.stroke(Path { p in p.move(to: center); p.addLine(to: point) },
                                            with: .color(edge.id == selected ? .accentColor : .secondary.opacity(0.5)),
                                            lineWidth: edge.id == selected ? 3 : 1)
                                    }
                                }
                                VStack(spacing: 3) {
                                    Image(systemName: "film.fill").font(.title)
                                    Text("Selected source").font(.caption2)
                                }.padding(12).background(.regularMaterial, in: Circle()).position(center)
                                ForEach(Array(edges.enumerated()), id: \.element.id) { i, edge in
                                    Button { selected = edge.id } label: {
                                        VStack(spacing: 3) {
                                            Image(systemName: "film").font(.title3)
                                                .padding(10).background(edge.id == selected ? Color.accentColor.opacity(0.35) : Color.secondary.opacity(0.15), in: Circle())
                                            Text(edge.title).font(.caption2).lineLimit(2).frame(width: 115)
                                        }.padding(4).background(.regularMaterial, in: RoundedRectangle(cornerRadius: 8))
                                    }.buttonStyle(.plain).position(position(i, edges.count, center, radius))
                                }
                            }
                        }.frame(height: 340).background(Color.secondary.opacity(0.05), in: RoundedRectangle(cornerRadius: 12))
                        Text("Radial layout displays supplied connections, not semantic distances.").font(.caption).foregroundStyle(.secondary)
                        if let edge = snapshot.edges.first(where: { $0.id == selected }) {
                            GroupBox("Relationship evidence") {
                                VStack(alignment: .leading, spacing: 8) {
                                    Text(edge.title).font(.headline)
                                    Text(edge.predicate)
                                    LabeledContent("Target revision", value: edge.targetRevision)
                                    if let local = edge.targetLocalIdentifier, let inspectTarget {
                                        Button("Inspect related recording") {
                                            inspectTarget(AgentAssetReference(localIdentifier: local, revision: edge.targetRevision))
                                        }
                                    }
                                    ForEach(Array(Set(edge.evidenceIDs)).sorted(), id: \.self) { Text($0).font(.caption).textSelection(.enabled) }
                                }.frame(maxWidth: .infinity, alignment: .leading)
                            }
                        }
                        GroupBox("All supplied connections") {
                            LazyVStack(alignment: .leading, spacing: 8) {
                                ForEach(snapshot.edges) { edge in
                                    Button { selected = edge.id } label: {
                                        HStack {
                                            Image(systemName: "arrow.triangle.branch")
                                            VStack(alignment: .leading) {
                                                Text(edge.title)
                                                Text(edge.predicate).font(.caption).foregroundStyle(.secondary)
                                            }
                                            Spacer()
                                            Text(edge.evidenceIDs.count.formatted()).monospacedDigit()
                                        }.padding(5)
                                    }.buttonStyle(.plain)
                                }
                            }
                        }
                        if snapshot.edges.count > edges.count {
                            Text("Graph shows first \(edges.count) edges; all supplied connections remain in the list.").font(.caption)
                        }
                    }
                } else {
                    ContentUnavailableView("Relationships unavailable", systemImage: "point.3.connected.trianglepath.dotted",
                                           description: Text("Revision-matched evidence is required."))
                }
            }.padding(24)
        }.onChange(of: snapshot) { _, next in
            if next?.edges.contains(where: { $0.id == selected }) != true { selected = nil }
        }.onChange(of: expectedRevision) { _, _ in selected = nil }
    }
    private func position(_ i: Int, _ count: Int, _ center: CGPoint, _ radius: CGFloat) -> CGPoint {
        let angle = Double(i) * 2 * Double.pi / Double(max(count, 1)) - Double.pi / 2
        return CGPoint(x: center.x + radius * CGFloat(Darwin.cos(angle)), y: center.y + radius * CGFloat(Darwin.sin(angle)))
    }
}
