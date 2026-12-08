import SwiftUI

/// Host-owned data and selection; this workspace never starts a model or reads Photos.
/// Mount from the existing Library Agent after coordinating its shared entrypoint.
struct IntelligenceWorkspace: View {
    let client: AgentIntelligenceClient?
    let selection: AgentAssetReference?
    let selectedEvidence: SelectedIntelligenceEvidence?
    let snapshot: IntelligenceSnapshot?
    let models: ModelRuntimeSnapshot?
    let projection: SemanticProjection?
    let captionProjection: SemanticProjection?
    let catalogDiscovery: AgentDiscoveryEvidence?
    let catalogAsset: AgentAssetEvidence?
    let catalogObservedAt: Date?
    let catalogDiscoveryUnavailable: Bool
    let catalogAssetUnavailable: Bool
    let catalogRefreshing: Bool
    let refreshCatalog: () -> Void

    private enum Page: String, CaseIterable, Identifiable {
        case activity = "Activity", catalog = "Catalog", models = "Models",
             embedding = "Embedding", universe = "Semantic universe",
             temporal = "Temporal", relationships = "Relationships"
        var id: String { rawValue }
        var symbol: String {
            switch self {
            case .activity: return "waveform.path.ecg"
            case .catalog: return "square.grid.2x2"
            case .models: return "cpu"
            case .embedding: return "square.grid.3x3"
            case .universe: return "point.3.connected.trianglepath.dotted"
            case .temporal: return "timeline.selection"
            case .relationships: return "arrow.triangle.branch"
            }
        }
    }
    @State private var page: Page = .catalog
    @State private var captionSpace = false
    @State private var captionID: String = ""
    private var captions: [PreparedCaptionEvidence] {
        selectedEvidence?.matches(selection) == true ? selectedEvidence?.preparedCaptions ?? [] : []
    }

    var body: some View {
        HStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 6) {
                Text("Intelligence").font(.headline).padding(.bottom, 8)
                ForEach(Page.allCases) { item in
                    Button { page = item } label: {
                        Label(item.rawValue, systemImage: item.symbol)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(8)
                            .background(page == item ? Color.accentColor.opacity(0.15) : Color.clear,
                                        in: RoundedRectangle(cornerRadius: 6))
                    }
                    .buttonStyle(.plain)
                    .accessibilityAddTraits(page == item ? .isSelected : [])
                }
                Spacer()
                Label("Read-only", systemImage: "lock").font(.caption).foregroundStyle(.secondary)
            }.padding(12).frame(width: 190)
            Divider()
            detail.frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    @ViewBuilder private var detail: some View {
        switch page {
        case .activity:
            TimelineView(.periodic(from: .now, by: 5)) { context in
                IntelligenceStudioView(snapshot: snapshot, now: context.date)
            }
        case .catalog:
            if client != nil { AgentEvidenceView(reference: selection, discovery: catalogDiscovery, asset: catalogAsset, observedAt: catalogObservedAt, discoveryUnavailable: catalogDiscoveryUnavailable, assetUnavailable: catalogAssetUnavailable, refreshing: catalogRefreshing, refresh: refreshCatalog) }
            else { ContentUnavailableView("Agent not connected", systemImage: "link.badge.plus") }
        case .models:
            TimelineView(.periodic(from: .now, by: 5)) { context in
                ModelRuntimeView(snapshot: models, now: context.date,
                                 storedSpace: selectedEvidence?.currentEmbedding(for: selection)?.space,
                                 history: selectedEvidence?.matches(selection) == true ? selectedEvidence?.inferenceHistory ?? [] : [],
                                 preparedCaptions: captions)
            }
        case .embedding:
            VStack(alignment: .leading, spacing: 8) {
                Picker("Publication path", selection: $captionID) {
                    Text("Direct visual").tag("")
                    ForEach(captions) { item in
                        Text("Prepared caption · " + item.seconds.formatted(.number.precision(.fractionLength(2))) + " s").tag(item.id)
                    }
                }.padding(12)
                if let item = captions.first(where: { $0.id == captionID }) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(item.caption)
                        Text("Caption producer: " + item.producer).font(.caption)
                        Text(item.admissionMode == .reviewed ? "Reviewed admission · inferred observation" : "Qualified model admission · inferred observation").font(.caption).foregroundStyle(.secondary)
                    }.padding(.horizontal, 12)
                    EmbeddingInspectorView(evidence: item.embedding).id(item.id)
                } else {
                    EmbeddingInspectorView(evidence: selectedEvidence?.currentEmbedding(for: selection))
                }
            }
            .onChange(of: selection) { _, _ in captionID = "" }
            .onChange(of: captions.map(\.id)) { _, ids in
                if !ids.contains(captionID) { captionID = "" }
                if captionID.isEmpty && selectedEvidence?.currentEmbedding(for: selection) == nil { captionID = ids.first ?? "" }
            }
            .onAppear {
                if captionID.isEmpty && selectedEvidence?.currentEmbedding(for: selection) == nil { captionID = captions.first?.id ?? "" }
            }
        case .universe:
            VStack(spacing: 8) {
                Picker("Projection space", selection: $captionSpace) {
                    Text("Direct visual").tag(false)
                    Text("Prepared caption text").tag(true)
                }.pickerStyle(.segmented).padding(12)
                SemanticSpaceView(projection: captionSpace ? captionProjection : projection)
            }
        case .temporal:
            TemporalEvidenceView(evidence: selectedEvidence?.currentTemporal(for: selection),
                                 expectedRevision: selection?.revision ?? "")
        case .relationships:
            RelationshipExplorerView(snapshot: selectedEvidence?.currentRelationships(for: selection),
                                     expectedRevision: selection?.revision ?? "")
        }
    }
}
