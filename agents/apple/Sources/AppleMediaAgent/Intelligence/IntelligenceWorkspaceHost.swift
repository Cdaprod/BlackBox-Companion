import SwiftUI

/// Integrates only the existing agent connection; no credential expansion or media acquisition.
struct IntelligenceWorkspaceHost: View {
    let client: AgentIntelligenceClient?
    let selection: AgentAssetReference?
    @State private var evidence: SelectedIntelligenceEvidence?
    @State private var status = "Select a registered asset to inspect."
    @State private var refresh = UUID()
    @State private var overview: IntelligenceOverview?
    @State private var overviewStatus = "Overview not requested."
    @State private var overviewRefresh = UUID()
    @State private var catalogDiscovery: AgentDiscoveryEvidence?
    @State private var catalogAsset: AgentAssetEvidence?
    @State private var catalogObservedAt: Date?
    @State private var catalogDiscoveryUnavailable = false
    @State private var catalogAssetUnavailable = false
    @State private var catalogRefreshing = false
    @State private var catalogRefresh = UUID()
    @State private var catalogGeneration = UUID()
    @State private var overviewGeneration = UUID()
    @State private var selectionGeneration = UUID()

    private struct RequestKey: Equatable {
        let selection: AgentAssetReference?
        let refresh: UUID
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text(status).font(.caption).foregroundStyle(.secondary)
                Spacer()
                Button("Refresh selected evidence", systemImage: "arrow.clockwise") { refresh = UUID() }
                    .disabled(client == nil || selection == nil)
            }.padding(10)
            HStack {
                Text(overviewStatus).font(.caption).foregroundStyle(.secondary)
                Spacer()
                Button("Refresh scoped overview") { overviewRefresh = UUID() }.disabled(client == nil)
            }.padding(.horizontal, 10).padding(.bottom, 10)
            Divider()
            IntelligenceWorkspace(client: client, selection: selection, selectedEvidence: evidence,
                                  snapshot: overview?.snapshot, models: nil, projection: overview?.projection, captionProjection: overview?.captionProjection,
                                  posterEvidence: overview?.posterEvidence,
                                  catalogDiscovery: catalogDiscovery, catalogAsset: catalogAsset, catalogObservedAt: catalogObservedAt,
                                  catalogDiscoveryUnavailable: catalogDiscoveryUnavailable, catalogAssetUnavailable: catalogAssetUnavailable,
                                  catalogRefreshing: catalogRefreshing, refreshCatalog: { catalogRefresh = UUID() })
        }
        .task(id: RequestKey(selection: selection, refresh: refresh)) { await load() }
        .task(id: overviewRefresh) {
            while !Task.isCancelled {
                await loadOverview()
                do { try await Task.sleep(for: .seconds(20)) } catch { return }
            }
        }
        .task(id: RequestKey(selection: selection, refresh: catalogRefresh)) { await loadCatalog() }
    }

    @MainActor private func loadOverview() async {
        let generation = UUID()
        overviewGeneration = generation
        guard let client else { overview = nil; overviewStatus = "No agent connection."; return }
        overviewStatus = "Reading scoped persisted intelligence…"
        do {
            let value = try await client.overview()
            guard !Task.isCancelled, overviewGeneration == generation else { return }
            overview = value
            overviewStatus = "Own-agent current eligible videos · completed jobs + admitted captions · bounded sample"
        } catch {
            guard !Task.isCancelled, overviewGeneration == generation else { return }
            overviewStatus = overview == nil ? "Scoped overview unavailable or not commissioned." : "Overview refresh unavailable · showing last verified snapshot."
        }
    }

    @MainActor private func load() async {
        let generation = UUID()
        selectionGeneration = generation
        if evidence?.matches(selection) != true { evidence = nil }
        guard let client, let selection else { evidence = nil; status = "No current selected reference or agent connection."; return }
        status = "Requesting existing selected-asset evidence…"
        do {
            let result = try await client.selectedEvidence(selection)
            guard !Task.isCancelled, selectionGeneration == generation else { return }
            evidence = result
            status = result.embedding == nil && result.temporal == nil && result.preparedCaptions.isEmpty ? "No eligible selected evidence returned." : "Selected evidence received · bounded sampled observations"
        } catch {
            guard !Task.isCancelled, selectionGeneration == generation else { return }
            status = evidence == nil ? "Selected evidence unavailable or not commissioned." : "Selected refresh unavailable · showing previous revision-matched evidence."
        }
    }

    @MainActor private func loadCatalog() async {
        let generation = UUID()
        catalogGeneration = generation
        guard let client else {
            catalogDiscovery = nil; catalogAsset = nil; catalogObservedAt = nil
            catalogRefreshing = false
            return
        }
        if catalogAsset?.localIdentifier != selection?.localIdentifier || catalogAsset?.revision != selection?.revision {
            catalogAsset = nil
        }
        catalogRefreshing = true
        defer { if catalogGeneration == generation { catalogRefreshing = false } }
        do {
            let value = try await client.discovery()
            guard !Task.isCancelled, catalogGeneration == generation else { return }
            catalogDiscovery = value
            catalogObservedAt = Date()
            catalogDiscoveryUnavailable = false
        } catch {
            guard !Task.isCancelled, catalogGeneration == generation else { return }
            catalogDiscoveryUnavailable = true
        }
        guard let selection else { catalogAsset = nil; catalogAssetUnavailable = false; return }
        do {
            let value = try await client.inspect(selection)
            guard !Task.isCancelled, catalogGeneration == generation else { return }
            catalogAsset = value
            catalogAssetUnavailable = false
        } catch {
            guard !Task.isCancelled, catalogGeneration == generation else { return }
            catalogAssetUnavailable = true
        }
    }

}
