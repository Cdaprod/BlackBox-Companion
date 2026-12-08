import SwiftUI

/// Integrates only the existing agent connection; no credential expansion or media acquisition.
struct IntelligenceWorkspaceHost: View {
    let client: AgentIntelligenceClient?
    let selection: AgentAssetReference?
    @State private var evidence: SelectedIntelligenceEvidence?
    @State private var status = "Select a registered asset to inspect."
    @State private var refresh = UUID()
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
            Divider()
            IntelligenceWorkspace(client: client, selection: selection, selectedEvidence: evidence,
                                  snapshot: nil, models: nil, projection: nil)
        }
        .task(id: RequestKey(selection: selection, refresh: refresh)) { await load() }
    }

    @MainActor private func load() async {
        evidence = nil
        guard let client, let selection else { status = "No current selected reference or agent connection."; return }
        status = "Requesting existing selected-asset evidence…"
        do {
            let result = try await client.selectedEvidence(selection)
            guard !Task.isCancelled else { return }
            evidence = result
            status = result.embedding == nil && result.temporal == nil ? "No eligible visual evidence returned." : "Selected evidence received · bounded sampled observations"
        } catch {
            guard !Task.isCancelled else { return }
            status = "Selected evidence unavailable or not commissioned. Catalog inspection remains available."
        }
    }
}
