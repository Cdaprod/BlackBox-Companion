import SwiftUI

/// Pure rendering of host-owned, revision-scoped snapshots.
struct AgentEvidenceView: View {
    let reference: AgentAssetReference?
    let discovery: AgentDiscoveryEvidence?
    let asset: AgentAssetEvidence?
    let observedAt: Date?
    let discoveryUnavailable: Bool
    let assetUnavailable: Bool
    let refreshing: Bool
    let refresh: () -> Void

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                HStack {
                    Text("Native intelligence evidence").font(.title2.bold())
                    Spacer()
                    Button("Refresh", systemImage: "arrow.clockwise", action: refresh).disabled(refreshing)
                }
                if let observedAt {
                    Text("Last verified discovery: " + observedAt.formatted()).font(.caption).foregroundStyle(.secondary)
                }
                GroupBox("Catalog discovery") {
                    VStack(alignment: .leading, spacing: 8) {
                        if let discovery {
                            if discoveryUnavailable { Label("Refresh unavailable · showing last verified snapshot", systemImage: "clock").font(.caption).foregroundStyle(.orange) }
                            if let fraction = discovery.fraction {
                                ProgressView(value: fraction)
                                Text("\(discovery.processed ?? 0) / \(discovery.total ?? 0) discovered")
                            } else {
                                Text("Discovery progress unavailable")
                            }
                            Text("Policy eligible assets (backend scope): " + (discovery.eligibleAssetCount.flatMap { $0 >= 0 ? $0.formatted() : nil } ?? "Unavailable"))
                            Text("Discovery is not embedding or semantic completeness.").font(.caption).foregroundStyle(.secondary)
                        } else { Text(discoveryUnavailable ? "Discovery unavailable" : "Awaiting observation").foregroundStyle(.secondary) }
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }
                GroupBox("Selected asset · sampled intelligence") {
                    VStack(alignment: .leading, spacing: 8) {
                        if let asset, let reference,
                           asset.localIdentifier == reference.localIdentifier, asset.revision == reference.revision {
                            if assetUnavailable { Label("Refresh unavailable · previous revision-matched evidence", systemImage: "clock").font(.caption).foregroundStyle(.orange) }
                            LabeledContent("Perception", value: asset.perceptionState)
                            LabeledContent("Understanding", value: asset.understandingState)
                            Text(asset.provenanceLabel).font(.caption.bold()).foregroundStyle(.secondary)
                            Text(asset.description ?? "No description returned.")
                                .textSelection(.enabled)
                            if let keywords = asset.keywords, !keywords.isEmpty {
                                Text(keywords.joined(separator: " · ")).foregroundStyle(.secondary).textSelection(.enabled)
                            }
                        } else {
                            Text(reference == nil ? "Select an asset." : assetUnavailable ? "Evidence unavailable" : "Awaiting selected revision evidence")
                                .foregroundStyle(.secondary)
                        }
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }
            }.padding(24)
        }
    }
}
