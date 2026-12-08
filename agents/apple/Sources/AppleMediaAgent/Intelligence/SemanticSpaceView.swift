import SwiftUI

/// Visualizes already projected points in ONE identified embedding space.
struct SemanticSpaceView: View {
    let projection: SemanticProjection?
    @State private var theme: String? = nil
    @State private var azimuth = 0.0
    @State private var elevation = 0.0
    @State private var selectedID: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Semantic universe").font(.title2.bold())
            if let projection, projection.valid, !projection.points.isEmpty {
                Text(projection.space.model + " · " + projection.space.dimensions.formatted() + " dimensions")
                Text("\(projection.points.count) plotted / \(projection.population) supplied sample · " + projection.method)
                    .font(.caption).foregroundStyle(.secondary)
                Picker("Theme", selection: $theme) {
                    Text("All").tag(nil as String?)
                    ForEach(projection.themes, id: \.self) { Text($0).tag(Optional($0)) }
                }
                GeometryReader { geo in
                    let marks = positions(projection, size: geo.size)
                    Canvas { context, _ in
                        for mark in marks {
                            let rect = CGRect(x: mark.location.x - 2.5, y: mark.location.y - 2.5, width: 5, height: 5)
                            context.fill(Path(ellipseIn: rect), with: .color(mark.point.id == selectedID ? .orange : .teal.opacity(0.65)))
                        }
                    }
                    .contentShape(Rectangle())
                    .gesture(SpatialTapGesture().onEnded { tap in
                        let nearest = marks.min { distance($0.location, tap.location) < distance($1.location, tap.location) }
                        selectedID = nearest.flatMap { distance($0.location, tap.location) <= 18 ? $0.point.id : nil }
                    })
                }
                .frame(minHeight: 280)
                .background(.quaternary, in: RoundedRectangle(cornerRadius: 12))
                HStack { Text("Rotate"); Slider(value: $azimuth, in: -Double.pi...Double.pi) }
                HStack { Text("Tilt"); Slider(value: $elevation, in: -Double.pi/2...Double.pi/2) }
                Button("Reset orientation") { azimuth = 0; elevation = 0 }
                if let point = projection.points.first(where: { $0.id == selectedID }) {
                    LabeledContent("Selected point", value: point.theme ?? "Unclassified")
                    Text(point.id).font(.caption).textSelection(.enabled)
                }
                Text("Projected geometry is an approximation, not an exact similarity score. Themes may be inferred.")
                    .font(.caption).foregroundStyle(.secondary)
            } else {
                ContentUnavailableView("Projection unavailable", systemImage: "point.3.connected.trianglepath.dotted",
                    description: Text("A valid model-space-bound projection is required."))
            }
        }
        .padding(24)
        .onChange(of: projection?.projectionID) { _, _ in theme = nil; selectedID = nil }
        .onChange(of: theme) { _, _ in selectedID = nil }
    }

    private struct Mark {
        let point: ProjectedPoint
        let location: CGPoint
        let depth: Double
    }

    private func positions(_ projection: SemanticProjection, size: CGSize) -> [Mark] {
        let radius = max(1e-9, projection.points.map { p in
            p.position.reduce(0) { $0 + $1 * $1 }.squareRoot()
        }.max() ?? 1)
        let scale = max(0, min(size.width, size.height) * 0.43)
        return projection.points.filter { theme == nil || $0.theme == theme }.map { p in
            let x = p.position[0] / radius, y = p.position[1] / radius, z = p.position[2] / radius
            let rx = x * cos(azimuth) + z * sin(azimuth)
            let rz = -x * sin(azimuth) + z * cos(azimuth)
            let ry = y * cos(elevation) - rz * sin(elevation)
            let depth = y * sin(elevation) + rz * cos(elevation)
            return Mark(point: p, location: CGPoint(x: size.width / 2 + CGFloat(rx) * scale,
                                                    y: size.height / 2 - CGFloat(ry) * scale), depth: depth)
        }.sorted { $0.depth < $1.depth }
    }

    private func distance(_ a: CGPoint, _ b: CGPoint) -> CGFloat {
        hypot(a.x - b.x, a.y - b.y)
    }
}
