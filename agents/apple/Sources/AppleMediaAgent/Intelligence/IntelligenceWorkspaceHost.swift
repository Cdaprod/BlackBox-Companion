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
    @State private var inspectedReference: AgentAssetReference?
    private var currentSelection: AgentAssetReference? { inspectedReference ?? selection }
    @State private var query = ""
    @State private var searchLayer = "All"
    @State private var searchResult: StudioSearchResult?
    @State private var searchStatus = ""
    @State private var searchRunning = false
    @State private var showingResults = false
    @State private var searchTask: Task<Void, Never>?
    @State private var searchGeneration = UUID()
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
            HStack(spacing: 8) {
                Image(systemName: "magnifyingglass")
                TextField("Search indexed media and evidence…", text: $query)
                    .textFieldStyle(.roundedBorder).onSubmit { runSearch() }
                Picker("Layer", selection: $searchLayer) {
                    ForEach(["All", "L0", "L1", "L2", "L3"], id: \.self) { Text($0) }
                }.frame(width: 105)
                Button(searchRunning ? "Cancel" : "Search") {
                    if searchRunning { clearSearch(keepQuery: true) } else { runSearch() }
                }.disabled(client == nil || (!searchRunning && query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty))
                if searchResult != nil {
                    Button(showingResults ? "Hide results" : "Results") { showingResults.toggle() }
                }
                if inspectedReference != nil { Button("Library selection") { inspectedReference = nil } }
            }.padding(10)
            if !searchStatus.isEmpty { Text(searchStatus).font(.caption).foregroundStyle(.secondary).frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, 10) }
            if showingResults, let searchResult, cache.isBound(client) {
                let groups = Dictionary(grouping: searchResult.matches) { $0.reference }
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 10) {
                        ForEach(groups.keys.sorted { (groups[$0]?.first?.score ?? 0) > (groups[$1]?.first?.score ?? 0) }, id: \.self) { key in
                            if let hits = groups[key], let first = hits.first {
                                GroupBox {
                                    VStack(alignment: .leading, spacing: 5) {
                                        HStack {
                                            Text(first.filename).font(.headline)
                                            Spacer()
                                            Button("Inspect recording") { inspectedReference = first.reference; showingResults = false }
                                        }
                                        ForEach(hits) { hit in
                                            HStack {
                                                Text("\(hit.level) · \(hit.predicate) · \(hit.coverage)")
                                                Spacer()
                                                Text("RRF " + hit.score.formatted(.number.precision(.fractionLength(4)))).monospacedDigit()
                                            }.font(.caption2).foregroundStyle(.secondary)
                                            if hit.coverage == "sampled_frames", let start = hit.start, let end = hit.end {
                                                Text("\(start.formatted(.number.precision(.fractionLength(2))))–\(end.formatted(.number.precision(.fractionLength(2)))) s").font(.caption2).foregroundStyle(.secondary)
                                            }
                                            Text(hit.text).font(.caption).textSelection(.enabled)
                                        }
                                    }.frame(maxWidth: .infinity, alignment: .leading)
                                }
                            }
                        }
                        if groups.isEmpty { Text("No authorized evidence in the bounded search shortlist.").foregroundStyle(.secondary) }
                    }.padding(10)
                }.frame(maxHeight: 270)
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
                                  catalogDiscovery: catalogDiscovery, catalogAsset: catalogAsset, catalogObservedAt: catalogObservedAt,
                                  catalogDiscoveryUnavailable: catalogDiscoveryUnavailable, catalogAssetUnavailable: catalogAssetUnavailable,
                                  catalogRefreshing: catalogRefreshing, refreshCatalog: { cache.discoveryAt = nil; cache.assetAt = nil; catalogRefresh = UUID() }, inspectTarget: { inspectedReference = $0; showingResults = false })
        }
        .onChange(of: client) { _, _ in clearSearch(); inspectedReference = nil }
        .onChange(of: cache.isBound(client)) { _, bound in if !bound { clearSearch(); inspectedReference = nil } }
        .onChange(of: selection) { _, _ in inspectedReference = nil }
        .onDisappear { clearSearch() }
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

    private func clearSearch(keepQuery: Bool = false) {
        searchTask?.cancel(); searchTask = nil; searchGeneration = UUID()
        searchRunning = false; searchResult = nil; showingResults = false
        searchStatus = ""
        if !keepQuery { query = "" }
    }
    private func runSearch() {
        guard let client else { return }
        let text = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, text.count <= 1000 else { searchStatus = "Enter 1–1000 characters."; return }
        clearSearch(keepQuery: true)
        let generation = searchGeneration
        let layer = searchLayer == "All" ? nil : searchLayer
        searchRunning = true
        searchStatus = "Searching existing indexed evidence…"
        searchTask = Task { @MainActor in
            defer { if searchGeneration == generation { searchRunning = false } }
            do {
                let result = try await client.search(text, level: layer)
                guard !Task.isCancelled, searchGeneration == generation, cache.authorized(client) else { return }
                searchResult = result; showingResults = true
                let distinct = Set(result.matches.map(\.reference)).count
                searchStatus = "\(distinct) recordings · \(result.matches.count) evidence hits · \(result.elapsedMs.formatted(.number.precision(.fractionLength(0)))) ms · " + (result.degraded ? "Lexical fallback" : "Hybrid retrieval") + " · bounded shortlist, RRF not confidence"
            } catch {
                guard !Task.isCancelled, searchGeneration == generation else { return }
                if let failure = error as? CompanionClient.ClientError, case .response(let code) = failure, [401,403].contains(code) { cache.clear(); inspectedReference = nil }
                searchStatus = failureLabel(error)
            }
        }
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
