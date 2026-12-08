import SwiftUI

/// Read-only, manually refreshed evidence. Selection changes cancel the prior request.
struct AgentEvidenceView: View {
    let client: AgentIntelligenceClient
    let reference: AgentAssetReference?
    @State private var discovery: AgentDiscoveryEvidence?
    @State private var asset: AgentAssetEvidence?
    @State private var observedAt: Date?
    @State private var discoveryUnavailable = false
    @State private var assetUnavailable = false
    @State private var refreshID = UUID()

    private struct RequestIdentity: Equatable {
        let reference: AgentAssetReference?
        let refreshID: UUID
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                HStack {
                    Text("Native intelligence evidence").font(.title2.bold())
                    Spacer()
                    Button("Refresh", systemImage: "arrow.clockwise") { refreshID = UUID() }
                }
                if let observedAt {
                    Text("Last request: " + observedAt.formatted()).font(.caption).foregroundStyle(.secondary)
                }
                GroupBox("Catalog discovery") {
                    VStack(alignment: .leading, spacing: 8) {
                        if let discovery, !discoveryUnavailable {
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
                        if let asset, let reference, !assetUnavailable,
                           asset.localIdentifier == reference.localIdentifier, asset.revision == reference.revision {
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
        .task(id: RequestIdentity(reference: reference, refreshID: refreshID)) {
            await refresh()
        }
    }

    @MainActor private func refresh() async {
        guard !Task.isCancelled else { return }
        discovery = nil; asset = nil; observedAt = nil
        discoveryUnavailable = false; assetUnavailable = false
        do {
            let result = try await client.discovery()
            guard !Task.isCancelled else { return }
            discovery = result
        } catch {
            guard !Task.isCancelled else { return }
            discoveryUnavailable = true
        }
        if let reference {
            do {
                let result = try await client.inspect(reference)
                guard !Task.isCancelled else { return }
                asset = result
            } catch {
                guard !Task.isCancelled else { return }
                assetUnavailable = true
            }
        }
        guard !Task.isCancelled else { return }
        observedAt = Date()
    }
}
