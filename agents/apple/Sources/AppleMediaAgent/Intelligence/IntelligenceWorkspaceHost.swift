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
                                  snapshot: overview?.snapshot, models: nil, projection: overview?.projection, captionProjection: overview?.captionProjection)
        }
        .task(id: RequestKey(selection: selection, refresh: refresh)) { await load() }
        .task(id: overviewRefresh) { await loadOverview() }
    }

    @MainActor private func loadOverview() async {
        overview = nil
        guard let client else { overviewStatus = "No agent connection."; return }
        overviewStatus = "Reading scoped persisted intelligence…"
        do {
            let value = try await client.overview()
            guard !Task.isCancelled else { return }
            overview = value
            overviewStatus = "Own-agent current eligible videos · completed jobs + admitted captions · bounded sample"
        } catch {
            guard !Task.isCancelled else { return }
            overviewStatus = "Scoped overview unavailable or not commissioned."
        }
    }

    @MainActor private func load() async {
        evidence = nil
        guard let client, let selection else { status = "No current selected reference or agent connection."; return }
        status = "Requesting existing selected-asset evidence…"
        do {
            let result = try await client.selectedEvidence(selection)
            guard !Task.isCancelled else { return }
            evidence = result
            status = result.embedding == nil && result.temporal == nil && result.preparedCaptions.isEmpty ? "No eligible selected evidence returned." : "Selected evidence received · bounded sampled observations"
        } catch {
            guard !Task.isCancelled else { return }
            status = "Selected evidence unavailable or not commissioned. Catalog inspection remains available."
        }
    }
}
