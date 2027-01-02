// Native proof of concept. No video exports or application-owned image files.
import SwiftUI
import AppKit
import Photos
import AVFoundation
import AppleMediaCore
import Speech
import CryptoKit
import Darwin

// Change notifications only wake the existing persistent-token discovery loop.
// The notification itself is never used as a catalog delta or media grant.
private final class PhotoDiscoveryWakeup: NSObject, PHPhotoLibraryChangeObserver {
    private let notify: @Sendable () -> Void
    init(notify: @escaping @Sendable () -> Void) {
        self.notify = notify
        super.init()
        PHPhotoLibrary.shared().register(self)
    }
    func photoLibraryDidChange(_ changeInstance: PHChange) { notify() }
    deinit { PHPhotoLibrary.shared().unregisterChangeObserver(self) }
}

@MainActor final class Probe: ObservableObject {
    @Published var status = "Ready. Grant Photos access to inspect video representations."
    // Only one visible page is materialized; PhotoKit retains the metadata-only fetch result.
    static let pageSize = 50
    @Published private(set) var videos: [PHAsset] = []
    @Published private(set) var filenames: [String:String] = [:]
    @Published private(set) var contexts: [String:LibraryContext] = [:]
    @Published private(set) var pageOffset = 0
    @Published private(set) var libraryCount = 0
    @Published private(set) var eligibleAssetCount: Int?
    @Published private(set) var contextStatus = "Semantic context not loaded"
    @Published private(set) var photosAuthorized = false
    @Published private(set) var browsingImages = false
    @Published private(set) var oldestFirst = false
    private var library: PHFetchResult<PHAsset>?
    @Published var searchQuery = ""
    @Published private(set) var searchStatus = ""
    @Published private(set) var searchResult: StudioSearchResult?
    @Published private(set) var rankedAssets: [PHAsset]?
    private var searchTask: Task<Void,Never>?
    private var searchGeneration = UUID()
    var gridSnapshot: PHFetchResult<PHAsset>? { library }
    func clearSearch() {
        searchTask?.cancel(); searchGeneration = UUID(); searchQuery = ""; searchResult = nil; rankedAssets = nil; searchStatus = ""
        if let library { libraryCount = library.count; loadPage(0) }
    }
    func submitSearch() {
        let query = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !query.isEmpty else { clearSearch(); return }
        guard query.count <= 1000, let client = studioClient else { searchStatus = "Agent unavailable or query too long"; return }
        searchTask?.cancel(); let generation = UUID(); searchGeneration = generation
        searchStatus = "Searching existing evidence…"
        searchTask = Task { @MainActor in
            do {
                let result = try await client.search(query, level: nil)
                let authorization = PHPhotoLibrary.authorizationStatus(for: .readWrite)
                guard !Task.isCancelled, self.searchGeneration == generation, self.studioClient == client,
                      authorization == .authorized || authorization == .limited else { return }
                var seen = Set<String>(); var assets: [PHAsset] = []
                for hit in result.matches where seen.insert(hit.localIdentifier).inserted {
                    guard let asset = AssetDiscovery.asset(localIdentifier: hit.localIdentifier), asset.mediaType == .video,
                          AssetDiscovery.revision(asset) == hit.revision else { continue }
                    assets.append(asset)
                }
                self.searchResult = result; self.rankedAssets = assets; self.libraryCount = assets.count
                self.loadPage(0)
                self.searchStatus = "\(assets.count) recordings · \(result.matches.count) evidence hits · \(Int(result.elapsedMs)) ms · " + (result.degraded ? "degraded retrieval" : "hybrid retrieval") + " · ranking is not confidence"
            } catch {
                guard !Task.isCancelled, self.searchGeneration == generation else { return }
                self.searchStatus = "Search unavailable; try again."
            }
        }
    }
    func signalInterest(_ action: String, asset: PHAsset) {
        guard photosAuthorized, asset.mediaType == .video, let client else { return }
        let body: [String:Any] = ["local_identifier":asset.localIdentifier,"revision":AssetDiscovery.revision(asset),"action":action]
        Task { _ = try? await client.post("api/media/agent/intelligence/v1/interest", body, timeout: 3) }
    }
    func selectReference(_ reference: AgentAssetReference) {
        guard let asset = AssetDiscovery.asset(localIdentifier: reference.localIdentifier), AssetDiscovery.revision(asset) == reference.revision else { return }
        if let index = rankedAssets?.firstIndex(where: { $0.localIdentifier == reference.localIdentifier }) {
            let page = (index / Self.pageSize) * Self.pageSize
            if page != pageOffset { loadPage(page) }
        }
        select(reference.localIdentifier)
    }
    func selectGridAsset(_ index: Int) {
        guard let library, index >= 0, index < (rankedAssets?.count ?? library.count), !compositionPlayback else { return }
        let page = (index / Self.pageSize) * Self.pageSize
        if page != pageOffset { loadPage(page) }
        let asset = rankedAssets?[index] ?? library.object(at: index)
        select(asset.localIdentifier)
        signalInterest("select", asset: asset)
    }
    private var contextTask: Task<Void,Never>?
    private var contextGeneration = UUID()
    private var previewGeneration = UUID()
    private var nativeProxyWaiting = false
    private var nativeProxyFile: URL?
    private var nativeProxyIdentity: (local:String, revision:String, start:Double)?
    @Published private(set) var nativePreviewEnd:Double = 0
    @Published private(set) var sourcePlaybackAvailability="Availability unknown"
    private func releaseNativeProxy() {
        if let file=nativeProxyFile {try? FileManager.default.removeItem(at:file);nativeProxyFile=nil}
        nativeProxyIdentity=nil
    }
    @Published var selected: String = ""
    @Published var report = ""
    @Published var busy = false
    private var nativeQoE:NativePlaybackQoE?
    @Published var player: AVPlayer? = nil {
        didSet { if oldValue !== player { nativeQoE?.finish("cancelled");nativeQoE=nil } }
    }
    @Published private(set) var compositionPlayback = false
    @Published private(set) var playbackCaption = ""
    @Published private(set) var playbackPosition: Double = 0
    private var playbackWorker: Task<Void,Error>?
    private var requests: [PHImageRequestID] = []
    private var client: CompanionClient?
    private var networkRetryGrant: (key:String,local:String,revision:String,expires:ContinuousClock.Instant)?
    private var automaticNetworkGrant = false
    private var nextNetworkAdmission=ContinuousClock.now
    private var audioGrantSynced:String?
    private var audioGrantUpdate:Task<(enabled:Bool,speech:Bool),Error>?
    private var audioGrantGeneration=UUID()
    private var nextAudioPoll=ContinuousClock.now
    let studioCache = IntelligenceSessionCache()
    var studioClient: AgentIntelligenceClient? { photosAuthorized ? client.map { AgentIntelligenceClient(client: $0) } : nil }
    var studioSelection: AgentAssetReference? {
        guard photosAuthorized, let asset = videos.first(where: { $0.localIdentifier == selected }) ?? AssetDiscovery.asset(localIdentifier: selected) else { return nil }
        return AgentAssetReference(localIdentifier: asset.localIdentifier, revision: AssetDiscovery.revision(asset))
    }
    private var poller: Task<Void,Never>?
    private var thumbnailPoller: Task<Void,Never>?
    @Published private(set) var updateRequested = false
    @Published private(set) var updateStatus = ""
    private var updateGeneration = UUID()
    private var discoveryRunning = false
    private var thumbnailRunning = false

    func requestUpdate() {
        guard !updateRequested else { return }
        let receipt = support.appendingPathComponent("update-helper-path")
        guard let raw = try? String(contentsOf: receipt, encoding: .utf8) else {
            updateStatus = "Run the repository commissioning helper once to register updates."
            return
        }
        let path = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        let helper = URL(fileURLWithPath: path)
        guard path.hasPrefix("/"), helper.lastPathComponent == "Commission PhotoKit Agent.command",
              FileManager.default.isExecutableFile(atPath: path) else {
            updateStatus = "Registered update helper unavailable; use the repository helper."
            return
        }
        updateRequested = true
        let generation = UUID()
        updateGeneration = generation
        updateStatus = "Update requested · draining active native work"
        Task { [weak self] in
            guard let self else { return }
            let deadline = ContinuousClock.now.advanced(by: .seconds(120))
            while self.updateRequested && self.updateGeneration == generation {
                let pending = [(self.busy, "native job"), (self.previewLoading, "preview"), (self.discoveryRunning, "discovery checkpoint"), (self.thumbnailRunning, "thumbnail batch"), (self.contextLoading, "context refresh")].filter { $0.0 }.map { $0.1 }
                if pending.isEmpty { break }
                self.updateStatus = "Update draining · " + pending.joined(separator: ", ")
                if ContinuousClock.now >= deadline {
                    self.updateRequested = false
                    self.updateStatus = "Update deferred · still active: " + pending.joined(separator: ", ")
                    return
                }
                try? await Task.sleep(nanoseconds: 250_000_000)
            }
            guard self.updateRequested, self.updateGeneration == generation else { return }
            self.player?.pause()
            self.player = nil
            self.releaseNativeProxy()
            if NSWorkspace.shared.open(helper) {
                self.updateStatus = "Updater opened · native intake paused until relaunch"
                let lock = self.support.appendingPathComponent(".agent-upgrade-lock")
                let startupDeadline = ContinuousClock.now.advanced(by: .seconds(30))
                var sawLock = false
                while self.updateRequested && self.updateGeneration == generation {
                    if FileManager.default.fileExists(atPath: lock.path) {
                        sawLock = true
                    } else if sawLock || ContinuousClock.now >= startupDeadline {
                        self.resumeAfterUpdate()
                        return
                    }
                    try? await Task.sleep(nanoseconds: 500_000_000)
                }
            } else {
                self.updateRequested = false
                self.updateStatus = "Could not open update helper."
            }
        }
    }

    func resumeAfterUpdate() {
        guard !FileManager.default.fileExists(atPath: support.appendingPathComponent(".agent-upgrade-lock").path) else {
            updateStatus = "Updater still active · native intake remains paused"
            return
        }
        updateGeneration = UUID()
        updateRequested = false
        updateStatus = "Native intake resumed · see updater output for installation status"
    }
    private var discoveryTask: Task<Void,Never>?
    private var photoDiscoveryWakeup: PhotoDiscoveryWakeup?
    private var photoChangeGeneration: UInt64 = 0
    private var contextRefreshTask: Task<Void,Never>?
    private var contextLoading = false
    private var previewLoading = false
    @Published var agentStatus = "Awaiting native work"
    @Published private(set) var connectionStatus = "Checking local pairing"
    @Published private(set) var thumbnailStatus = "Thumbnail service awaiting first observation"
    @Published private(set) var playbackStatus = "No active native sequence"
    @Published private(set) var discoveryStatus = "Catalog status awaiting first observation"
    private var identities: [String:[String:Any]] = [:]
    private let support = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/BlackBoxCompanion")

    init() {
        ManagedAcquisition.cleanupAbandoned()
        CompositionEncoding.cleanupAbandoned()
        do {
            client = try CompanionClient(configuration:support.appendingPathComponent("apple-agent.json"))
            connectionStatus = "Pairing loaded · awaiting bridge connection"
        } catch {
            let exists = FileManager.default.fileExists(atPath: support.appendingPathComponent("apple-agent.json").path)
            connectionStatus = exists ? "Pairing configuration unreadable · review existing configuration" : "Agent not paired"
        }
        if PHPhotoLibrary.authorizationStatus(for:.readWrite) == .authorized || PHPhotoLibrary.authorizationStatus(for:.readWrite) == .limited {authorize()}
    }
    func startAgent() async {
        guard let client, poller == nil else {return}
        // Discovery has its own lifecycle; playback and job polling remain responsive.
            discoveryTask=Task { [weak self] in
                while !Task.isCancelled {
                    guard let self else {return}
                    if self.photosAuthorized && self.photoDiscoveryWakeup == nil {
                        self.photoDiscoveryWakeup = PhotoDiscoveryWakeup { [weak self] in
                            Task { @MainActor [weak self] in self?.photoChangeGeneration &+= 1 }
                        }
                    } else if !self.photosAuthorized {
                        self.photoDiscoveryWakeup = nil
                    }
                    let generation = self.photoChangeGeneration
                    if !self.updateRequested {
                        self.discoveryRunning = true
                        await self.discoverLibrary(client)
                        self.discoveryRunning = false
                    }
                    // Coalesce bursts, but retain the periodic recovery poll if
                    // notifications are missed or Photos is not authorized.
                    var quietTicks = 0
                    for tick in 0..<60 {
                        do { try await Task.sleep(nanoseconds:1_000_000_000) } catch { return }
                        if self.photoChangeGeneration != generation {
                            quietTicks += 1
                            if quietTicks >= 2 || tick >= 5 { break }
                        }
                    }
                }
            }
            contextRefreshTask=Task { [weak self] in
                while !Task.isCancelled {
                    try? await Task.sleep(nanoseconds:30_000_000_000)
                    guard !Task.isCancelled, let self else {return}
                    if !self.updateRequested && !self.contextLoading && self.photosAuthorized && NSApp.isActive {self.refreshContext()}
                }
            }
            // Independent lightweight PhotoKit thumbnail lane. Source posters
            // remain responsive while the analysis or video sampler is busy.
            thumbnailPoller=Task { [weak self] in
                while !Task.isCancelled {
                    guard let self else {return}
                    if self.photosAuthorized && !self.updateRequested {
                        self.thumbnailRunning = true
                        await self.pollThumbnails(client)
                        self.thumbnailRunning = false
                    }
                    try? await Task.sleep(nanoseconds:2_000_000_000)
                }
            }
            poller=Task { [weak self] in
                var idleDelay: UInt64 = 1_000_000_000
                var errorDelay: UInt64 = 2_000_000_000
                while !Task.isCancelled {
                    guard let self else {return}
                    var delay = idleDelay
                    do {
                        if self.nativeProxyWaiting && !self.updateRequested && !self.busy {
                            _=await self.pollBrowserPreview(client,selectedPreview:true)
                        } else if !self.updateRequested && !self.busy && !self.previewLoading {
                            let playbackHandled = await self.pollPlayback(client)
                            let renderHandled = playbackHandled || Task.isCancelled || self.updateRequested ? true : await self.pollRenderSource(client)
                            let browserHandled = renderHandled || Task.isCancelled || self.updateRequested ? true : await self.pollBrowserPreview(client)
                            let durableHandled = browserHandled || Task.isCancelled || self.updateRequested ? true : await self.pollDurablePilot(client)
                            let capabilityHandled = durableHandled || Task.isCancelled || self.updateRequested ? true : await self.pollCapability(client)
                            let handled = capabilityHandled || Task.isCancelled || self.updateRequested ? true : await self.pollMetadata(client)
                            if !self.updateRequested && !handled && !self.busy && !self.previewLoading && !Task.isCancelled {
                                self.busy=true
                                defer {self.busy=false}
                                if UserDefaults.standard.bool(forKey:"automaticCloudHydration"),
                                   self.networkRetryGrant.map({$0.expires<=ContinuousClock.now}) ?? true,
                                   self.nextNetworkAdmission<=ContinuousClock.now {
                                    self.nextNetworkAdmission=ContinuousClock.now.advanced(by:.seconds(30))
                                    do {
                                        let offer=try await client.post("api/media/agent/network-frontier",timeout:8)
                                        if let j=offer["job"] as? [String:Any],let key=j["key"] as? String,
                                           let local=j["local_identifier"] as? String,let rev=j["revision"] as? String {
                                            self.networkRetryGrant=(key,local,rev,ContinuousClock.now.advanced(by:.seconds(300)))
                                            self.automaticNetworkGrant=true
                                        }
                                    } catch { self.agentStatus="Network offer unavailable · retrying" }
                                }
                                var claimBody:[String:Any]=[:]
                                if let grant=self.networkRetryGrant,grant.expires>ContinuousClock.now,
                                   (!self.automaticNetworkGrant || UserDefaults.standard.bool(forKey:"automaticCloudHydration")) {
                                    claimBody["network_grant_key"]=grant.key
                                }
                                let reply=try await client.post("api/media/agent/claim",claimBody)
                                self.connectionStatus = "Paired · bridge connected"
                                if let job=reply["job"] as? [String:Any] {
                                    await self.execute(job,client:client)
                                    // A completed lease must not impose a fixed ten-second delay.
                                    idleDelay=500_000_000
                                    delay=100_000_000
                                } else {
                                    idleDelay=min(4_000_000_000,max(500_000_000,idleDelay*2))
                                    delay=idleDelay
                                    await self.pollAudio(client)
                                }
                            } else if handled {
                                idleDelay=500_000_000
                                delay=500_000_000
                            }
                        }
                        errorDelay=2_000_000_000
                    } catch {
                        self.connectionStatus="Bridge connection unavailable · retrying securely"
                        delay=errorDelay
                        errorDelay=min(10_000_000_000,errorDelay*2)
                    }
                    try? await Task.sleep(nanoseconds:delay)
                }
            }
    }
    private func audioConsent()->(enabled:Bool,speech:Bool) {
        let authorization=PHPhotoLibrary.authorizationStatus(for:.readWrite)
        let enabled=UserDefaults.standard.bool(forKey:"localAudioIntelligence") && photosAuthorized &&
            (authorization == .authorized || authorization == .limited)
        return (enabled,enabled && UserDefaults.standard.bool(forKey:"localSpeechIntelligence") && SFSpeechRecognizer.authorizationStatus() == .authorized)
    }
    private func memoryPressureSafe()->Bool {
        var level:Int32=0;var size=MemoryLayout<Int32>.size
        return sysctlbyname("kern.memorystatus_vm_pressure_level",&level,&size,nil,0)==0 && level==1
    }
    private func audioWorkPermitted(speech:Bool)->Bool {
        let consent=audioConsent()
        return consent.enabled && (!speech || consent.speech) && !Task.isCancelled && !updateRequested && !previewLoading &&
            !ProcessInfo.processInfo.isLowPowerModeEnabled && [.nominal,.fair].contains(ProcessInfo.processInfo.thermalState) && memoryPressureSafe()
    }
    private func syncAudioGrant(_ client:CompanionClient) async throws -> (enabled:Bool,speech:Bool) {
        let previous=audioGrantUpdate,generation=UUID()
        let update=Task { @MainActor in
            _=try? await previous?.value
            // Read current consent after preceding writes finish, never a captured toggle value.
            let consent=self.audioConsent()
            let key="\(consent.enabled):\(consent.speech)"
            if self.audioGrantSynced != key {
                do {
                    _=try await client.post("api/media/agent/audio/grant",["enabled":consent.enabled,"speech":consent.speech],timeout:5)
                    self.audioGrantSynced=key
                } catch {self.audioGrantSynced=nil;throw error}
            }
            return consent
        }
        audioGrantUpdate=update;audioGrantGeneration=generation
        defer {if audioGrantGeneration == generation {audioGrantUpdate=nil}}
        return try await update.value
    }
    // Borrow only the current automatic visual processing copy. The visual
    // owner keeps cleanup and byte accounting; audio retains its own grant.
    private func shareManagedAudio(_ source:ManagedAcquisition.Source,visualKey:String,acquisitionID:String,
                                   local:String,revision:String,deadline:ContinuousClock.Instant,client:CompanionClient) async {
        func permitted(_ speech:Bool)->Bool {
            guard ContinuousClock.now<deadline,UserDefaults.standard.bool(forKey:"automaticCloudHydration"),
                  audioWorkPermitted(speech:speech),let current=AssetDiscovery.asset(localIdentifier:local) else {return false}
            return AssetDiscovery.revision(current)==revision
        }
        guard permitted(false),deadline>ContinuousClock.now.advanced(by:.seconds(15)) else {return}
        do {
            let consent=try await syncAudioGrant(client)
            guard consent.enabled,permitted(consent.speech) else {return}
            let reply=try await client.post("api/media/agent/audio/claim-shared/"+visualKey,timeout:5)
            guard let job=reply["job"] as? [String:Any],let lease=job["lease"] as? String,
                  job["local_identifier"] as? String == local,job["revision"] as? String == revision,
                  job["shared_acquisition"] as? String == acquisitionID,job["network_allowed"] as? Bool == false,
                  let start=job["start_us"] as? Int64,let end=job["end_us"] as? Int64,
                  start>=0,end>start,end-start<=30_000_000 else {return}
            let speech=consent.speech && job["speech"] as? Bool == true
            var result:[String:Any]=["state":"cancelled"]
            if permitted(speech),let active=try? await client.post("api/media/agent/audio/"+lease+"/active",timeout:3),
               active["active"] as? Bool == true,permitted(speech) {
                let classify=(job["classify"] as? Bool ?? false) || speech
                let worker=Task.detached(priority:.utility) {
                    try await AudioEvidence.analyze(AVURLAsset(url:source.url),start:start,end:end,classify:classify,speech:speech)
                }
                let watchdog=Task {
                    while !Task.isCancelled {
                        try? await Task.sleep(nanoseconds:1_000_000_000)
                        if Task.isCancelled {return}
                        let active=permitted(speech) ? (try? await client.post("api/media/agent/audio/"+lease+"/active",timeout:3)) : nil
                        if active?["active"] as? Bool != true || !permitted(speech) {worker.cancel();return}
                    }
                }
                defer {watchdog.cancel()}
                do {result=try await withTaskCancellationHandler(operation:{try await worker.value},onCancel:{worker.cancel()})}
                catch {result=["state":worker.isCancelled ? "cancelled":"unavailable"]}
            }
            // Consent/revision changes must not publish acoustic or speech evidence.
            if !permitted(speech) {result=["state":"cancelled"]}
            let current=audioConsent()
            if !current.enabled || (speech && !current.speech) {_=try await syncAudioGrant(client);return}
            _=try await client.post("api/media/agent/audio/"+lease+"/receipt",result,timeout:5)
        } catch {audioGrantSynced=nil}
    }

    private func pollAudio(_ client:CompanionClient) async {
        guard nextAudioPoll<=ContinuousClock.now else {return}
        nextAudioPoll=ContinuousClock.now.advanced(by:.seconds(15))
        do {
            let consent=try await syncAudioGrant(client)
            guard consent.enabled,audioWorkPermitted(speech:consent.speech) else {return}
            let reply=try await client.post("api/media/agent/audio/claim",timeout:5)
            guard let job=reply["job"] as? [String:Any],let lease=job["lease"] as? String,
                  let local=job["local_identifier"] as? String,let rev=job["revision"] as? String,
                  let start=job["start_us"] as? Int64,let end=job["end_us"] as? Int64,
                  let networkAllowed=job["network_allowed"] as? Bool else {return}
            let speech=consent.speech && (job["speech"] as? Bool == true)
            let acquisition=job["acquisition"] as? [String:Any]
            let acquisitionID=acquisition?["id"] as? String
            var acquired:ManagedAcquisition.Source?
            var acquisitionState="unused"
            let acquisitionMeter=ManagedAcquisition.Meter()
            defer {
                acquired?.cleanup()
                if let acquisitionID {
                    let count=acquired?.bytes ?? 0,state=acquisitionState
                    Task {_=try? await client.post("api/media/agent/acquisition/"+acquisitionID+"/receipt",(acquired == nil ? acquisitionMeter.receipt(state:state) : ["actual_bytes":count,"state":state]),timeout:5)}
                }
            }
            var result:[String:Any]=["state":"unavailable"]
            if let asset=AssetDiscovery.asset(localIdentifier:local),AssetDiscovery.revision(asset)==rev,audioWorkPermitted(speech:speech) {
                var (source,cloud)=await MediaAccess.localAudioSource(asset) {
                    self.audioWorkPermitted(speech:speech) && AssetDiscovery.revision(asset)==rev
                }
                if source == nil,networkAllowed,let acquisitionID,
                   let maximum=acquisition?["max_source_bytes"] as? Int,let unmetered=acquisition?["unmetered_only"] as? Bool,
                   audioWorkPermitted(speech:speech) {
                    acquisitionState="failed"
                    let worker=Task {try await ManagedAcquisition.acquire(asset,maximumBytes:maximum,unmeteredOnly:unmetered,meter:acquisitionMeter)}
                    let watchdog=Task {
                        while !Task.isCancelled {
                            try? await Task.sleep(nanoseconds:1_000_000_000)
                            if Task.isCancelled {return}
                            let active=try? await client.post("api/media/agent/acquisition/"+acquisitionID+"/active",timeout:3)
                            if !audioWorkPermitted(speech:speech) || active?["active"] as? Bool != true {worker.cancel();return}
                        }
                    }
                    do {
                        acquired=try await withTaskCancellationHandler(operation:{try await worker.value},onCancel:{worker.cancel()})
                        if let acquired {source=AVURLAsset(url:acquired.url);acquisitionState="completed"}
                    } catch ManagedAcquisition.Failure.networkPolicy {acquisitionState="unused";result=["state":"cancelled"]}
                    catch {if ManagedAcquisition.wasCancelled(error) || Task.isCancelled {acquisitionState="cancelled"};result=["state":"unavailable","failure_reason":ManagedAcquisition.failureCode(error)]}
                    watchdog.cancel()
                }
                if let source,audioWorkPermitted(speech:speech) {
                    let active=try? await client.post("api/media/agent/audio/"+lease+"/active",timeout:3)
                    if active?["active"] as? Bool == true,audioWorkPermitted(speech:speech),AssetDiscovery.revision(asset)==rev {
                        let classify=(job["classify"] as? Bool ?? false) || speech
                        let worker=Task.detached(priority:.utility) {try await AudioEvidence.analyze(source,start:start,end:end,classify:classify,speech:speech)}
                        let watchdog=Task {
                            while !Task.isCancelled {
                                try? await Task.sleep(nanoseconds:1_000_000_000)
                                if Task.isCancelled {return}
                                let permitted=audioWorkPermitted(speech:speech)
                                let active=permitted ? (try? await client.post("api/media/agent/audio/"+lease+"/active",timeout:3)) : nil
                                if active?["active"] as? Bool != true {worker.cancel();return}
                            }
                        }
                        defer{watchdog.cancel()}
                        do {result=try await withTaskCancellationHandler(operation:{try await worker.value},onCancel:{worker.cancel()})}
                        catch {result=["state":worker.isCancelled ? "cancelled":"unavailable"]}
                    } else {result=["state":"cancelled"]}
                } else if source != nil {result=["state":"cancelled"]}
                else if cloud && !networkAllowed {result=["state":"network_required"]}
                if AssetDiscovery.revision(asset) != rev {result=["state":"cancelled"]}
            }
            let current=audioConsent()
            if !current.enabled || (speech && !current.speech) {
                _=try await syncAudioGrant(client)
                return
            }
            if Task.isCancelled || updateRequested {result=["state":"cancelled"]}
            _=try await client.post("api/media/agent/audio/"+lease+"/receipt",result,timeout:8)
        } catch {audioGrantSynced=nil}
    }
    @Published var acquisitionSummary="Loading acquisition policy…"
    private var acquisitionEpoch=0
    func refreshAcquisitionPolicy() {
        guard let client else {return}
        Task {
            do {
                let value=try await client.post("api/media/agent/acquisition/policy",timeout:5)
                acquisitionEpoch=value["epoch"] as? Int ?? 0
                let policy=value["policy"] as? [String:Any] ?? [:]
                let enabled=policy["enabled"] as? Bool == true,paused=policy["paused"] as? Bool == true
                acquisitionSummary="Policy: \(enabled ? (paused ? "Paused":"Authorized") : "Revoked") · \((value["active"] as? [Any])?.count ?? 0) active · \(value["daily_accounted_source_bytes"] as? Int ?? 0) accounted bytes today · \(policy["max_per_hour"] as? Int ?? 0) requests/hour"
                let states=value["states"] as? [String:Any] ?? [:]
                acquisitionSummary += "\nTemporary budget \((policy["temporary_budget_bytes"] as? Int ?? 0)/1073741824) GiB · daily source budget \((policy["daily_source_bytes"] as? Int ?? 0)/1073741824) GiB · source ceiling \((policy["max_source_bytes"] as? Int ?? 0)/1048576) MiB · unmetered only: \(policy["unmetered_only"] as? Bool ?? true) · failed \(states["failed"] as? Int ?? 0) · expired \(states["expired"] as? Int ?? 0)"

            } catch {acquisitionSummary="Acquisition policy unavailable"}
        }
    }
    func controlAcquisition(_ action:String) {
        guard let client else {return}
        Task {
            _=try? await client.post("api/media/agent/acquisition/control",["expected_epoch":acquisitionEpoch,"action":action],timeout:5)
            refreshAcquisitionPolicy()
        }
    }

    func updateAudioSettings() {
        guard let client else {return}
        audioGrantSynced=nil
        Task {
            do {_=try await syncAudioGrant(client)}
            catch {audioGrantSynced=nil}
        }
    }
    private var nextRenderSourcePoll=ContinuousClock.now
    private func pollRenderSource(_ client: CompanionClient) async -> Bool {
        guard RenderAdmissionPolicy.canAdmit(photosAuthorized:photosAuthorized,updateRequested:updateRequested,previewLoading:previewLoading),!busy,
              ContinuousClock.now>=nextRenderSourcePoll else {return false}
        busy=true;defer {busy=false}
        do {
            await RenderSourceWorker.recoverManagedCopies(client)
            guard RenderAdmissionPolicy.canAdmit(photosAuthorized:photosAuthorized,updateRequested:updateRequested,previewLoading:previewLoading) else {return false}
            let reply:[String:Any]
            do {
                reply=try await client.post("api/media/agent/render-sources/claim",["native_local":localReviewAvailable,"native_multitrack":localReviewAvailable,"native_managed":localReviewAvailable,"jit_source_transfer":localReviewAvailable],timeout:5)
            } catch CompanionClient.ClientError.response(422) {
                // Older bridge schema rejected the request before claiming work.
                // Preserve rollback compatibility; do not retry ambiguous transport failures.
                guard RenderAdmissionPolicy.canAdmit(photosAuthorized:photosAuthorized,updateRequested:updateRequested,previewLoading:previewLoading) else {return false}
                do {
                    reply=try await client.post("api/media/agent/render-sources/claim",["native_local":localReviewAvailable,"native_multitrack":localReviewAvailable,"native_managed":localReviewAvailable],timeout:5)
                } catch CompanionClient.ClientError.response(422) {
                    guard RenderAdmissionPolicy.canAdmit(photosAuthorized:photosAuthorized,updateRequested:updateRequested,previewLoading:previewLoading) else {return false}
                    reply=try await client.post("api/media/agent/render-sources/claim",["native_local":localReviewAvailable],timeout:5)
                }
            }
            guard let job=reply["job"] as? [String:Any] else {return false}
            let local=["native_local","native_managed"].contains(job["mode"] as? String ?? "") || job["jit_source_transfer"] as? Bool == true
            do {
                // An update closes admission, but drains already claimed work.
                // Worker authority, source identity and cancellation remain enforced.
                try await RenderSourceWorker.process(job,client:client,permitted:{
                    RenderAdmissionPolicy.canContinue(photosAuthorized:self.photosAuthorized,previewLoading:self.previewLoading,requiresLocalReview:local,localReviewAvailable:self.localReviewAvailable)})
            } catch {
                if let key=job["session_id"] as? String,key.count==48,key.allSatisfy({"0123456789abcdef".contains($0)}) {
                    let reason=local ? RenderSourceWorker.failureCode(error) : "unavailable"
                    _=try? await client.post("api/media/agent/render-sources/"+key+"/fail",["reason":reason],timeout:5)
                }
            }
            return true
        } catch {
            nextRenderSourcePoll=ContinuousClock.now.advanced(by:.seconds(30))
            return false
        }
    }
    private var nextDurableCleanup=ContinuousClock.now
    private func pollDurablePilot(_ client:CompanionClient) async -> Bool {
        guard photosAuthorized,!updateRequested,!busy,!previewLoading else {return false}
        busy=true;defer {busy=false}
        do {
            if ContinuousClock.now>=nextDurableCleanup {
                nextDurableCleanup=ContinuousClock.now.advanced(by:.seconds(60))
                await BrowserPreviewWorker.recoverOriginals(client:client,permitted:{
                    self.photosAuthorized && !self.previewLoading && !self.updateRequested && self.memoryPressureSafe()
                })
                await BrowserPreviewWorker.cleanupDurable(client:client)
            }
            let reply=try await client.post("api/media/agent/durable/claim",timeout:30)
            guard let job=reply["job"] as? [String:Any] else {return false}
            await BrowserPreviewWorker.durablePilot(job,client:client,permitted:{
                self.photosAuthorized && !self.previewLoading && !self.updateRequested &&
                [.nominal,.fair].contains(ProcessInfo.processInfo.thermalState) && self.memoryPressureSafe()
            })
            return true
        } catch {return false}
    }
    private func pollBrowserPreview(_ client: CompanionClient,selectedPreview:Bool=false) async -> Bool {
        guard photosAuthorized, !updateRequested, !busy, !previewLoading || selectedPreview else {return false}
        busy=true;defer {busy=false}
        do {
            let reply=try await client.post("api/media/agent/browser-previews/claim",timeout:5)
            guard let job=reply["job"] as? [String:Any] else {return false}
            do {try await BrowserPreviewWorker.process(job,client:client)}
            catch {
                if let key=job["session_id"] as? String,key.count==48,key.allSatisfy({ "0123456789abcdef".contains($0) }) {
                    let reason=(error as? BrowserPreviewWorker.Failure)?.rawValue ?? ManagedAcquisition.failureCode(error)
                    _=try? await client.post("api/media/agent/browser-previews/"+key+"/fail",["reason":reason,"details":ManagedAcquisition.failureDetails(error)],timeout:5)
                }
            }
            return true
        } catch {return false}
    }
    private func pollThumbnails(_ client: CompanionClient) async {
        do {
            let reply = try await client.post("api/media/agent/thumbnails/claim",timeout:8)
            guard let jobs=reply["items"] as? [[String:Any]] else {return}
            thumbnailStatus="Thumbnail service connected"
            guard !jobs.isEmpty else {return}
            let result=await PhotoThumbnailProvider.shared.resolve(jobs)
            _=try await client.post("api/media/agent/thumbnails/result",["items":result],timeout:25)
        } catch CompanionClient.ClientError.response(404) {
            // Bridge has not been commissioned with lightweight poster routes.
        } catch {
            // Transient delivery failure must not restart discovery or media analysis.
            thumbnailStatus="Thumbnail delivery temporarily unavailable · saved catalog retained"
        }
    }

    private func playbackActive(_ job: PlaybackJob, client: CompanionClient) async throws -> Bool {
        let reply = try await client.post("api/media/agent/playback-sessions/"+job.sessionID+"/active", timeout: 5)
        return reply["active"] as? Bool == true
    }

    private func playbackEvent(_ job: PlaybackJob, event: String, client: CompanionClient) async throws {
        let reply = try await client.post("api/media/agent/playback-sessions/"+job.sessionID+"/event",
                                          ["manifest_id":job.manifestID,"event":event], timeout: 5)
        let expected = event == "started" ? "playing" : event == "completed" ? "completed" : "failed"
        guard reply["state"] as? String == expected else { throw PlaybackError.inactive }
    }

    private func elapsed(_ began: ContinuousClock.Instant) -> Double {
        let d = began.duration(to: ContinuousClock.now).components
        return Double(d.seconds) + Double(d.attoseconds)/1e18
    }

    func stopPlayback() {
        if compositionPlayback {
            player?.pause(); playbackWorker?.cancel()
        } else if !busy && !previewLoading {
            previewGeneration=UUID();player?.pause();player=nil;releaseNativeProxy()
        }
    }

    private var localReviewAvailable: Bool {
        PlaybackJob.localReviewAvailable(hasPlayer: player != nil,
            paused: player?.timeControlStatus == .paused, rate: player?.rate ?? 0,
            compositionActive: compositionPlayback)
    }

    private func pollPlayback(_ client: CompanionClient) async -> Bool {
        let auth = PHPhotoLibrary.authorizationStatus(for: .readWrite)
        guard !busy, !previewLoading, localReviewAvailable, auth == .authorized || auth == .limited else { return false }
        let previousPreview = player
        let previousSelection = selected
        busy=true;defer {busy=false}
        let began=ContinuousClock.now
        var claimed: PlaybackJob?
        do {
            try Task.checkCancellation()
            let reply: [String:Any]
            do { reply=try await client.post("api/media/agent/playback-sessions/claim",timeout:5) }
            catch CompanionClient.ClientError.response(404) { return false }
            if reply["job"] is NSNull { return false }
            guard let raw=reply["job"] as? [String:Any] else {throw PlaybackError.invalidJob}
            let job=try PlaybackJob.parse(raw);claimed=job
            guard !Task.isCancelled, !updateRequested, !previewLoading, localReviewAvailable,
                  player === previousPreview, selected == previousSelection else {throw PlaybackError.inactive}
            player=nil
            compositionPlayback=true;playbackCaption="";playbackPosition=0
            defer {
                player?.pause();player?.replaceCurrentItem(with:nil);player=previousPreview
                playbackWorker=nil;compositionPlayback=false;playbackCaption="";playbackPosition=0
            }
            try Task.checkCancellation()
            let worker=Task {try await self.runPlayback(job,client:client,began:began)}
            playbackWorker=worker
            let monitor=Task {
                while !Task.isCancelled {
                    do {
                        try await Task.sleep(nanoseconds:3_000_000_000)
                        guard try await self.playbackActive(job,client:client) else {throw PlaybackError.inactive}
                        try Task.checkCancellation()
                        guard CompositionPlayback.currentSources(job),
                              self.elapsed(began) < Double(job.deadlineSeconds)-5 else {throw PlaybackError.inactive}
                    } catch {
                        if !Task.isCancelled {self.player?.pause();worker.cancel()}
                        return
                    }
                }
            }
            defer {monitor.cancel();worker.cancel()}
            try await withTaskCancellationHandler(operation:{try await worker.value},onCancel:{monitor.cancel();worker.cancel()})
            playbackStatus="Native sequence playback ended · verification pending"
        } catch {
            if let job=claimed, !Task.isCancelled {
                // A cancelled/expired server session rejects this event; no retry.
                _=try? await playbackEvent(job,event:"failed",client:client)
            }
            // Transport failures before a claim are not failed playback sessions.
            guard claimed != nil else {
                playbackStatus="Playback service temporarily unavailable · analysis intake independent"
                return false
            }
            playbackStatus="Native sequence stopped, unavailable, or expired"
        }
        return true
    }

    private func runPlayback(_ job: PlaybackJob, client: CompanionClient, began: ContinuousClock.Instant) async throws {
        guard try await playbackActive(job,client:client), CompositionPlayback.currentSources(job),
              let budget=job.preparationBudget(elapsed:elapsed(began)) else {throw PlaybackError.inactive}
        try Task.checkCancellation()
        agentStatus="Assembling saved sequence in memory · local originals only"
        let item=try await CompositionPlayback.prepare(job,seconds:budget)
        try Task.checkCancellation()
        guard try await playbackActive(job,client:client), CompositionPlayback.currentSources(job) else {throw PlaybackError.inactive}
        try Task.checkCancellation()
        let native=AVPlayer(playerItem:item);native.actionAtItemEnd = .pause
        player=native
        defer {native.pause()}
        let signal=PlaybackEndSignal()
        let observer=NotificationCenter.default.addObserver(forName:AVPlayerItem.didPlayToEndTimeNotification,object:item,queue:.main) { _ in
            Task { @MainActor in signal.ended=true }
        }
        let failure=NotificationCenter.default.addObserver(forName:AVPlayerItem.failedToPlayToEndTimeNotification,object:item,queue:.main) { _ in
            Task { @MainActor in signal.failed=true }
        }
        let ticker=native.addPeriodicTimeObserver(forInterval:CMTime(value:1,timescale:30),queue:.main) { [weak self] position in
            Task { @MainActor in
                guard let self, self.player === native, self.compositionPlayback,
                      let us=CapabilityReport.measured(position.seconds,scale:1_000_000,minimum:0,maximum:job.duration) else {return}
                self.playbackPosition=Double(us)/1_000_000
                self.playbackCaption=job.caption(at:us)
            }
        }
        defer {NotificationCenter.default.removeObserver(observer);NotificationCenter.default.removeObserver(failure);native.removeTimeObserver(ticker)}
        let readyDeadline=ContinuousClock.now.advanced(by:.seconds(8))
        while item.status != .readyToPlay {
            try Task.checkCancellation()
            guard item.status != .failed, ContinuousClock.now < readyDeadline,
                  elapsed(began)<Double(job.deadlineSeconds)-5 else {throw PlaybackError.deadline}
            try await Task.sleep(nanoseconds:50_000_000)
        }
        guard try await playbackActive(job,client:client), CompositionPlayback.currentSources(job),
              elapsed(began)+Double(job.duration)/1_000_000+5 < Double(job.deadlineSeconds) else {throw PlaybackError.inactive}
        try Task.checkCancellation()
        playbackCaption=job.caption(at:0)
        native.play()
        let startDeadline=ContinuousClock.now.advanced(by:.seconds(5))
        while native.timeControlStatus != .playing && !signal.ended {
            try Task.checkCancellation()
            guard !signal.failed,item.status != .failed,ContinuousClock.now<startDeadline else {throw PlaybackError.failed}
            try await Task.sleep(nanoseconds:50_000_000)
        }
        try Task.checkCancellation()
        guard !signal.failed, item.status != .failed else {throw PlaybackError.failed}
        try await playbackEvent(job,event:"started",client:client)
        agentStatus="Reviewing saved native sequence · 30 fps preview canvas"
        while !signal.ended {
            try Task.checkCancellation()
            guard !signal.failed,item.status != .failed,elapsed(began)<Double(job.deadlineSeconds)-5 else {throw PlaybackError.failed}
            try await Task.sleep(nanoseconds:50_000_000)
        }
        native.pause()
        try Task.checkCancellation()
        guard !signal.failed, CompositionPlayback.currentSources(job), try await playbackActive(job,client:client) else {throw PlaybackError.inactive}
        try Task.checkCancellation()
        try await playbackEvent(job,event:"completed",client:client)
    }

    private func metadataActive(_ job: MetadataJob, client: CompanionClient) async throws -> Bool {
        let reply = try await client.post("api/media/agent/metadata-observations/"+job.requestID+"/active", timeout: 5)
        return reply["active"] as? Bool == true
    }

    /// Metadata-only worker is serialized with other claimed native jobs.
    /// A synchronous provider read cannot be forcibly interrupted; retain busy
    /// until it unwinds, and never submit a late or cancelled observation.
    private func pollMetadata(_ client: CompanionClient) async -> Bool {
        let auth = PHPhotoLibrary.authorizationStatus(for: .readWrite)
        guard !busy, !previewLoading, localReviewAvailable, auth == .authorized || auth == .limited else { return false }
        busy = true
        defer { busy = false }
        let began = ContinuousClock.now
        var claimed=false
        do {
            try Task.checkCancellation()
            let reply: [String: Any]
            do { reply = try await client.post("api/media/agent/metadata-observations/claim", timeout: 5) }
            catch CompanionClient.ClientError.response(404) { return false }
            if reply["job"] is NSNull { return false }
            if reply["job"] == nil {return false}
            guard let raw = reply["job"] as? [String: Any] else { throw MetadataError.invalidJob }
            claimed=true
            let job = try MetadataJob.parse(raw)
            try Task.checkCancellation()
            guard try await metadataActive(job, client: client),
                  let budget = job.workBudget(elapsed: elapsed(began)) else { throw MetadataError.inactive }
            try Task.checkCancellation()
            agentStatus = "Reading explicitly selected Photos metadata · no media access"
            let deadline = ContinuousClock.now.advanced(by: .seconds(budget))
            let worker = Task.detached(priority: .utility) {
                try PhotoMetadataReader.read(job, seconds: budget)
            }
            let monitor = Task {
                while !Task.isCancelled {
                    do {
                        try await Task.sleep(nanoseconds: 2_000_000_000)
                        guard ContinuousClock.now < deadline,
                              try await self.metadataActive(job, client: client) else { worker.cancel(); return }
                        try Task.checkCancellation()
                        let status = PHPhotoLibrary.authorizationStatus(for: .readWrite)
                        guard status == .authorized || status == .limited else { worker.cancel(); return }
                    } catch {
                        if !Task.isCancelled { worker.cancel() }
                        return
                    }
                }
            }
            defer { monitor.cancel(); worker.cancel() }
            let reading = try await withTaskCancellationHandler(operation: { try await worker.value }, onCancel: {
                monitor.cancel(); worker.cancel()
            })
            monitor.cancel()
            try Task.checkCancellation()
            guard !worker.isCancelled, ContinuousClock.now < deadline,
                  elapsed(began) < Double(job.deadlineSeconds)-5,
                  try await metadataActive(job, client: client) else { throw MetadataError.inactive }
            try Task.checkCancellation()
            let finalRevision = try PhotoMetadataReader.currentRevision(job)
            guard finalRevision == reading.after, ContinuousClock.now < deadline,
                  elapsed(began) < Double(job.deadlineSeconds)-5 else { throw MetadataError.deadline }
            let payload = try MetadataReport.payload(job: job, before: reading.before, after: finalRevision, observations: reading.fields)
            try Task.checkCancellation()
            let result = try await client.post("api/media/agent/metadata-observations/"+job.requestID+"/result", payload, timeout: 5)
            guard result["state"] as? String == "completed", result["writeback_allowed"] as? Bool == false else { throw MetadataError.inactive }
            agentStatus = "Selected metadata observation recorded · read only"
        } catch {
            guard claimed else {return false}
            agentStatus = "Metadata observation unavailable, cancelled, or expired"
        }
        return true
    }

    private func capabilityActive(_ job: CapabilityJob, client: CompanionClient) async throws -> Bool {
        let reply = try await client.post("api/media/agent/capability-inspections/"+job.inspectionID+"/active", timeout: 5)
        return reply["active"] as? Bool == true
    }

    /// Only claim a separate operator-requested inspection while the native player
    /// and sampling worker are idle. Older bridges can continue normal polling.
    private func pollCapability(_ client: CompanionClient) async -> Bool {
        let authorization = PHPhotoLibrary.authorizationStatus(for: .readWrite)
        guard !busy, !previewLoading, localReviewAvailable,
              authorization == .authorized || authorization == .limited else { return false }
        busy = true
        defer { busy = false }
        let began = ContinuousClock.now
        var inspectionID:String?
        var stage="parse"
        do {
            try Task.checkCancellation()
            let reply: [String: Any]
            do { reply = try await client.post("api/media/agent/capability-inspections/claim", timeout: 25) }
            catch CompanionClient.ClientError.response(404) { return false }
            if reply["job"] is NSNull { return false }
            if reply["job"] == nil {return false}
            guard let raw = reply["job"] as? [String: Any] else { throw CapabilityError.invalidJob }
            if let key=raw["inspection_id"] as? String,key.count==32,key.allSatisfy({"0123456789abcdef".contains($0)}) {
                inspectionID=key
            }
            let job = try CapabilityJob.parse(raw)
            stage="authority"
            try Task.checkCancellation()
            guard try await capabilityActive(job, client: client) else { throw CapabilityError.inactive }
            try Task.checkCancellation()
            let currentAuthorization = PHPhotoLibrary.authorizationStatus(for: .readWrite)
            guard currentAuthorization == .authorized || currentAuthorization == .limited else { throw CapabilityError.inactive }
            let elapsed = began.duration(to: ContinuousClock.now).components
            let elapsedSeconds = Double(elapsed.seconds) + Double(elapsed.attoseconds)/1e18
            stage="source"
            guard let budget = job.workBudget(elapsed: elapsedSeconds),
                  let asset = AssetDiscovery.asset(localIdentifier: job.localIdentifier),
                  asset.mediaType == .video, AssetDiscovery.revision(asset) == job.revision else { throw CapabilityError.sourceChanged }
            agentStatus = "Inspecting selected local original metadata · no export"
            stage="inspection"
            let worker = Task { try await MediaAccess.inspectCapabilities(asset, revision: job.revision, seconds: budget, technicalInterval:job.technicalInterval) }
            let monitor = Task {
                while !Task.isCancelled {
                    do {
                        try await Task.sleep(nanoseconds: 3_000_000_000)
                        guard try await self.capabilityActive(job, client: client) else { worker.cancel(); return }
                        try Task.checkCancellation()
                        let authorization = PHPhotoLibrary.authorizationStatus(for: .readWrite)
                        guard authorization == .authorized || authorization == .limited,
                              let current = AssetDiscovery.asset(localIdentifier: job.localIdentifier),
                              AssetDiscovery.revision(current) == job.revision else { worker.cancel(); return }
                    } catch {
                        if !Task.isCancelled { worker.cancel() }
                        return
                    }
                }
            }
            defer { monitor.cancel(); worker.cancel() }
            let report = try await withTaskCancellationHandler(operation: { try await worker.value }, onCancel: {
                monitor.cancel(); worker.cancel()
            })
            monitor.cancel()
            guard report.access != .timeout else {throw CapabilityError.timedOut}
            stage="authority"
            try Task.checkCancellation()
            guard try await capabilityActive(job, client: client) else { throw CapabilityError.inactive }
            try Task.checkCancellation()
            let finalAuthorization = PHPhotoLibrary.authorizationStatus(for: .readWrite)
            guard finalAuthorization == .authorized || finalAuthorization == .limited,
                  let current = AssetDiscovery.asset(localIdentifier: job.localIdentifier),
                  AssetDiscovery.revision(current) == job.revision else { throw CapabilityError.sourceChanged }
            stage="serialization"
            let payload = report.payload()
            guard try JSONSerialization.data(withJSONObject: payload).count <= 4096 else { throw CapabilityError.invalidJob }
            stage="submission"
            let result = try await client.post("api/media/agent/capability-inspections/"+job.inspectionID+"/result", payload, timeout: 25)
            guard result["state"] as? String == "completed" else { throw CapabilityError.inactive }
            agentStatus = "Local capability evidence recorded · rendering remains unauthorized"
        } catch {
            guard let key=inspectionID else {return false}
            let elapsed=began.duration(to:.now).components
            let ms=min(180000,max(0,Int(elapsed.seconds)*1000+Int(elapsed.attoseconds/1_000_000_000_000_000)))
            let reason:String
            if error is CancellationError {reason="cancelled"}
            else if let e=error as? CapabilityError,case .timedOut=e {reason="timeout"}
            else if let e=error as? URLError {reason=e.code == .timedOut ? "timeout" : "transport"}
            else if error is CompanionClient.ClientError {reason="transport"}
            else if error is CapabilityError {reason="invalid"}
            else {reason="unavailable"}
            _=try? await client.post("api/media/agent/capability-inspections/"+key+"/failure",
                ["stage":stage,"reason":reason,"elapsed_ms":ms],timeout:8)
            agentStatus = "Capability inspection unavailable, cancelled, or expired"
        }
        return true
    }

    func discoverLibrary(_ client:CompanionClient) async {
        // A stable identifier manifest and a small acknowledged cursor survive app/backend restarts.
        // Only references are stored; never thumbnails, frames, previews or originals.
        struct Manifest:Codable {let scan:String;let identifiers:[String];let baselineToken:Data?;let locationEnabled:Bool?}
        struct Cursor:Codable {let scan:String;let offset:Int;var completedAt:Date?=nil}
        let includeLocation=UserDefaults.standard.bool(forKey:"collectVideoLocations")
        let manifestURL=support.appendingPathComponent("discovery-manifest.json")
        let cursorURL=support.appendingPathComponent("discovery-cursor.json")
        let tokenURL=support.appendingPathComponent("discovery-change-token.json")
        struct Checkpoint:Codable {let scan:String;let token:Data}
        let authorization=PHPhotoLibrary.authorizationStatus(for:.readWrite)
        guard authorization == .authorized || authorization == .limited else {return}
        var offset=0
        do {
            try FileManager.default.createDirectory(at:support,withIntermediateDirectories:true,attributes:[.posixPermissions:0o700])
            let stored=(try? Data(contentsOf:manifestURL)).flatMap {try? JSONDecoder().decode(Manifest.self,from:$0)}
                .flatMap { ($0.locationEnabled ?? false)==includeLocation ? $0 : nil }
            let cursor=(try? Data(contentsOf:cursorURL)).flatMap {try? JSONDecoder().decode(Cursor.self,from:$0)}
            let saved=(try? Data(contentsOf:tokenURL)).flatMap {try? JSONDecoder().decode(Checkpoint.self,from:$0)}
            if let stored,let cursor,cursor.scan==stored.scan,cursor.offset==stored.identifiers.count,
               let baseline=stored.baselineToken {
                let remote=try await client.post("api/media/agent/discovery/status")
                eligibleAssetCount=remote["eligible_asset_count"] as? Int
                if remote["scan_id"] as? String == stored.scan, remote["complete"] as? Int == 1 {
                    let data=saved?.scan == stored.scan ? (saved?.token ?? baseline) : baseline
                    if let token=try? NSKeyedUnarchiver.unarchivedObject(ofClass:PHPersistentChangeToken.self,from:data) {
                        // Fetch persistent history off the UI actor. Acknowledge all pages
                        // before advancing the token, so an interrupted delta is replayable.
                        let delta: (ids:[String],removed:[String],token:Data?)
                        do {
                            delta=try await Task.detached(priority:.utility) {
                                var changed=Set<String>(),removed=Set<String>()
                                var last:PHPersistentChangeToken?
                                for change in try PHPhotoLibrary.shared().fetchPersistentChanges(since:token) {
                                    let details=try change.changeDetails(for:.asset)
                                    let upserts=details.insertedLocalIdentifiers.union(details.updatedLocalIdentifiers)
                                    changed.formUnion(upserts);removed.subtract(upserts)
                                    removed.formUnion(details.deletedLocalIdentifiers);changed.subtract(details.deletedLocalIdentifiers)
                                    last=change.changeToken
                                }
                                return (changed.sorted(),removed.sorted(),try last.map {try NSKeyedArchiver.archivedData(withRootObject:$0,requiringSecureCoding:true)})
                            }.value
                        } catch PHPhotosError.persistentChangeTokenExpired {
                            try? FileManager.default.removeItem(at:tokenURL)
                            // The next tick creates a recovery baseline.
                            try FileManager.default.removeItem(at:cursorURL)
                            discoveryStatus="Photos change history unavailable · recovery baseline needed"
                            return
                        } catch PHPhotosError.persistentChangeDetailsUnavailable {
                            try? FileManager.default.removeItem(at:tokenURL)
                            try FileManager.default.removeItem(at:cursorURL)
                            discoveryStatus="Photos change history unavailable · recovery baseline needed"
                            return
                        }
                        let count=delta.ids.count+delta.removed.count
                        // A retry from the same persistent token must carry the same
                        // receipt identity even after the agent or bridge restarts.
                        func postDelta(_ page:[String:Any]) async throws {
                            let encoded=try JSONSerialization.data(withJSONObject:page,options:[.sortedKeys])
                            var identity=Data(SHA256.hash(data:data))
                            identity.append(contentsOf:SHA256.hash(data:encoded))
                            var request=page
                            request["event_id"]=SHA256.hash(data:identity).map {String(format:"%02x",$0)}.joined()
                            _=try await client.post("api/media/agent/discover",request)
                        }
                        if count>0 && delta.token==nil {
                            discoveryStatus="Photos changes lack a checkpoint · recovery required"
                            return
                        }
                        if count>0 {discoveryStatus="Photos changes · \(count) references"}
                        for start in stride(from:0,to:delta.ids.count,by:100) {
                            guard !updateRequested else { discoveryStatus="Discovery paused · uncommitted change token retained for replay"; return }
                            try Task.checkCancellation()
                            let ids=Array(delta.ids[start..<min(start+100,delta.ids.count)])
                            let records=AssetDiscovery.page(localIdentifiers:ids,includeLocation:includeLocation)
                            try await postDelta(["assets":records,"baseline_scan_id":stored.scan])
                            try await Task.sleep(nanoseconds:100_000_000)
                        }
                        for start in stride(from:0,to:delta.removed.count,by:100) {
                            guard !updateRequested else { discoveryStatus="Discovery paused · uncommitted change token retained for replay"; return }
                            try Task.checkCancellation()
                            try await postDelta(["assets":[],"baseline_scan_id":stored.scan,"removed_local_identifiers":Array(delta.removed[start..<min(start+100,delta.removed.count)])])
                        }
                        if let advanced=delta.token {
                            try JSONEncoder().encode(Checkpoint(scan:stored.scan,token:advanced)).write(to:tokenURL,options:[.atomic,.completeFileProtection])
                        }
                        discoveryStatus=count==0 ? "Catalog current · no Photos changes · saved analysis retained" : "Catalog updated · \(count) changed references · saved analysis retained"
                        if count>0 {
                            if let current=try? await client.post("api/media/agent/discovery/status") {eligibleAssetCount=current["eligible_asset_count"] as? Int}
                            if !contextLoading {refreshContext()}
                        }
                        return
                    }
                }
            }
            let manifest:Manifest
            if let stored,let cursor,cursor.scan==stored.scan,cursor.offset>=0,cursor.offset<stored.identifiers.count,stored.baselineToken != nil {
                manifest=stored;offset=cursor.offset
            } else {
                // One baseline is required for migration or expired history. Capture
                // the token before fetching the snapshot so intervening edits replay.
                let baseline=try NSKeyedArchiver.archivedData(withRootObject:PHPhotoLibrary.shared().currentChangeToken,requiringSecureCoding:true)
                let fetched=AssetDiscovery.snapshot()
                manifest=Manifest(scan:UUID().uuidString,identifiers:(0..<fetched.count).map {fetched.object(at:$0).localIdentifier},baselineToken:baseline,locationEnabled:includeLocation)
                try JSONEncoder().encode(manifest).write(to:manifestURL,options:[.atomic,.completeFileProtection])
                try JSONEncoder().encode(Cursor(scan:manifest.scan,offset:0)).write(to:cursorURL,options:[.atomic,.completeFileProtection])
            }
            let total=manifest.identifiers.count

            repeat {
                guard !updateRequested else { discoveryStatus="Discovery paused at \(offset) / \(total) · checkpoint retained"; return }
                try Task.checkCancellation()
                let count=min(100,total-offset)
                let records=AssetDiscovery.page(localIdentifiers:Array(manifest.identifiers[offset..<offset+count]),includeLocation:includeLocation)
                let payload:[String:Any]=["assets":records,"scan_id":manifest.scan,"offset":offset,"scanned_count":count,"total":total,"complete":offset+count==total]
                // Retry the same page after transient failures. Replays are idempotent on the server.
                var reply:[String:Any]?=nil
                for attempt in 0..<3 {
                    guard !updateRequested else { discoveryStatus="Discovery paused at \(offset) / \(total) · page replayable"; return }
                    do {reply=try await client.post("api/media/agent/discover",payload);break}
                    catch {
                        if case CompanionClient.ClientError.response(422)=error {
                            // Backend metadata may have been restored independently; replay from a known page.
                            try JSONEncoder().encode(Cursor(scan:manifest.scan,offset:0)).write(to:cursorURL,options:[.atomic,.completeFileProtection])
                            throw error
                        }
                        if attempt==2 {throw error};try await Task.sleep(nanoseconds:2_000_000_000)
                    }
                }
                for record in reply?["assets"] as? [[String:Any]] ?? [] {
                    if let local=record["local_identifier"] as? String,videos.contains(where:{$0.localIdentifier==local}) {identities[local]=record}
                }
                guard reply?["next_offset"] as? Int == offset+count else {throw CompanionClient.ClientError.configuration}
                offset+=count
                try JSONEncoder().encode(Cursor(scan:manifest.scan,offset:offset,completedAt:offset==total ? Date() : nil)).write(to:cursorURL,options:[.atomic,.completeFileProtection])
                discoveryStatus="Metadata baseline · \(offset) / \(total) references · saved catalog available"
                // Cooperative yield between bounded metadata pages.
                try await Task.sleep(nanoseconds:100_000_000)
            } while offset<total
            discoveryStatus="Photos catalog reconciled · \(offset) references · originals remain at source"
            if let current=try? await client.post("api/media/agent/discovery/status") {eligibleAssetCount=current["eligible_asset_count"] as? Int}
            if !contextLoading {refreshContext()}
        } catch {discoveryStatus="Discovery paused at \(offset) references; saved catalog retained. Automatic metadata retry scheduled."}
    }
    func execute(_ job:[String:Any],client:CompanionClient) async {
        guard let key=job["key"] as? String,let local=job["local_identifier"] as? String,let revision=job["revision"] as? String,
              let asset=AssetDiscovery.asset(localIdentifier:local) else {
            if let key=job["key"] as? String {_=try? await client.post("api/media/agent/jobs/"+key+"/fail",["reason":"source_missing"])}
            return
        }
        if job["purpose"] as? String == "preview" {
            do {
                guard AssetDiscovery.revision(asset)==revision,let start=job["start"] as? Double,let end=job["end"] as? Double,start>=0,end>start,end<=asset.duration else {throw MediaAccess.AccessError.noFrame}
                let (item,_)=await MediaAccess.requestVideo(asset,network:true,original:false)
                guard let item,let current=AssetDiscovery.asset(localIdentifier:local),AssetDiscovery.revision(current)==revision else {throw MediaAccess.AccessError.noFrame}
                item.forwardPlaybackEndTime=CMTime(seconds:end,preferredTimescale:600)
                self.previewGeneration=UUID();self.player?.pause();self.releaseNativeProxy();self.selected=local;self.player=AVPlayer(playerItem:item)
                await self.player?.seek(to:CMTime(seconds:start,preferredTimescale:600),toleranceBefore:.zero,toleranceAfter:.zero)
                self.player?.play()
                _=try await client.post("api/media/agent/previews/"+key,["ready":true])
                self.agentStatus="Playing selected interval · \(start)–\(end) seconds"
            } catch {_=try? await client.post("api/media/agent/previews/"+key,["ready":false]);self.agentStatus="Selected interval preview unavailable"}
            return
        }
        busy=true;defer {busy=false}
        agentStatus="Sampling Photos frames for Companion"
        let began=ContinuousClock.now
        // Reserve delivery time inside the 180-second source lease. All
        // native operations consume the same monotonic acquisition budget.
        let lease=min(180.0,max(1.0,(job["deadline_seconds"] as? Double) ?? 180.0))
        let deadline=began.advanced(by:.seconds(max(0,lease-10)))
        func budget(_ maximum:Double,reserve:Double=20) throws -> Double {
            try Task.checkCancellation()
            let left=ContinuousClock.now.duration(to:deadline).components
            let seconds=Double(left.seconds)+Double(left.attoseconds)/1e18-reserve
            guard seconds>=1 else {throw MediaAccess.AccessError.timedOut}
            return min(maximum,seconds)
        }
        var failure="revision_changed"
        do {
            guard AssetDiscovery.revision(asset) == revision else {throw MediaAccess.AccessError.noFrame}
            if asset.mediaType == .image {
                guard job["purpose"] as? String == "perception" else {throw MediaAccess.AccessError.noFrame}
                failure="frame_extraction"
                let image=try await PhotoSampling.image(asset)
                failure="frame_encoding"
                let bytes=try await MediaAccess.jpeg(image)
                failure="revision_changed"
                guard let current=AssetDiscovery.asset(localIdentifier:local),AssetDiscovery.revision(current)==revision else {throw MediaAccess.AccessError.noFrame}
                var usage=rusage();getrusage(RUSAGE_SELF,&usage)
                let elapsed=began.duration(to:ContinuousClock.now)
                failure="frame_delivery_transport"
                _=try await client.post("api/media/agent/jobs/"+key+"/frames",["revision":revision,"frames":[["requested_seconds":0,"actual_seconds":0,"jpeg":bytes.base64EncodedString()]],"sampling_seconds":Double(elapsed.components.seconds)+Double(elapsed.components.attoseconds)/1e18,"native_peak_memory_bytes":usage.ru_maxrss])
                agentStatus="Local image representation indexed · no network retrieval or media exports"
                return
            }
            failure="invalid_sampling"
            guard let rawSampling=job["sampling"] as? [String:Any] else {throw AnalysisSamplingPolicy.Invalid.sampling}
            let sampling=try AnalysisSamplingPolicy.parse(rawSampling)
            failure="source_unavailable"
            var managedVisual:ManagedAcquisition.Source?
            let visualMeter=ManagedAcquisition.Meter()
            var visualAcquisitionState="failed"
            let visualAcquisition=job["acquisition"] as? [String:Any]
            let visualAcquisitionID=visualAcquisition?["id"] as? String
            var receiptSent=false
            defer {
                managedVisual?.cleanup()
                if let visualAcquisitionID,!receiptSent {
                    let bytes=managedVisual?.bytes ?? 0,state=managedVisual == nil ? (Task.isCancelled ? "cancelled":visualAcquisitionState):"completed"
                    Task {_=try? await client.post("api/media/agent/acquisition/"+visualAcquisitionID+"/receipt",(managedVisual == nil ? visualMeter.receipt(state:state) : ["actual_bytes":bytes,"state":state]),timeout:5)}
                }
            }
            var item:AVPlayerItem?
            if sampling.networkAllowed {
                // A bridge flag alone is not permission to fetch iCloud video.
                guard let grant=networkRetryGrant,grant.key==key,grant.local==local,
                      grant.revision==revision,grant.expires>ContinuousClock.now,
                      (!automaticNetworkGrant || UserDefaults.standard.bool(forKey:"automaticCloudHydration")) else {
                    failure="cancelled";throw MediaAccess.AccessError.noFrame
                }
                networkRetryGrant=nil
                automaticNetworkGrant=false
                if let visualAcquisitionID,let maximum=visualAcquisition?["max_source_bytes"] as? Int,
                   let unmetered=visualAcquisition?["unmetered_only"] as? Bool {
                    let worker=Task {try await ManagedAcquisition.acquire(asset,maximumBytes:maximum,unmeteredOnly:unmetered,meter:visualMeter)}
                    let watchdog=Task {
                        while !Task.isCancelled {
                            try? await Task.sleep(nanoseconds:1_000_000_000)
                            if Task.isCancelled {return}
                            let permitted=try? await client.post("api/media/agent/acquisition/"+visualAcquisitionID+"/active",timeout:3)
                            if permitted?["active"] as? Bool != true {worker.cancel();return}
                        }
                    }
                    defer {watchdog.cancel()}
                    do {managedVisual=try await withTaskCancellationHandler(operation:{try await worker.value},onCancel:{worker.cancel()})} catch {
                        if ManagedAcquisition.wasCancelled(error) {visualAcquisitionState="cancelled"}
                        throw error
                    }
                    if let managedVisual {item=AVPlayerItem(url:managedVisual.url)}
                } else {
                    (item,_)=await MediaAccess.requestVideo(asset,network:true,original:false,timeout:try budget(45))
                }
            } else {
                // A missing high-quality representation does not establish
                // that PhotoKit has no locally usable fast representation.
                let (source,cloud)=await MediaAccess.localCurrentVideo(asset,timeout:try budget(12))
                if let source {item=AVPlayerItem(asset:source)}
                else {
                    let (fast,info)=await MediaAccess.requestVideo(asset,network:false,original:false,timeout:try budget(12))
                    if let fast, await MediaAccess.verifiedLocalRepresentation(fast.asset) {item=fast}
                    else {
                        let (full,fullCloud)=await MediaAccess.localCurrentVideo(asset,timeout:try budget(15),highQuality:true)
                        if let full {item=AVPlayerItem(asset:full)}
                        else {failure=(cloud || fullCloud || MediaAccess.networkRequired(info)) ? "source_network_required" : "source_locality_unverified"}
                    }
                }
            }
            guard let item else {throw MediaAccess.AccessError.noFrame}
            var playbackSession:MediaAccess.SamplingPlaybackSession?
            defer {playbackSession?.close()}
            if sampling.networkAllowed {
                item.preferredPeakBitRate=1_000_000
                item.preferredForwardBufferDuration=2
            }
            let generator=AVAssetImageGenerator(asset:item.asset)
            generator.appliesPreferredTrackTransform=true;generator.maximumSize=CGSize(width:sampling.maxEdge,height:sampling.maxEdge)
            // Narrow tolerance for short motion windows; use one batched
            // generator for the normal path and retry only missing samples.
            let requested=sampling.fractions.map {asset.duration*$0}
            let times=requested.map {CMTime(seconds:$0,preferredTimescale:600)}
            let gap=zip(requested.dropFirst(),requested).map {$0.0-$0.1}.min() ?? 0.45
            let tolerance=CMTime(seconds:max(0,min(0.15,gap/3)),preferredTimescale:600)
            generator.requestedTimeToleranceBefore=tolerance
            generator.requestedTimeToleranceAfter=tolerance
            failure="frame_extraction"
            var samples:[MediaAccess.GeneratedSample?]=Array(repeating:nil,count:times.count)
            if zip(times.dropFirst(),times).allSatisfy({CMTimeCompare($0.0,$0.1)>0}) {
                samples=try await MediaAccess.generatedFrames(generator,at:times,timeout:try budget(20))
            }
            var frames:[[String:Any]]=[]
            var previous = -1.0
            for i in times.indices {
                try Task.checkCancellation()
                failure="frame_extraction"
                func valid(_ actual:Double) -> Bool {
                    actual.isFinite && actual>=previous && actual>=0 && actual<=asset.duration+0.2 && abs(actual-requested[i])<=1
                }
                var image:CGImage
                var actual:Double
                if let sample=samples[i],valid(sample.actualTime.seconds) {
                    image=sample.image;actual=sample.actualTime.seconds
                } else {
                    do {
                        let frame=try await MediaAccess.generatedFrame(generator,at:times[i],timeout:try budget(10))
                        guard valid(frame.actualTime.seconds) else {throw MediaAccess.AccessError.noFrame}
                        image=frame.image;actual=frame.actualTime.seconds
                    } catch {
                        try Task.checkCancellation()
                        if playbackSession == nil {playbackSession=MediaAccess.SamplingPlaybackSession(item,network:sampling.networkAllowed)}
                        guard let playbackSession else {throw MediaAccess.AccessError.noFrame}
                        let frame=try await playbackSession.frame(at:requested[i],timeout:try budget(sampling.networkAllowed ? 20 : 8))
                        guard valid(frame.1) else {throw MediaAccess.AccessError.noFrame}
                        image=frame.0;actual=frame.1
                    }
                }
                samples[i]=nil
                failure="frame_encoding"
                let data=try await MediaAccess.jpeg(image,maxEdge:sampling.maxEdge)
                frames.append(["requested_seconds":requested[i],"actual_seconds":actual,"jpeg":data.base64EncodedString()])
                previous=actual
            }
            var children:[(slot:Int,payload:[String:Any])]=[]
            func childPermitted()->Bool {
                guard !Task.isCancelled,!updateRequested,!previewLoading,photosAuthorized,
                      UserDefaults.standard.bool(forKey:"automaticCloudHydration"),
                      !ProcessInfo.processInfo.isLowPowerModeEnabled,
                      [.nominal,.fair].contains(ProcessInfo.processInfo.thermalState),memoryPressureSafe(),
                      let current=AssetDiscovery.asset(localIdentifier:local),AssetDiscovery.revision(current)==revision
                else {return false}
                return ContinuousClock.now<deadline
            }
            // Reserve only while the parent lease is sampling. The bounded
            // child buffers contain JPEGs, never copies of the original.
            if managedVisual != nil,let visualAcquisitionID,rawSampling["automatic_network_retry"] as? String == "v1",
               childPermitted(),deadline>ContinuousClock.now.advanced(by:.seconds(65)),
               let response=try? await client.post("api/media/agent/acquisition/reserve-windows/"+key,timeout:5),
               let offer=response["offer"] as? [String:Any],
               let windows=try? SharedTemporalWindow.parse(offer,parent:key,acquisition:visualAcquisitionID,local:local,revision:revision,duration:asset.duration,now:Date().timeIntervalSince1970) {
                for window in windows {
                    do {
                        guard childPermitted(),deadline>ContinuousClock.now.advanced(by:.seconds(50)),
                              (try await client.post("api/media/agent/acquisition/"+visualAcquisitionID+"/active",timeout:3))["active"] as? Bool == true
                        else {break}
                        let requested=window.requested
                        let sampleTimes=requested.map {CMTime(seconds:$0,preferredTimescale:600)}
                        let windowBegan=ContinuousClock.now
                        let batch=try await MediaAccess.generatedFrames(generator,at:sampleTimes,timeout:try budget(12,reserve:40))
                        guard batch.count==requested.count else {break}
                        var childFrames:[[String:Any]]=[]
                        var prior = -1.0
                        for i in requested.indices {
                            guard childPermitted(),let frame=batch[i] else {throw MediaAccess.AccessError.noFrame}
                            let actual=frame.actualTime.seconds
                            guard actual.isFinite,actual>=window.start,actual<=window.end,actual>=prior,abs(actual-requested[i])<=1 else {throw MediaAccess.AccessError.noFrame}
                            let data=try await MediaAccess.jpeg(frame.image,maxEdge:sampling.maxEdge)
                            guard data.count<=1_000_000 else {throw MediaAccess.AccessError.noFrame}
                            childFrames.append(["requested_seconds":requested[i],"actual_seconds":actual,"jpeg":data.base64EncodedString()])
                            prior=actual
                        }
                        guard childPermitted(),(try await client.post("api/media/agent/acquisition/"+visualAcquisitionID+"/active",timeout:3))["active"] as? Bool == true else {break}
                        var memory=rusage();getrusage(RUSAGE_SELF,&memory)
                        let elapsed=windowBegan.duration(to:ContinuousClock.now)
                        children.append((window.slot,["revision":revision,"frames":childFrames,"sampling_seconds":Double(elapsed.components.seconds)+Double(elapsed.components.attoseconds)/1e18,"native_peak_memory_bytes":memory.ru_maxrss]))
                    } catch {break}
                }
            }
            // Sample the visual frames first. Audio may borrow the same source
            // only while enough of the original lease remains for frame delivery.
            if let managedVisual,let visualAcquisitionID,
               rawSampling["automatic_network_retry"] as? String == "v1",
               deadline>ContinuousClock.now.advanced(by:.seconds(50)) {
                await shareManagedAudio(managedVisual,visualKey:key,acquisitionID:visualAcquisitionID,
                                        local:local,revision:revision,
                                        deadline:min(deadline.advanced(by:.seconds(-25)),ContinuousClock.now.advanced(by:.seconds(35))),client:client)
            }
            try Task.checkCancellation()
            failure="revision_changed"
            guard let current=AssetDiscovery.asset(localIdentifier:local),AssetDiscovery.revision(current)==revision else {throw MediaAccess.AccessError.noFrame}
            var usage=rusage();getrusage(RUSAGE_SELF,&usage)
            let elapsed=began.duration(to:ContinuousClock.now)
            let payload:[String:Any]=["revision":revision,"frames":frames,"sampling_seconds":Double(elapsed.components.seconds)+Double(elapsed.components.attoseconds)/1e18,"native_peak_memory_bytes":usage.ru_maxrss,"original_network_required_before":NSNull(),"original_network_required_after":NSNull()]
            failure="frame_delivery_transport"
            _=try await client.post("api/media/agent/jobs/"+key+"/frames",payload,timeout:try budget(20,reserve:0))
            frames.removeAll()
            // Borrow only the source already acquired for this authorized job.
            // Never request a second original or delay the normal receipt deadline.
            if let source=managedVisual,let acquisitionID=visualAcquisitionID,
               asset.duration.isFinite,asset.duration>0,deadline>ContinuousClock.now.advanced(by:.seconds(40)) {
                await BrowserPreviewWorker.cacheIndexedVideo(source:AVURLAsset(url:source.url),duration:asset.duration,
                    key:key,acquisitionID:acquisitionID,client:client,current:{
                        guard let current=AssetDiscovery.asset(localIdentifier:local) else {return false}
                        return AssetDiscovery.revision(current)==revision
                    })
            }
            // Reuse an authorized indexing source when its revision is unedited.
            // Leave time for the parent receipt and never extend its lease.
            if let source=managedVisual,asset.duration.isFinite,asset.duration>0,
               deadline>ContinuousClock.now.advanced(by:.seconds(90)),
               let offer=try? await client.post("api/media/agent/jobs/"+key+"/durable-offer",timeout:3),
               let token=offer["token"] as? String {
                let current:@MainActor () -> Bool = {
                    guard !Task.isCancelled,let current=AssetDiscovery.asset(localIdentifier:local) else {return false}
                    return AssetDiscovery.revision(current)==revision && ContinuousClock.now<deadline.advanced(by:.seconds(-10))
                }
                let route="api/media/agent/durable/"+token+"/original/needed"
                let needed=(try? await client.post(route,timeout:5))?["required"] as? Bool == true
                let unedited = !PHAssetResource.assetResources(for:asset).contains(where:{$0.type == .adjustmentData})
                do {
                    let ready=needed && unedited ? try await BrowserPreviewWorker.stageOriginal(source.url,token:token,client:client,current:current) : false
                    if !ready {try await BrowserPreviewWorker.durable(source:AVURLAsset(url:source.url),duration:asset.duration,
                        token:token,client:client,seconds:45,current:current)}
                    if needed && unedited {BrowserPreviewWorker.releaseOriginal(token)}
                } catch { /* The persisted source can resume independently. */ }
            }
            // A locally verified indexing source can also serve a newly
            // discovered asset. No Photos request is made for this derivative.
            if !sampling.networkAllowed,asset.duration.isFinite,asset.duration>0,
               deadline>ContinuousClock.now.advanced(by:.seconds(90)),
               await MediaAccess.verifiedLocalRepresentation(item.asset),
               let offer=try? await client.post("api/media/agent/jobs/"+key+"/durable-offer",timeout:3),
               let token=offer["token"] as? String {
                try? await BrowserPreviewWorker.durable(source:item.asset,duration:asset.duration,
                    token:token,client:client,seconds:45,current:{
                        guard !Task.isCancelled,let current=AssetDiscovery.asset(localIdentifier:local) else {return false}
                        return AssetDiscovery.revision(current)==revision && ContinuousClock.now<deadline.advanced(by:.seconds(-10))
                    })
            }
            // Complete the original byte receipt only after parent frame
            // acceptance and cleanup. Never publish a child on an active receipt.
            if !children.isEmpty,let source=managedVisual,let visualAcquisitionID {
                playbackSession?.close();playbackSession=nil
                source.cleanup()
                let receipt=try? await client.post("api/media/agent/acquisition/"+visualAcquisitionID+"/receipt",["actual_bytes":source.bytes,"state":"completed"],timeout:5)
                receiptSent=receipt?["recorded"] as? Bool == true
                if receiptSent {
                    for child in children {
                        // Readiness is advisory; the atomic server admission
                        // rechecks every guard. No retries of ambiguous submissions.
                        var ready=false
                        while childPermitted(),deadline>ContinuousClock.now.advanced(by:.seconds(10)) {
                            guard let state=try? await client.post("api/media/agent/acquisition/shared-window-ready/"+key+"/"+String(child.slot),timeout:3) else {break}
                            if state["ready"] as? Bool == true {ready=true;break}
                            try? await Task.sleep(nanoseconds:1_000_000_000)
                        }
                        guard ready,childPermitted() else {break}
                        guard (try? await client.post("api/media/agent/jobs/"+key+"/shared-window/"+String(child.slot)+"/frames",child.payload,timeout:5)) != nil else {break}
                    }
                }
                children.removeAll()
            }
            agentStatus="Frames delivered to local inference"
        } catch {
            if error is CancellationError {failure="cancelled"}
            else if failure=="frame_delivery_transport", case CompanionClient.ClientError.response(let code)=error, code>=400 && code<500 {failure="frame_delivery_rejected"}
            _=try? await client.post("api/media/agent/jobs/"+key+"/fail",["reason":failure])
            if failure == "source_network_required" {
                agentStatus = "Background sampling: one source needs iCloud · deferred; saved knowledge retained"
            } else {
                agentStatus="Sampling: "+failure.replacingOccurrences(of:"_",with:" ")+" · saved knowledge retained"
            }
        }
    }
    func select(_ id: String) {
        guard !compositionPlayback, selected != id else { return }
        previewGeneration = UUID()
        previewLoading=false;nativeProxyWaiting=false
        player?.pause(); player = nil;releaseNativeProxy()
        nativePreviewEnd=0
        selected = id
        sourcePlaybackAvailability="Availability unknown"
        if let client,let asset=videos.first(where:{$0.localIdentifier==id}),asset.mediaType == .video {
            let revision=AssetDiscovery.revision(asset)
            Task {
                let reply=try? await client.post("api/media/agent/shared-previews/availability",
                    ["local_identifier":id,"revision":revision,"start":0.0],timeout:5)
                guard selected==id,!previewLoading,player==nil else {return}
                let state=reply?["playback_state"] as? String ?? "unknown"
                sourcePlaybackAvailability=([
                    "proxy_ready":"Proxy ready", "preparing":"Preparing proxy",
                    "local_source":"Local source available", "icloud_required":"iCloud retrieval required",
                    "temporarily_unavailable":"Temporarily unavailable"][state] ?? "Availability unknown")
            }
        }
    }

    func retrySelectedWithNetwork() {
        guard !busy,!previewLoading,!updateRequested,photosAuthorized,let client,
              let asset=videos.first(where:{$0.localIdentifier==selected}),
              asset.mediaType == .video,asset.duration<=120,
              contexts[selected]?.acquisition=="network required · deferred" else {return}
        let alert=NSAlert()
        alert.messageText="Retrieve this selected video from iCloud?"
        alert.informativeText="One Apple-managed video request for visual indexing. Photos may download the video. No automatic library downloads or original exports."
        alert.addButton(withTitle:"Retrieve once");alert.addButton(withTitle:"Cancel")
        guard alert.runModal() == .alertFirstButtonReturn else {return}
        let local=asset.localIdentifier,revision=AssetDiscovery.revision(asset)
        busy=true
        Task {
            defer {busy=false}
            do {
                let reply=try await client.post("api/media/agent/network-retry",["local_identifier":local,"revision":revision],timeout:8)
                guard let key=reply["key"] as? String else {throw MediaAccess.AccessError.noFrame}
                networkRetryGrant=(key,local,revision,ContinuousClock.now.advanced(by:.seconds(300)))
                automaticNetworkGrant=false
                agentStatus="One-time network retry queued"
            } catch {agentStatus="Network retry not eligible or temporarily unavailable"}
        }
    }

    func preview() {startPreview(at:0)}
    func nextPreviewWindow() {startPreview(at:nativePreviewEnd)}
    private func startPreview(at start:Double) {
        guard !updateRequested, photosAuthorized, !busy, !previewLoading,let client, let asset=videos.first(where:{$0.localIdentifier==selected}), asset.mediaType == .video else {return}
        guard start.isFinite,start>=0,start<asset.duration else {return}
        signalInterest("play", asset: asset)
        previewLoading = true
        let generation = UUID()
        previewGeneration = generation
        let local=asset.localIdentifier,revision=AssetDiscovery.revision(asset)
        let intent=ProcessInfo.processInfo.systemUptime*1000
        let knownAsset=identities[local]?["asset_id"] as? String
        Task {
            var qoe=knownAsset.map {NativePlaybackQoE(asset:$0,client:client,began:intent)}
            defer { if self.previewGeneration==generation {self.previewLoading=false;self.nativeProxyWaiting=false} }
            var key:String?
            var failureReason:String?
            defer {if let key {Task {_=try? await client.post("api/media/agent/shared-previews/"+key+"/close",timeout:5)}}}
            do {
                // Reuse this exact prepared window only after checking the current
                // agent identity and revision with the bridge. No PhotoKit read.
                if let identity=self.nativeProxyIdentity,identity.local==local,identity.revision==revision,
                   identity.start==start,let file=self.nativeProxyFile,let player=self.player,
                   FileManager.default.fileExists(atPath:file.path) {
                    _=try await client.post("api/media/agent/shared-previews/availability",
                                            ["local_identifier":local,"revision":revision,"start":start],timeout:5)
                    guard self.previewGeneration==generation,self.selected==local,self.player===player,
                          self.nativeProxyFile==file,!self.updateRequested else {throw CancellationError()}
                    await player.seek(to:.zero,toleranceBefore:.zero,toleranceAfter:.zero)
                    guard self.previewGeneration==generation,self.selected==local,self.player===player,
                          !self.updateRequested else {throw CancellationError()}
                    self.nativeQoE?.finish("cancelled");self.nativeQoE=qoe;qoe?.bind(player)
                    player.play();self.sourcePlaybackAvailability="Proxy ready"
                    self.status="Replaying prepared preview"
                    return
                }
                var body:[String:Any]=["local_identifier":local,"revision":revision,"start":start]
                if let qoe {body["qoe_session_id"]=qoe.session}
                var state=try await client.post("api/media/agent/shared-previews/open",body,timeout:8)
                if qoe==nil,let id=state["asset_id"] as? String {
                    qoe=NativePlaybackQoE(asset:id,client:client,began:intent)
                }
                guard let id=state["session_id"] as? String,id.count==48 else {throw MediaAccess.AccessError.noFrame}
                key=id
                guard self.previewGeneration==generation,self.selected==local,!self.updateRequested else {throw CancellationError()}
                self.nativeProxyWaiting=true
                self.sourcePlaybackAvailability=state["state"] as? String == "ready" ? "Proxy ready" : "Preparing proxy"
                let route="api/media/agent/shared-previews/"+id
                let deadline=ContinuousClock.now.advanced(by:.seconds(120))
                var approved=false
                while state["state"] as? String != "ready" {
                    guard self.previewGeneration==generation,self.selected==local,!self.updateRequested,ContinuousClock.now<deadline else {throw CancellationError()}
                    let phase=state["state"] as? String ?? ""
                    if phase=="network_required" && !approved {
                        self.sourcePlaybackAvailability="iCloud retrieval required"
                        // This action follows the owner's explicit Preview click.
                        state=try await client.post(route+"/allow-network",timeout:8);approved=true;continue
                    }
                    guard ["queued","claimed","policy_deferred","waiting_shared","preparing_proxy"].contains(phase) else {
                        failureReason=state["failure_reason"] as? String
                        throw MediaAccess.AccessError.noFrame
                    }
                    try await Task.sleep(nanoseconds:750_000_000)
                    state=try await client.post(route+"/status",timeout:5)
                }
                let data=try await client.sharedPreview(id)
                guard self.previewGeneration==generation,self.selected==local,!self.updateRequested else {throw CancellationError()}
                let folder=FileManager.default.temporaryDirectory.appendingPathComponent("companion-native-proxies",isDirectory:true)
                try FileManager.default.createDirectory(at:folder,withIntermediateDirectories:true,attributes:[.posixPermissions:0o700])
                let capacity=try folder.resourceValues(forKeys:[.volumeAvailableCapacityForImportantUsageKey]).volumeAvailableCapacityForImportantUsage
                guard let capacity,capacity>Int64(data.count)+128*1024*1024 else {throw MediaAccess.AccessError.noFrame}
                let file=folder.appendingPathComponent(UUID().uuidString+".mp4")
                try data.write(to:file,options:.atomic)
                do {try FileManager.default.setAttributes([.posixPermissions:0o600],ofItemAtPath:file.path)}
                catch {try? FileManager.default.removeItem(at:file);throw error}
                self.player?.pause();self.player=nil;self.releaseNativeProxy();self.nativeProxyFile=file
                self.nativeProxyIdentity=(local,revision,start)
                let player=AVPlayer(url:file);self.player=player
                self.nativeQoE=qoe;qoe?.bind(player);player.play()
                self.sourcePlaybackAvailability="Proxy ready"
                self.nativePreviewEnd=state["end"] as? Double ?? start
                self.status="Playing Standard preview · up to 20 seconds"
            } catch {
                if error is CancellationError {qoe?.finish("cancelled")} else {qoe?.fail(failureReason)}
                if self.previewGeneration==generation {
                    self.status="Shared preview unavailable"+(failureReason.map {" · "+$0.replacingOccurrences(of:"_",with:" ")} ?? " · check the source or retry")
                }
            }
        }
    }

    func refreshLibrary(images: Bool? = nil, oldest: Bool? = nil) {
        guard !compositionPlayback else { stopPlayback(); return }
        searchTask?.cancel(); searchGeneration = UUID()
        contextTask?.cancel()
        contextLoading = false
        contextGeneration = UUID()
        select("")
        filenames = [:]
        let auth = PHPhotoLibrary.authorizationStatus(for: .readWrite)
        photosAuthorized = auth == .authorized || auth == .limited
        if !photosAuthorized { studioCache.bind(nil) }
        guard photosAuthorized else {
            searchQuery = ""; searchResult = nil; rankedAssets = nil; searchStatus = ""
            contexts = [:]; identities = [:]
            library = nil; videos = []; libraryCount = 0; pageOffset = 0
            contextStatus = "Photos authorization required"
            status = "Photos access not granted. No library data read."
            return
        }
        if let images { browsingImages = images }
        if let oldest { oldestFirst = oldest }
        let options = PHFetchOptions()
        options.sortDescriptors = [NSSortDescriptor(key: "creationDate", ascending: oldestFirst)]
        library = PHAsset.fetchAssets(with: browsingImages ? .image : .video, options: options)
        libraryCount = rankedAssets?.count ?? library?.count ?? 0
        loadPage(0)
        if !searchQuery.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { submitSearch() }
        status = "Browse authorized Photos references. Thumbnails are local-only; video preview may use Apple-managed network access."
    }

    func loadPage(_ offset: Int) {
        guard !compositionPlayback else { stopPlayback(); return }
        let auth = PHPhotoLibrary.authorizationStatus(for: .readWrite)
        guard auth == .authorized || auth == .limited else { refreshLibrary(); return }
        guard let library else { return }
        contextTask?.cancel()
        contextLoading = false
        contextGeneration = UUID()
        select("")
        let count = rankedAssets?.count ?? library.count
        let last = max(0, (count - 1) / Self.pageSize * Self.pageSize)
        pageOffset = max(0, min(offset, last))
        videos = (pageOffset..<min(pageOffset + Self.pageSize, count)).map { rankedAssets?[$0] ?? library.object(at: $0) }
        let revisions = Dictionary(uniqueKeysWithValues: videos.map { ($0.localIdentifier, AssetDiscovery.revision($0)) })
        contexts = contexts.filter { revisions[$0.key] == $0.value.revision && revisions[$0.key] != nil }
        identities = identities.filter { revisions[$0.key] != nil && revisions[$0.key] == ($0.value["revision"] as? String) }
        filenames = Dictionary(uniqueKeysWithValues: videos.map { asset in
            (asset.localIdentifier, PHAssetResource.assetResources(for: asset).first?.originalFilename ?? "Photos asset")
        })
        select(videos.first?.localIdentifier ?? "")
        refreshContext()
    }

    func refreshDemandContext() {
        guard rankedAssets != nil, !contextLoading, NSApp.isActive else { return }
        refreshContext()
    }
    func refreshContext() {
        guard !updateRequested else { return }
        contextTask?.cancel()
        contextLoading = false
        let generation = UUID()
        contextGeneration = generation
        guard photosAuthorized, !videos.isEmpty else { contextStatus = "No assets to inspect"; return }
        guard let client else { contextStatus = "Agent not paired · local metadata available"; return }
        let references = videos.map { ["local_identifier": $0.localIdentifier, "revision": AssetDiscovery.revision($0)] }
        if contexts.isEmpty {contextStatus = "Loading existing analysis for this page…"}
        contextLoading = true
        contextTask = Task { [weak self] in
            defer {if let self,self.contextGeneration == generation {self.contextLoading=false}}
            do {
                let result = try await client.post("api/media/agent/inspect", ["assets": references])
                guard let self, !Task.isCancelled, self.contextGeneration == generation else { return }
                guard let rows = result["assets"] as? [[String:Any]] else {
                    self.contextStatus = "Incomplete context response · showing last loaded results"
                    return
                }
                var values = self.contexts
                for row in rows {
                    guard let local = row["local_identifier"] as? String,
                          let asset = self.videos.first(where: { $0.localIdentifier == local }),
                          row["revision"] as? String == AssetDiscovery.revision(asset) else { continue }
                    let incoming = LibraryContext(row)
                    // An incomplete server response must not erase previously
                    // verified, same-revision evidence. Cached text is display
                    // only when current discovery cannot be established.
                    values[local] = incoming.preservingEvidence(from: values[local])
                    if incoming.discovered {
                        self.identities[local] = row
                    } else {
                        self.identities.removeValue(forKey: local)
                    }
                }
                self.contexts = values
                self.contextStatus = "Current-revision analysis · sampled evidence only"
            } catch {
                guard let self, !Task.isCancelled, self.contextGeneration == generation else { return }
                self.contextStatus = "Context refresh unavailable · showing last loaded results"
            }
        }
    }
    func analyzeSelected() {
        guard let current = videos.first(where: { $0.localIdentifier == selected }),
              let identity=identities[selected], identity["revision"] as? String == AssetDiscovery.revision(current),
              let asset=identity["asset_id"] as? String else {
            agentStatus = "Reference not yet registered at its current revision; refresh context after discovery."
            return
        }
        // Analysis is initiated through the operator-authenticated dashboard, never with an agent token.
        agentStatus="Open Companion → Assets → Analyze · asset \(asset.prefix(12))"
    }

    func authorize() {
        let existing = PHPhotoLibrary.authorizationStatus(for: .readWrite)
        if existing == .authorized || existing == .limited {
            // A previously granted authorization must not depend on a new
            // TCC callback before the background agent can start polling.
            Task { @MainActor [weak self] in
                await self?.applyPhotoAuthorization()
            }
            return
        }
        PHPhotoLibrary.requestAuthorization(for: .readWrite) { _ in
            Task { @MainActor [weak self] in
                await self?.applyPhotoAuthorization()
            }
        }
    }
    private func applyPhotoAuthorization() async {
        // Re-read the effective OS decision rather than trusting an old
        // callback after an operator changes access in System Settings.
        let current = PHPhotoLibrary.authorizationStatus(for: .readWrite)
        guard current == .authorized || current == .limited else {
            refreshLibrary()
            return
        }
        photosAuthorized = true
        await startAgent()
        refreshLibrary()
    }
    func item(_ asset: PHAsset, network: Bool, original: Bool) async -> (AVPlayerItem?, [AnyHashable: Any]?) {
        await MediaAccess.requestVideo(asset,network:network,original:original)
    }

    func run() {
        guard !updateRequested, photosAuthorized, !busy, !previewLoading, let asset = videos.first(where: {$0.localIdentifier == selected}), asset.mediaType == .video else {return}
        busy = true
        Task {
            var usageBefore = rusage(); getrusage(RUSAGE_SELF, &usageBefore)
            let clock = ContinuousClock(); let started = clock.now
            // Probe original availability with network access disabled both before and after.
            let resourceBefore=await MediaAccess.resourceAvailability(asset)
            let (before, beforeInfo) = await item(asset, network: false, original: true)
            let beforeCloud = beforeInfo?[PHImageResultIsInCloudKey] as? Bool ?? false
            let cloudMappings = PHPhotoLibrary.shared().cloudIdentifierMappings(forLocalIdentifiers: [asset.localIdentifier])
            let cloudID = (try? cloudMappings[asset.localIdentifier]?.get())?.stringValue
            let (preview, _) = await item(asset, network: true, original: false)
            guard let preview else {
                status = "Fast-format preview unavailable. No original fallback attempted."
                busy = false; return
            }
            let generator = AVAssetImageGenerator(asset: preview.asset)
            generator.appliesPreferredTrackTransform = true
            generator.maximumSize = CGSize(width: 768, height: 768)
            generator.requestedTimeToleranceBefore = CMTime(seconds: 0.15, preferredTimescale: 600)
            generator.requestedTimeToleranceAfter = CMTime(seconds: 0.15, preferredTimescale: 600)
            var frames: [[String: Any]] = []; var firstFrame: Double? = nil
            for fraction in [0.14, 0.50, 0.84] {
                let requested = max(0, asset.duration * fraction)
                do {
                    let result = try await MediaAccess.generatedFrame(generator,at: CMTime(seconds: requested, preferredTimescale: 600))
                    let data = try await MediaAccess.jpeg(result.image)
                    let elapsed = started.duration(to: clock.now)
                    if firstFrame == nil {firstFrame = Double(elapsed.components.seconds) + Double(elapsed.components.attoseconds) / 1e18}
                    frames.append(["requested_seconds": requested, "actual_seconds": result.actualTime.seconds,
                                   "width": result.image.width, "height": result.image.height, "jpeg_bytes": data.count,
                                   "sha256": SHA256.hash(data: data).map {String(format:"%02x", $0)}.joined()])
                    // Encoded bytes are transient. This probe persists only the report, not frames.
                } catch {
                    let generatorError=error as NSError
                    do {
                        let (image, actual)=try await MediaAccess.playbackFrame(preview,at:requested)
                        let data=try await MediaAccess.jpeg(image)
                        if firstFrame == nil {let e=started.duration(to:clock.now);firstFrame=Double(e.components.seconds)+Double(e.components.attoseconds)/1e18}
                        frames.append(["requested_seconds":requested,"actual_seconds":actual,"strategy":"playback_pixel_buffer","jpeg_bytes":data.count,"width":image.width,"height":image.height,"sha256":SHA256.hash(data:data).map {String(format:"%02x",$0)}.joined(),
                                       "generator_error_domain":generatorError.domain,"generator_error_code":generatorError.code])
                    } catch {
                        let e=error as NSError
                        frames.append(["requested_seconds":requested,"generator_error_domain":generatorError.domain,"generator_error_code":generatorError.code,"playback_error_domain":e.domain,"playback_error_code":e.code])
                    }
                }
            }
            let resourceAfter=await MediaAccess.resourceAvailability(asset)
            let (after, afterInfo) = await item(asset, network: false, original: true)
            let elapsed = started.duration(to: clock.now)
            var usageAfter = rusage(); getrusage(RUSAGE_SELF, &usageAfter)
            let payload: [String: Any] = [
                "provider": "apple_photos", "local_identifier": asset.localIdentifier,
                "cloud_identifier": cloudID as Any? ?? NSNull(),
                "revision_observation": asset.modificationDate?.timeIntervalSince1970 as Any? ?? NSNull(),
                "delivery_requested": "fastFormat", "version": "current", "network_access": true,
                "original_available_without_network_before": before != nil,
                "original_cloud_flag_before": beforeCloud,
                "original_available_without_network_after": after != nil,
                "original_cloud_flag_after": afterInfo?[PHImageResultIsInCloudKey] as? Bool ?? false,
                "cloud_only_confirmed": NSNull(), "cloud_only_candidate": before == nil && beforeCloud,
                "original_network_required_before":resourceBefore["state"] as? String == "network_required",
                "original_network_required_after":resourceAfter["state"] as? String == "network_required",
                "original_resource_before":resourceBefore,"original_resource_after":resourceAfter,
                "playback_access_log":MediaAccess.accessTelemetry(preview),
                "frames": frames, "time_to_first_frame_seconds": firstFrame as Any? ?? NSNull(),
                "duration_seconds": Double(elapsed.components.seconds) + Double(elapsed.components.attoseconds)/1e18,
                "companion_media_files_written": 0,
                "source_bytes_transferred": NSNull(), "peak_process_memory_bytes": usageAfter.ru_maxrss, "process_block_output_delta": usageAfter.ru_oublock - usageBefore.ru_oublock,
                "provider_cache_writes": NSNull(), "original_materialization": "unverified; availability probes do not prove physical storage behavior",
                "limitations": ["PhotoKit does not expose complete source byte counts or cache writes.","Requested delivery quality is not guaranteed delivered quality.","Frame hashes and timestamps are measurements, not semantic accuracy validation."]
            ]
            if let data = try? JSONSerialization.data(withJSONObject: payload, options: [.prettyPrinted, .sortedKeys]) {
                report = String(decoding: data, as: UTF8.self)
                let directory=support.appendingPathComponent("probe-reports")
                try? FileManager.default.createDirectory(at:directory,withIntermediateDirectories:true,attributes:[.posixPermissions:0o700])
                let id=SHA256.hash(data:Data(asset.localIdentifier.utf8)).map {String(format:"%02x",$0)}.joined()
                try? data.write(to:directory.appendingPathComponent(id+"-latest.json"),options:[.atomic,.completeFileProtection])
            }
            status = "Probe finished. Review actual frame times, dimensions and original availability below."
            requests.forEach { PHImageManager.default().cancelImageRequest($0) };requests.removeAll()
            busy = false
        }
    }
}

// Context is intentionally read-only and limited to existing source-agent analysis.
struct LibraryContext {
    let revision: String
    let assetID: String?
    let evidenceAssetID: String?
    let discovered: Bool
    let cachedEvidence: Bool
    let perception: String
    let understanding: String
    let acquisition: String
    let posterIndexed: Bool
    let posterDescription: String?
    let description: String?
    let keywords: [String]
    init(_ value: [String:Any]) {
        revision = value["revision"] as? String ?? ""
        assetID = value["asset_id"] as? String
        evidenceAssetID = value["evidence_asset_id"] as? String ?? assetID
        discovered = assetID != nil
        cachedEvidence = value["cached_evidence"] as? Bool ?? false
        perception = value["perception_state"] as? String ?? "not requested"
        understanding = value["understanding_state"] as? String ?? "not requested"
        acquisition = value["acquisition_state"] as? String ?? "local availability unknown"
        posterIndexed = value["poster_indexed"] as? Bool ?? false
        posterDescription = value["poster_description"] as? String
        description = value["description"] as? String
        keywords = value["keywords"] as? [String] ?? []
    }
    func preservingEvidence(from prior: LibraryContext?) -> LibraryContext {
        // Never project evidence onto a changed asset revision or another
        // identity. A missing current association may retain text for display,
        // but it never restores a privileged/authorized asset identity.
        guard let prior, (prior.discovered || prior.cachedEvidence), !revision.isEmpty,
              revision == prior.revision, let originalAssetID = prior.evidenceAssetID,
              assetID == originalAssetID || assetID == nil else { return self }
        let oldDescription = prior.description?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let currentDescription = description?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let carryDescription = currentDescription.isEmpty && !oldDescription.isEmpty
        let carryKeywords = keywords.isEmpty && !prior.keywords.isEmpty
        guard carryDescription || carryKeywords else { return self }
        var recovered: [String:Any] = [
            "revision": revision,
            "evidence_asset_id": originalAssetID,
            "perception_state": perception,
            "understanding_state": understanding,
            "acquisition_state": acquisition,
            "cached_evidence": true,
            "poster_indexed": posterIndexed,
            "poster_description": posterDescription as Any,
            "description": carryDescription ? oldDescription : currentDescription,
            "keywords": carryKeywords ? prior.keywords : keywords
        ]
        if let assetID {recovered["asset_id"] = assetID}
        return LibraryContext(recovered)
    }
}

struct LibraryThumbnail: View {
    let asset: PHAsset
    @State private var image: NSImage?
    @State private var request: PHImageRequestID?
    @State private var generation = UUID()
    private static let manager = PHCachingImageManager()

    var body: some View {
        ZStack {
            RoundedRectangle(cornerRadius: 6).fill(.quaternary)
            if let image {
                Image(nsImage: image).resizable().aspectRatio(contentMode: .fit)
            } else {
                Image(systemName: asset.mediaType == .video ? "film" : "photo").foregroundStyle(.secondary)
            }
        }
        .frame(width: 84, height: 54)
        .clipShape(RoundedRectangle(cornerRadius: 6))
        .onAppear { load() }
        .onChange(of: asset.localIdentifier + AssetDiscovery.revision(asset)) { _,_ in load() }
        .onDisappear {
            generation = UUID()
            if let request { Self.manager.cancelImageRequest(request) }
            request = nil
            image = nil
        }
    }

    private func load() {
        if let request { Self.manager.cancelImageRequest(request) }
        image=nil;request=nil
        let identity=asset.localIdentifier
        let revision=AssetDiscovery.revision(asset)
        let ticket = UUID()
        generation = ticket
        let options = PHImageRequestOptions()
        options.isNetworkAccessAllowed = false
        options.deliveryMode = .opportunistic
        options.resizeMode = .fast
        request = Self.manager.requestImage(for: asset, targetSize: CGSize(width: 168, height: 108),
                                             contentMode: .aspectFit, options: options) { result, _ in
            Task { @MainActor in
                guard generation == ticket, asset.localIdentifier == identity, AssetDiscovery.revision(asset) == revision, let result else { return }
                image = result
            }
        }
    }
}

private func durationLabel(_ duration: Double) -> String {
    guard duration.isFinite, duration >= 0 else { return "—" }
    let seconds = Int(duration.rounded(.down))
    return seconds >= 3600
        ? String(format: "%d:%02d:%02d", seconds / 3600, seconds / 60 % 60, seconds % 60)
        : String(format: "%d:%02d", seconds / 60, seconds % 60)
}

@MainActor private final class PlaybackEndSignal { var ended=false; var failed=false }

struct LibraryBrowser: View {
    @ObservedObject var probe: Probe
    @State private var showIntelligence = false
    @State private var gridMode = true
    @State private var gridSize: CGFloat = 72
    private var selectedAsset: PHAsset? { probe.videos.first { $0.localIdentifier == probe.selected } ?? AssetDiscovery.asset(localIdentifier:probe.selected) }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                VStack(alignment: .leading, spacing: 4) {
                    Text("Companion Library Agent").font(.title2.bold())
                    Text(probe.status).font(.caption).foregroundStyle(.secondary)
                    Text("Native source · " + ((Bundle.main.object(forInfoDictionaryKey: "CompanionSourceRevision") as? String).map { String($0.prefix(12)) } ?? "unidentified build") + ((Bundle.main.object(forInfoDictionaryKey: "CompanionSourceDirty") as? Bool) == true ? " · modified source" : "")).font(.caption2).foregroundStyle(.secondary)
                    Text(probe.connectionStatus).font(.caption).accessibilityIdentifier("native-connection-status")
                    Text(probe.agentStatus).font(.caption)
                    if !probe.updateStatus.isEmpty { Text(probe.updateStatus).font(.caption).accessibilityIdentifier("native-update-status") }
                    DisclosureGroup("Service status") {
                        VStack(alignment: .leading, spacing: 3) {
                            Text(probe.discoveryStatus)
                            Text(probe.thumbnailStatus)
                            Text(probe.playbackStatus)
                        }.font(.caption).foregroundStyle(.secondary)
                    }.font(.caption)
                    if let eligible=probe.eligibleAssetCount {
                        Text("Automatic analysis scope · \(eligible.formatted()) eligible references (includes completed work)").font(.caption).foregroundStyle(.secondary)
                    }
                }
                Spacer()
                Button("Allow Photos access", action: probe.authorize)
                Button("Refresh library") { probe.refreshLibrary() }
                Button("Intelligence Studio", systemImage: "cpu") { showIntelligence = true }
            }
            HStack {
                Picker("Media", selection: Binding(get: { probe.browsingImages }, set: { probe.refreshLibrary(images: $0) })) {
                    Text("Videos").tag(false)
                    Text("Images").tag(true)
                }.pickerStyle(.segmented).frame(maxWidth: 180)
                Picker("Capture date", selection: Binding(get: { probe.oldestFirst }, set: { probe.refreshLibrary(oldest: $0) })) {
                    Text("Newest first").tag(false)
                    Text("Oldest first").tag(true)
                }.frame(maxWidth: 245)
                Spacer()
                Text(probe.rankedAssets == nil ? "\(probe.libraryCount.formatted()) authorized \(probe.browsingImages ? "images" : "videos")" : "\(probe.libraryCount.formatted()) matching videos")
                    .font(.subheadline.monospacedDigit())
                Button("Refresh context", action: probe.refreshContext).disabled(!probe.photosAuthorized)
            }
            HStack {
                TextField("Search your videos and evidence", text: $probe.searchQuery)
                    .onSubmit { probe.submitSearch() }
                    .onChange(of: probe.searchQuery) { _, value in
                        if value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
                           probe.rankedAssets != nil || !probe.searchStatus.isEmpty { probe.clearSearch() }
                    }
                Button("Search") { probe.submitSearch() }.disabled(!probe.photosAuthorized)
                Button("Clear") { probe.clearSearch() }.disabled(probe.searchQuery.isEmpty && probe.rankedAssets == nil)
            }
            if !probe.searchStatus.isEmpty {
                Text(probe.searchStatus).font(.caption).foregroundStyle(.secondary)
                    .task {
                        while !Task.isCancelled {
                            do { try await Task.sleep(for: .seconds(15)) } catch { return }
                            probe.refreshDemandContext()
                        }
                    }
            }
            Text(probe.contextStatus).font(.caption).foregroundStyle(.secondary)
            Divider()
            HSplitView {
                VStack(alignment: .leading, spacing: 8) {
                    HStack {
                        Toggle("Library grid", isOn: $gridMode).toggleStyle(.switch)
                        if gridMode {
                            Slider(value: $gridSize, in: 12...200).accessibilityLabel("Grid zoom")
                            Text("\(Int(gridSize)) px").font(.caption.monospacedDigit())
                        }
                    }
                    if gridMode, let snapshot = probe.gridSnapshot {
                        PhotoLibraryGrid(snapshot: snapshot, ranked: probe.rankedAssets, size: gridSize, selected: probe.selected,
                                         onSelect: probe.selectGridAsset, onZoom: { gridSize = $0 })
                    } else if probe.videos.isEmpty {
                        ContentUnavailableView("No media on this page", systemImage: "photo.on.rectangle",
                                               description: Text("Grant Photos access or refresh the library."))
                    } else {
                        List(probe.videos, id: \.localIdentifier) { asset in
                            Button {
                                probe.select(asset.localIdentifier)
                                probe.signalInterest("select", asset: asset)
                            } label: {
                                HStack(alignment: .top, spacing: 10) {
                                    LibraryThumbnail(asset: asset)
                                    VStack(alignment: .leading, spacing: 4) {
                                        HStack {
                                            Text(probe.filenames[asset.localIdentifier] ?? "Photos asset").fontWeight(.medium).lineLimit(1)
                                            Spacer()
                                            if asset.mediaType == .video {
                                                Text(durationLabel(asset.duration)).monospacedDigit()
                                            }
                                        }
                                        Text("\(asset.creationDate?.formatted(date: .abbreviated, time: .shortened) ?? "Unknown capture date") · \(asset.pixelWidth) × \(asset.pixelHeight)")
                                            .font(.caption).foregroundStyle(.secondary)
                                        if let context = probe.contexts[asset.localIdentifier] {
                                            if context.posterIndexed { Label("Poster indexed", systemImage: "photo").font(.caption2).foregroundStyle(.secondary) }
                                            Text(context.description ?? context.posterDescription.map { "Poster description: " + $0 } ?? (context.discovered ? "Visual: \(context.perception) · Understanding: \(context.understanding)" : "Awaiting current-revision discovery"))
                                                .font(.caption).lineLimit(2).foregroundStyle(.secondary)
                                        } else {
                                            Text("Semantic context not loaded").font(.caption).foregroundStyle(.secondary)
                                        }
                                    }
                                }.padding(6).frame(maxWidth: .infinity, alignment: .leading)
                                    .background(probe.selected == asset.localIdentifier ? Color.accentColor.opacity(0.15) : Color.clear)
                                    .contentShape(Rectangle())
                            }.buttonStyle(.plain)
                        }.listStyle(.inset)
                    }
                    HStack {
                        Button("Previous") { probe.loadPage(probe.pageOffset - Probe.pageSize) }
                            .disabled(gridMode || probe.pageOffset == 0)
                        Spacer()
                        Text(probe.libraryCount == 0 ? "0 assets" : "\(probe.pageOffset + 1)–\(min(probe.pageOffset + Probe.pageSize, probe.libraryCount)) of \(probe.libraryCount)")
                            .font(.caption.monospacedDigit())
                        Spacer()
                        Button("Next") { probe.loadPage(probe.pageOffset + Probe.pageSize) }
                            .disabled(gridMode || probe.pageOffset + Probe.pageSize >= probe.libraryCount)
                    }
                }.frame(minWidth: 370)
                ScrollView {
                    if probe.compositionPlayback {
                        VStack(alignment:.leading,spacing:12) {
                            Text("Saved composition review").font(.headline)
                            if let player=probe.player {
                                NativePlayer(player:player,composition:true).frame(height:300)
                            } else {
                                ProgressView("Preparing local sequence")
                            }
                            Text(probe.playbackCaption).frame(maxWidth:.infinity,alignment:.center)
                                .font(.body).padding(6)
                            Text(String(format:"Timeline %.2f s",probe.playbackPosition)).monospacedDigit()
                            Button("Stop sequence",action:probe.stopPlayback)
                            Text("Native in-memory review · captions shown separately · no rendered output").font(.caption)
                        }.frame(maxWidth:.infinity,alignment:.leading).padding(12)
                    } else if let asset = selectedAsset {
                        VStack(alignment: .leading, spacing: 12) {
                            Text(probe.filenames[asset.localIdentifier] ?? "Photos asset").font(.headline).textSelection(.enabled)
                            Text(asset.creationDate?.formatted() ?? "Unknown capture date").foregroundStyle(.secondary)
                            Text("\(asset.pixelWidth) × \(asset.pixelHeight)" + (asset.mediaType == .video ? " · \(durationLabel(asset.duration))" : ""))
                            if let player = probe.player {
                                NativePlayer(player: player).frame(height: 230)
                            } else {
                                LibraryThumbnail(asset: asset).id(asset.localIdentifier + AssetDiscovery.revision(asset))
                            }
                            if asset.mediaType == .video {
                                Text(probe.sourcePlaybackAvailability).font(.caption).foregroundStyle(.secondary)
                                HStack {
                                    Button("Play preview", action: probe.preview).disabled(probe.busy)
                                    if probe.nativePreviewEnd>0 && probe.nativePreviewEnd<asset.duration {
                                        Button("Next window",action:probe.nextPreviewWindow).disabled(probe.busy)
                                    }
                                    Button("Stop preview", action: probe.stopPlayback).disabled(probe.busy)
                                    Button("Probe fast preview", action: probe.run).disabled(probe.busy)
                                }
                            }
                            Divider()
                            Text("Semantic context").font(.headline)
                            if let context = probe.contexts[asset.localIdentifier] {
                                Text(context.description ?? "No generated description for this revision.")
                                    .textSelection(.enabled)
                                if context.cachedEvidence {
                                    Text("Previously verified context · current source association pending")
                                        .font(.caption).foregroundStyle(.secondary)
                                }
                                if !context.keywords.isEmpty {
                                    Text(context.keywords.joined(separator: " · ")).font(.caption).foregroundStyle(.secondary)
                                }
                                LabeledContent("Catalog", value: context.discovered ? "Registered" : "Pending")
                                LabeledContent("Source acquisition", value: context.acquisition)
                                if context.acquisition=="network required · deferred",asset.mediaType == .video,asset.duration<=120 {
                                    Button("Retrieve selected video once…",action:probe.retrySelectedWithNetwork).disabled(probe.busy)
                                }
                                LabeledContent("Visual indexing", value: context.perception)
                                if context.posterIndexed { LabeledContent("Poster visual", value: "Indexed · no timestamp") }
                                if let caption = context.posterDescription { Text("Poster description: " + caption).font(.caption) }
                                LabeledContent("Semantic understanding", value: context.understanding)
                            } else {
                                Text("Not loaded. Refresh context after discovery or indexing.").foregroundStyle(.secondary)
                            }
                            Text("Generated descriptions are inferred from sampled representations, not full-video verification.")
                                .font(.caption).foregroundStyle(.secondary)
                            Button("Locate analysis in Companion", action: probe.analyzeSelected)
                            if !probe.report.isEmpty {
                                Divider()
                                Text("Last diagnostic report").font(.headline)
                                Text(probe.report).font(.system(.caption, design: .monospaced)).textSelection(.enabled)
                            }
                        }.frame(maxWidth: .infinity, alignment: .leading).padding(12)
                    } else {
                        Text("Select a library asset.").foregroundStyle(.secondary).padding()
                    }
                }.frame(minWidth: 300)
            }
        }.padding(16).frame(minWidth: 850, minHeight: 600)
        .sheet(isPresented: $showIntelligence) {
            VStack(spacing: 0) {
                HStack {
                    Text("Companion — Intelligence Studio").font(.headline)
                    Spacer()
                    Button("Done") { showIntelligence = false }
                }.padding(12)
                Divider()
                IntelligenceWorkspaceHost(client: probe.studioClient, selection: probe.studioSelection, searchResult: probe.searchResult, selectTarget: probe.selectReference, cache: probe.studioCache)
            }.frame(minWidth: 850, minHeight: 600)
        }
    }
}

#if !COMPANION_QOE_REFERENCE_PROBE
@main struct PhotosProbeApp: App {
    @AppStorage("collectVideoLocations") private var collectVideoLocations=false
    @AppStorage("automaticCloudHydration") private var automaticCloudHydration=false
    @AppStorage("localAudioIntelligence") private var localAudioIntelligence=false
    @AppStorage("localSpeechIntelligence") private var localSpeechIntelligence=false
    @State private var speechPermission="Not checked"
    @StateObject private var probe = Probe()
    var body: some Scene {
        WindowGroup("Companion — Library Agent") {
            LibraryBrowser(probe: probe)
        }
        .commands {
            CommandMenu("Agent") {
                Button("Install Local Update…") { probe.requestUpdate() }
                    .disabled(probe.updateRequested)
                Button("Resume After Cancelled Update") { probe.resumeAfterUpdate() }
                    .disabled(!probe.updateRequested)
            }
        }
        Settings {
            Form {
                Toggle("Automatically retrieve deferred iCloud videos",isOn:$automaticCloudHydration)
                Text("Off by default. Apple may download video data. Fast representations, one request at a time, up to 12 per hour and two minutes per video. Turning this off prevents new automatic retrievals.").font(.caption)
                Text(probe.acquisitionSummary).font(.caption)
                HStack {
                    Button("Refresh acquisition policy") {probe.refreshAcquisitionPolicy()}
                    Button("Pause") {probe.controlAcquisition("pause")}
                    Button("Resume") {probe.controlAcquisition("resume")}
                    Button("Revoke") {probe.controlAcquisition("revoke")}
                }
                Toggle("Analyze authorized audio",isOn:$localAudioIntelligence)
                Text("Off by default. Uses idle visual-worker capacity for bounded audio measurements and selected sound classification. Uses temporary iCloud copies only within the persistent acquisition policy. No audio export or cloud recognition.").font(.caption)
                Toggle("Recognize speech on this Mac",isOn:$localSpeechIntelligence).disabled(!localAudioIntelligence)
                Button("Request Speech permission") {
                    SFSpeechRecognizer.requestAuthorization { status in
                        DispatchQueue.main.async {speechPermission=status == .authorized ? "Authorized" : "Not authorized"}
                    }
                }.disabled(!localAudioIntelligence || !localSpeechIntelligence)
                Text("Speech: "+speechPermission+" · on-device only, no cloud fallback.").font(.caption)
                Toggle("Use video capture locations for discovery",isOn:$collectVideoLocations)
                Text("Optional rounded coordinates from existing Photos metadata. No reverse geocoding or original media reads. Changing this setting refreshes the catalog metadata; previous observations are replaced as pages arrive.").font(.caption)
            }.padding(20).frame(width:600)
            .task {while !Task.isCancelled {probe.refreshAcquisitionPolicy();try? await Task.sleep(nanoseconds:10_000_000_000)}}
            .onChange(of:localAudioIntelligence){_,_ in probe.updateAudioSettings()}
            .onChange(of:localSpeechIntelligence){_,_ in probe.updateAudioSettings()}
        }
    }
}
#endif
import AVKit
struct NativePlayer: NSViewRepresentable {
    let player: AVPlayer
    var composition = false
    final class Coordinator {
        var observation:NSKeyValueObservation?
        func watch(_ view:AVPlayerView) {
            observation=view.observe(\.isReadyForDisplay,options:[.initial,.new]) { view,_ in
                if view.isReadyForDisplay,let player=view.player {
                    NotificationCenter.default.post(name:Notification.Name("BlackBoxPlayerReadyForDisplay"),object:player)
                }
            }
        }
    }
    func makeCoordinator() -> Coordinator {Coordinator()}
    func makeNSView(context: Context) -> AVPlayerView {
        let view=AVPlayerView();view.player=player;view.controlsStyle=composition ? .none : .inline
        context.coordinator.watch(view);return view
    }
    func updateNSView(_ view: AVPlayerView, context: Context) {
        if view.player !== player {view.player=player;context.coordinator.watch(view)}
        view.controlsStyle=composition ? .none : .inline
    }
}
