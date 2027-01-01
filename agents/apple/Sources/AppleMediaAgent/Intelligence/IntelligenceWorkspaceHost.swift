import SwiftUI
import AppleMediaCore

@MainActor final class IntelligenceSessionCache: ObservableObject {
    private var connection: AgentIntelligenceClient?
    @Published var overview: IntelligenceOverview?
    @Published var discovery: AgentDiscoveryEvidence?
    @Published var discoveryAt: Date?
    @Published var evidence: SelectedIntelligenceEvidence?
    @Published var asset: AgentAssetEvidence?
    var overviewAt: Date?
    var evidenceAt: Date?
    var assetAt: Date?
    func bind(_ client: AgentIntelligenceClient?) {
        guard client != connection else { return }
        clear(); connection = client
    }
    func clear() {
        connection = nil
        overview = nil; discovery = nil; discoveryAt = nil; evidence = nil; asset = nil
        overviewAt = nil; evidenceAt = nil; assetAt = nil
    }
    func recent(_ date: Date?, seconds: TimeInterval = 60) -> Bool {
        guard let date else { return false }
        let age = Date().timeIntervalSince(date)
        return age >= 0 && age < seconds
    }
    func authorized(_ client: AgentIntelligenceClient) -> Bool { connection == client }
    func isBound(_ client: AgentIntelligenceClient?) -> Bool { client != nil && connection == client }
}


/// Integrates only the existing agent connection; no credential expansion or media acquisition.
struct IntelligenceWorkspaceHost: View {
    let client: AgentIntelligenceClient?
    let selection: AgentAssetReference?
    let searchResult: StudioSearchResult?
    let selectTarget: (AgentAssetReference) -> Void
    private var currentSelection: AgentAssetReference? { selection }
    @ObservedObject var cache: IntelligenceSessionCache
    private var evidence: SelectedIntelligenceEvidence? { cache.isBound(client) ? cache.evidence : nil }
    @State private var status = "Select a registered asset to inspect."
    @State private var refresh = UUID()
    private var overview: IntelligenceOverview? { cache.isBound(client) ? cache.overview : nil }
    @State private var overviewStatus = "Overview not requested."
    @State private var overviewRefresh = UUID()
    private var catalogDiscovery: AgentDiscoveryEvidence? { cache.isBound(client) ? cache.discovery : nil }
    private var catalogAsset: AgentAssetEvidence? {
        guard cache.isBound(client), let asset = cache.asset, asset.localIdentifier == currentSelection?.localIdentifier, asset.revision == currentSelection?.revision else { return nil }
        return asset
    }
    private var catalogObservedAt: Date? { cache.isBound(client) ? cache.discoveryAt : nil }
    @State private var catalogDiscoveryUnavailable = false
    @State private var catalogAssetUnavailable = false
    @State private var catalogRefreshing = false
    @State private var catalogRefresh = UUID()
    @State private var catalogGeneration = UUID()
    @State private var overviewGeneration = UUID()
    @State private var selectionGeneration = UUID()

    private struct RequestKey: Equatable {
        let client: AgentIntelligenceClient?
        let selection: AgentAssetReference?
        let refresh: UUID
    }

    var body: some View {
        VStack(spacing: 0) {
            if let selection, let result = searchResult {
                let hits = result.matches.filter { $0.reference == selection }
                if let routes = result.routes {
                    ForEach(routes.keys.sorted(), id: \.self) { name in
                        if let route = routes[name] {
                            Text("\(name.capitalized) · \(route.space?.model ?? "existing index") · \(route.space?.dimensions.map(String.init) ?? "unknown") dimensions · query \(route.metrics?.query_ms.map { String(format: "%.0f ms", $0) } ?? "unavailable") · retrieval \(route.retrieval_ms.map { String(format: "%.0f ms", $0) } ?? "unavailable")" + (route.degraded_reason.map { " · " + $0 } ?? ""))
                                .font(.caption2).foregroundStyle(.secondary)
                        }
                    }.padding(.horizontal, 10)
                }
                if !hits.isEmpty {
                    DisclosureGroup("Matching evidence · \(hits.count) hits") {
                        ForEach(hits) { hit in
                            VStack(alignment: .leading) {
                                Text("\(hit.level) · \(hit.predicate) · \(hit.coverage) · RRF \(hit.score.formatted(.number.precision(.fractionLength(4))))").font(.caption2).foregroundStyle(.secondary)
                                if let routes = hit.routes { Text(routes.keys.sorted().map { "\($0) rank \(routes[$0]?.rank ?? 0)" }.joined(separator: " · ")).font(.caption2).foregroundStyle(.secondary) }
                                if let start = hit.start, let end = hit.end { Text("\(start.formatted())–\(end.formatted()) s").font(.caption2) }
                                Text(hit.text).font(.caption).textSelection(.enabled)
                            }.frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }.padding(10)
                }
            }
            HStack {
                Text(status).font(.caption).foregroundStyle(.secondary)
                Spacer()
                Button("Refresh selected evidence", systemImage: "arrow.clockwise") { cache.evidenceAt = nil; refresh = UUID() }
                    .disabled(client == nil || currentSelection == nil)
            }.padding(10)
            HStack {
                Text(overviewStatus).font(.caption).foregroundStyle(.secondary)
                Spacer()
                Button("Refresh scoped overview") { cache.overviewAt = nil; overviewRefresh = UUID() }.disabled(client == nil)
            }.padding(.horizontal, 10).padding(.bottom, 10)
            Divider()
            IntelligenceWorkspace(client: client, selection: currentSelection, selectedEvidence: evidence,
                                  snapshot: overview?.snapshot, models: nil, projection: overview?.projection, captionProjection: overview?.captionProjection,
                                  posterEvidence: overview?.posterEvidence,
                                  unifiedCoverage: overview?.unifiedCoverage,
                                  playbackPreparation: overview?.playbackPreparation,
                                  catalogDiscovery: catalogDiscovery, catalogAsset: catalogAsset, catalogObservedAt: catalogObservedAt,
                                  catalogDiscoveryUnavailable: catalogDiscoveryUnavailable, catalogAssetUnavailable: catalogAssetUnavailable,
                                  catalogRefreshing: catalogRefreshing, refreshCatalog: { cache.discoveryAt = nil; cache.assetAt = nil; catalogRefresh = UUID() }, inspectTarget: selectTarget)
        }
        .task(id: RequestKey(client: client, selection: currentSelection, refresh: refresh)) {
            while !Task.isCancelled {
                await load()
                do { try await Task.sleep(for: .seconds(30)) } catch { return }
            }
        }
        .task(id: RequestKey(client: client, selection: nil, refresh: overviewRefresh)) {
            while !Task.isCancelled {
                await loadOverview()
                do { try await Task.sleep(for: .seconds(20)) } catch { return }
            }
        }
        .task(id: RequestKey(client: client, selection: currentSelection, refresh: catalogRefresh)) { await loadCatalog() }
    }

    private func failureLabel(_ error: Error) -> String {
        if let failure = error as? CompanionClient.ClientError, case .response(let code) = failure {
            switch code {
            case 401,403: return "Agent authorization rejected"
            case 404: return "Current reference or inspection endpoint unavailable"
            case 503: return "Bridge inspection temporarily busy"
            default: return "Bridge response HTTP " + String(code)
            }
        }
        if let failure = error as? URLError, failure.code == .timedOut { return "Bridge inspection timed out" }
        if error is DecodingError || error is SelectedEvidenceEnvelope.ContractError { return "Inspection response did not match evidence contract" }
        return "Bridge inspection unavailable"
    }

    @MainActor private func loadOverview() async {
        let generation = UUID()
        overviewGeneration = generation
        cache.bind(client)
        guard let client else { overviewStatus = "No agent connection."; return }
        if cache.recent(cache.overviewAt, seconds: 15), let snapshot = overview, cache.recent(snapshot.observedAt, seconds: 45) { overviewStatus = "Cached observation · " + snapshot.observedAt.formatted(date: .omitted, time: .standard); return }
        overviewStatus = "Reading scoped persisted intelligence…"
        do {
            let value = try await client.overview()
            guard !Task.isCancelled, overviewGeneration == generation else { return }
            guard cache.authorized(client) else { return }
            cache.overview = value; cache.overviewAt = Date()
            overviewStatus = "Own-agent current eligible videos · completed jobs + admitted captions · bounded sample"
        } catch {
            guard !Task.isCancelled, overviewGeneration == generation else { return }
            if let failure = error as? CompanionClient.ClientError, case .response(let code) = failure, [401,403].contains(code) { cache.clear() }
            let reason = failureLabel(error)
            overviewStatus = overview == nil ? reason : reason + " · showing last verified snapshot."
        }
    }

    @MainActor private func load() async {
        let generation = UUID()
        selectionGeneration = generation
        cache.bind(client)
        if evidence?.matches(currentSelection) != true { cache.evidence = nil; cache.evidenceAt = nil }
        guard let client, let selection = currentSelection else { cache.evidence = nil; status = "No current selected reference or agent connection."; return }
        if cache.recent(cache.evidenceAt), evidence?.matches(selection) == true { status = "Last verified selected evidence · cached"; return }
        status = "Requesting existing selected-asset evidence…"
        do {
            let result = try await client.selectedEvidence(selection)
            guard !Task.isCancelled, selectionGeneration == generation else { return }
            guard cache.authorized(client) else { return }
            cache.evidence = result; cache.evidenceAt = Date()
            status = result.embedding == nil && result.posterEmbedding == nil && result.temporal == nil && result.preparedCaptions.isEmpty ? "No eligible selected evidence returned." : "Selected evidence received · bounded sampled observations"
        } catch {
            guard !Task.isCancelled, selectionGeneration == generation else { return }
            if let failure = error as? CompanionClient.ClientError, case .response(let code) = failure, [401,403,404].contains(code) { cache.evidence = nil; cache.evidenceAt = nil; if code != 404 { cache.clear() } }
            let reason = failureLabel(error)
            status = evidence == nil ? reason : reason + " · showing last verified evidence."
        }
    }

    @MainActor private func loadCatalog() async {
        let generation = UUID()
        catalogGeneration = generation
        cache.bind(client)
        guard let client else {
            catalogRefreshing = false
            return
        }
        if catalogAsset?.localIdentifier != currentSelection?.localIdentifier || catalogAsset?.revision != currentSelection?.revision {
            cache.asset = nil; cache.assetAt = nil
        }
        catalogRefreshing = true
        defer { if catalogGeneration == generation { catalogRefreshing = false } }
        if !cache.recent(cache.discoveryAt) || catalogDiscovery == nil {
        do {
            let value = try await client.discovery()
            guard !Task.isCancelled, catalogGeneration == generation else { return }
            guard cache.authorized(client) else { return }
            cache.discovery = value
            cache.discoveryAt = Date()
            catalogDiscoveryUnavailable = false
        } catch {
            guard !Task.isCancelled, catalogGeneration == generation else { return }
            if let failure = error as? CompanionClient.ClientError, case .response(let code) = failure, [401,403].contains(code) { cache.clear(); return }
            catalogDiscoveryUnavailable = true
        }
        }
        guard let selection = currentSelection else { cache.asset = nil; catalogAssetUnavailable = false; return }
        if cache.recent(cache.assetAt), catalogAsset != nil { return }
        do {
            let value = try await client.inspect(selection)
            guard !Task.isCancelled, catalogGeneration == generation else { return }
            guard cache.authorized(client) else { return }
            cache.asset = value; cache.assetAt = Date()
            catalogAssetUnavailable = false
        } catch {
            guard !Task.isCancelled, catalogGeneration == generation else { return }
            if let failure = error as? CompanionClient.ClientError, case .response(let code) = failure, [401,403,404].contains(code) { cache.asset = nil; cache.assetAt = nil; if code != 404 { cache.clear() } }
            catalogAssetUnavailable = true
        }
    }

}
