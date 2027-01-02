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
    let posterEvidence: IntelligenceOverview.PosterEvidence?
    var unifiedCoverage: IntelligenceOverview.UnifiedCoverage? = nil
    var playbackPreparation: IntelligenceOverview.PlaybackPreparation? = nil
    let catalogDiscovery: AgentDiscoveryEvidence?
    let catalogAsset: AgentAssetEvidence?
    let catalogObservedAt: Date?
    let catalogDiscoveryUnavailable: Bool
    let catalogAssetUnavailable: Bool
    let catalogRefreshing: Bool
    let refreshCatalog: () -> Void
    var inspectTarget: ((AgentAssetReference) -> Void)? = nil

    private enum Page: String, CaseIterable, Identifiable {
        case activity = "Activity", catalog = "Catalog", models = "Models",
             embedding = "Embeddings", universe = "Universe",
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
    @State private var projectionKind = "visual"
    @State private var captionID: String = ""
    private var captions: [PreparedCaptionEvidence] {
        selectedEvidence?.matches(selection) == true ? selectedEvidence?.preparedCaptions ?? [] : []
    }

    private var currentPoster: EmbeddingEvidence? {
        selectedEvidence?.matches(selection) == true ? selectedEvidence?.posterEmbedding : nil
    }
    private var currentPosterDescription: PosterDescriptionEvidence? {
        selectedEvidence?.matches(selection) == true ? selectedEvidence?.posterDescription : nil
    }
    private var embeddingPaths: [String] {
        (currentPoster == nil ? [] : ["poster"]) + (currentPosterDescription == nil ? [] : ["posterDescription"]) + captions.map(\.id)
    }
    private func selectAvailableEmbedding() {
        if !embeddingPaths.contains(captionID) { captionID = "" }
        if captionID.isEmpty && selectedEvidence?.currentEmbedding(for: selection) == nil { captionID = embeddingPaths.first ?? "" }
    }

    var body: some View {
        VStack(spacing: 0) {
            // Keep navigation outside the detail view's intrinsic sizing.
            HStack(spacing: 8) {
                Label("Intelligence", systemImage: "cpu").font(.headline)
                Spacer()
                Label("Read-only", systemImage: "lock").font(.caption).foregroundStyle(.secondary)
            }.padding(.horizontal, 12).padding(.top, 8)
            ViewThatFits(in: .horizontal) {
                navigationTabs
                ScrollView(.horizontal, showsIndicators: true) { navigationTabs.fixedSize(horizontal: true, vertical: false) }
            }
            .padding(8)
            .fixedSize(horizontal: false, vertical: true)
            .layoutPriority(2)
            Divider()
            detail.frame(maxWidth: .infinity, maxHeight: .infinity)
                .clipped()
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private var navigationTabs: some View {
        HStack(spacing: 4) {
            ForEach(Page.allCases) { item in
                Button { page = item } label: {
                    Label(item.rawValue, systemImage: item.symbol)
                        .font(.caption.weight(page == item ? .semibold : .regular))
                        .lineLimit(1)
                        .fixedSize(horizontal: true, vertical: false)
                        .padding(.horizontal, 7).padding(.vertical, 9)
                        .background(page == item ? Color.accentColor.opacity(0.18) : Color.clear,
                                    in: RoundedRectangle(cornerRadius: 6))
                }
                .buttonStyle(.plain)
                .accessibilityIdentifier("intelligence-tab-" + item.rawValue)
                .accessibilityAddTraits(page == item ? .isSelected : [])
            }
        }
    }

    @ViewBuilder private var detail: some View {
        switch page {
        case .activity:
            TimelineView(.periodic(from: .now, by: 5)) { context in
                IntelligenceStudioView(snapshot: snapshot, now: context.date, posterEvidence: posterEvidence, unifiedCoverage: unifiedCoverage, playbackPreparation: playbackPreparation)
            }
        case .catalog:
            if client != nil { AgentEvidenceView(reference: selection, discovery: catalogDiscovery, asset: catalogAsset, observedAt: catalogObservedAt, discoveryUnavailable: catalogDiscoveryUnavailable, assetUnavailable: catalogAssetUnavailable, refreshing: catalogRefreshing, refresh: refreshCatalog) }
            else { ContentUnavailableView("Agent not connected", systemImage: "link.badge.plus") }
        case .models:
            TimelineView(.periodic(from: .now, by: 5)) { context in
                ModelRuntimeView(snapshot: models, now: context.date,
                                 corpusProjections: [projection, captionProjection, posterEvidence?.projection].compactMap { $0 },
                                 storedSpace: selectedEvidence?.currentEmbedding(for: selection)?.space,
                                 history: selectedEvidence?.matches(selection) == true ? selectedEvidence?.inferenceHistory ?? [] : [],
                                 preparedCaptions: captions)
            }
        case .embedding:
            VStack(alignment: .leading, spacing: 8) {
                Picker("Publication path", selection: $captionID) {
                    Text("Direct visual").tag("")
                    if currentPoster != nil { Text("Cached poster visual").tag("poster") }
                    if currentPosterDescription != nil { Text("Cached poster description").tag("posterDescription") }
                    ForEach(captions) { item in
                        Text("Prepared caption · " + item.seconds.formatted(.number.precision(.fractionLength(2))) + " s").tag(item.id)
                    }
                }.padding(12)
                if captionID == "poster" {
                    Text("Cached poster only · no timestamp or motion evidence").font(.caption).padding(.horizontal, 12)
                    EmbeddingInspectorView(evidence: currentPoster)
                } else if captionID == "posterDescription", let description = currentPosterDescription {
                    Text(description.caption).padding(.horizontal, 12)
                    Text("Inferred poster description · not full-video understanding").font(.caption).padding(.horizontal, 12)
                    EmbeddingInspectorView(evidence: description.embedding)
                } else if let item = captions.first(where: { $0.id == captionID }) {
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
            .onChange(of: embeddingPaths) { _, _ in selectAvailableEmbedding() }
            .onAppear { selectAvailableEmbedding() }
        case .universe:
            VStack(spacing: 8) {
                Picker("Projection space", selection: $projectionKind) {
                    Text("Direct visual").tag("visual")
                    Text("Prepared caption text").tag("caption")
                    Text("Cached posters").tag("poster")
                }.pickerStyle(.segmented).padding(12)
                if projectionKind == "poster" {
                    Text("Poster similarity · no video timestamps or motion claims")
                        .font(.caption).foregroundStyle(.secondary)
                }
                SemanticSpaceView(projection: projectionKind == "poster" ? posterEvidence?.projection : projectionKind == "caption" ? captionProjection : projection)
            }
        case .temporal:
            TemporalEvidenceView(evidence: selectedEvidence?.currentTemporal(for: selection),
                                 expectedRevision: selection?.revision ?? "")
        case .relationships:
            RelationshipExplorerView(snapshot: selectedEvidence?.currentRelationships(for: selection),
                                     expectedRevision: selection?.revision ?? "", inspectTarget: inspectTarget)
        }
    }
}
