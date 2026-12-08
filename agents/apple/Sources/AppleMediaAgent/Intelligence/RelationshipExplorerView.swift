import SwiftUI

/// Evidence-backed adjacency view; no inferred edges from projection proximity.
struct RelationshipExplorerView: View {
    let snapshot: RelationshipSnapshot?
    let expectedRevision: String
    @State private var selected: String?
    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Relationship explorer").font(.title2.bold())
            if let snapshot, snapshot.valid, snapshot.sourceRevision == expectedRevision {
                Text("Selected source · \(snapshot.edges.count) supplied relationships")
                    .foregroundStyle(.secondary)
                if snapshot.edges.isEmpty {
                    ContentUnavailableView("No relationships supplied", systemImage: "point.3.connected.trianglepath.dotted")
                } else {
                    List(snapshot.edges) { edge in
                        Button {
                            selected = edge.id
                        } label: {
                            HStack {
                                Image(systemName: "arrow.triangle.branch")
                                VStack(alignment: .leading) {
                                    Text(edge.title)
                                    Text(edge.predicate).font(.caption).foregroundStyle(.secondary)
                                }
                                Spacer()
                                Text(edge.evidenceIDs.count.formatted()).monospacedDigit()
                            }
                        }.buttonStyle(.plain)
                    }
                    if let edge = snapshot.edges.first(where: { $0.id == selected }) {
                        GroupBox("Relationship evidence") {
                            VStack(alignment: .leading) {
                                LabeledContent("Target revision", value: edge.targetRevision)
                                ForEach(Array(Set(edge.evidenceIDs)).sorted(), id: \.self) { Text($0).font(.caption).textSelection(.enabled) }
                            }.frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }
                }
            } else {
                ContentUnavailableView("Relationships unavailable", systemImage: "point.3.connected.trianglepath.dotted",
                    description: Text("Revision-matched evidence is required."))
            }
        }.padding(24)
        .onChange(of: expectedRevision) { _, _ in selected = nil }
    }
}
