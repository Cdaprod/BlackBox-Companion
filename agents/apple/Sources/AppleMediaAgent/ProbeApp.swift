// Native proof of concept. No video exports or application-owned image files.
import SwiftUI
import Photos
import AVFoundation
import AppleMediaCore
import CryptoKit
import Darwin

@MainActor final class Probe: ObservableObject {
    @Published var status = "Ready. Grant Photos access to inspect video representations."
    @Published var videos: [PHAsset] = []
    @Published var selected: String = ""
    @Published var report = ""
    @Published var busy = false
    @Published var player: AVPlayer? = nil
    private var requests: [PHImageRequestID] = []
    private var client: CompanionClient?
    private var poller: Task<Void,Never>?
    @Published var agentStatus = "Agent not paired"
    private var identities: [String:[String:Any]] = [:]
    private let support = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/BlackBoxCompanion")

    init() {
        client=try? CompanionClient(configuration:support.appendingPathComponent("apple-agent.json"))
        if PHPhotoLibrary.authorizationStatus(for:.readWrite) == .authorized || PHPhotoLibrary.authorizationStatus(for:.readWrite) == .limited {authorize()}
    }
    func startAgent() async {
        guard let client, poller == nil else {return}
        do {
            var records:[[String:Any]]=[]
            let mapping=PHPhotoLibrary.shared().cloudIdentifierMappings(forLocalIdentifiers:videos.map(\.localIdentifier))
            for a in videos where a.duration>0 && a.duration.isFinite {
                let cloud=(try? mapping[a.localIdentifier]?.get())?.stringValue
                let revision="photos-observation-v1:\(a.modificationDate?.timeIntervalSince1970 ?? 0):\(a.duration):\(a.pixelWidth):\(a.pixelHeight)"
                var record:[String:Any]=["local_identifier":a.localIdentifier,"revision":revision,"filename":"\(a.creationDate?.ISO8601Format() ?? "Photos") · \(PHAssetResource.assetResources(for:a).first?.originalFilename ?? "video")","duration":a.duration,"width":a.pixelWidth,"height":a.pixelHeight]
                if let cloud {record["cloud_identifier"]=cloud};records.append(record)
            }
            let reply=try await client.post("api/media/agent/discover",["assets":records])
            for record in reply["assets"] as? [[String:Any]] ?? [] {
                if let id=record["local_identifier"] as? String {identities[id]=record}
            }
            agentStatus="Connected to Companion · \(identities.count) video references"
            poller=Task { [weak self] in
                while !Task.isCancelled {
                    guard let self else {return}
                    do {
                        if !self.busy {
                            let reply=try await client.post("api/media/agent/claim")
                            if let job=reply["job"] as? [String:Any] {await self.execute(job,client:client)}
                        }
                    } catch {self.agentStatus="Companion unavailable; retrying securely"}
                    try? await Task.sleep(nanoseconds:10_000_000_000)
                }
            }
        } catch {agentStatus="Agent connection failed; no footage was exported"}
    }
    func execute(_ job:[String:Any],client:CompanionClient) async {
        guard let key=job["key"] as? String,let local=job["local_identifier"] as? String,let revision=job["revision"] as? String,
              let asset=videos.first(where:{$0.localIdentifier==local}) else {return}
        busy=true;defer {busy=false}
        agentStatus="Sampling Photos frames for Companion"
        let began=ContinuousClock.now
        do {
            guard identities[local]?["revision"] as? String == revision else {throw MediaAccess.AccessError.noFrame}
            let before=await MediaAccess.resourceAvailability(asset)
            let (item,_)=await MediaAccess.requestVideo(asset,network:true,original:false)
            guard let item else {throw MediaAccess.AccessError.noFrame}
            let generator=AVAssetImageGenerator(asset:item.asset)
            generator.appliesPreferredTrackTransform=true;generator.maximumSize=CGSize(width:768,height:768)
            generator.requestedTimeToleranceBefore=CMTime(seconds:0.15,preferredTimescale:600)
            generator.requestedTimeToleranceAfter=CMTime(seconds:0.15,preferredTimescale:600)
            var frames:[[String:Any]]=[]
            for fraction in [0.14,0.50,0.84] {
                try Task.checkCancellation()
                let requested=asset.duration*fraction
                let image:CGImage;let actual:Double
                do {let frame=try await MediaAccess.generatedFrame(generator,at:CMTime(seconds:requested,preferredTimescale:600));image=frame.image;actual=frame.actualTime.seconds}
                catch {let frame=try await MediaAccess.playbackFrame(item,at:requested);image=frame.0;actual=frame.1}
                let data=try await MediaAccess.jpeg(image)
                frames.append(["requested_seconds":requested,"actual_seconds":actual,"jpeg":data.base64EncodedString()])
            }
            let after=await MediaAccess.resourceAvailability(asset)
            var usage=rusage();getrusage(RUSAGE_SELF,&usage)
            let elapsed=began.duration(to:ContinuousClock.now)
            func networkRequired(_ result:[String:Any]) -> Any {
                if result["state"] as? String == "network_required" {return true}
                if result["state"] as? String == "readable_prefix" {return false}
                return NSNull()
            }
            let payload:[String:Any]=["revision":revision,"frames":frames,"sampling_seconds":Double(elapsed.components.seconds)+Double(elapsed.components.attoseconds)/1e18,"native_peak_memory_bytes":usage.ru_maxrss,"original_network_required_before":networkRequired(before),"original_network_required_after":networkRequired(after)]
            _=try await client.post("api/media/agent/jobs/"+key+"/frames",payload)
            frames.removeAll()
            agentStatus="Frames delivered to local inference · no media files exported"
        } catch {
            _=try? await client.post("api/media/agent/jobs/"+key+"/fail")
            agentStatus="Sampling failed; saved knowledge remains available"
        }
    }
    func preview() {
        guard let asset=videos.first(where:{$0.localIdentifier==selected}) else {return}
        Task {
            let (item,_)=await self.item(asset,network:true,original:false)
            self.player?.pause();self.player = item.map {AVPlayer(playerItem:$0)}
            self.player?.play()
        }
    }
    func analyzeSelected() {
        guard let identity=identities[selected],let asset=identity["asset_id"] as? String else {return}
        // Analysis is initiated through the operator-authenticated dashboard, never with an agent token.
        agentStatus="Open Companion → Assets → Analyze · asset \(asset.prefix(12))"
    }

    func authorize() {
        PHPhotoLibrary.requestAuthorization(for: .readWrite) { status in
            Task { @MainActor in
                guard status == .authorized || status == .limited else {
                    self.status = "Photos access was not granted. No library data was read."; return
                }
                let options = PHFetchOptions()
                options.sortDescriptors = [NSSortDescriptor(key: "creationDate", ascending: false)]
                options.fetchLimit = 100
                let fetched = PHAsset.fetchAssets(with: .video, options: options)
                self.videos = (0..<fetched.count).map { fetched.object(at: $0) }
                self.selected = self.videos.first?.localIdentifier ?? ""
                self.status = "Select one of the 100 most recent videos, then run the preview probe."
                await self.startAgent()
            }
        }
    }
    func item(_ asset: PHAsset, network: Bool, original: Bool) async -> (AVPlayerItem?, [AnyHashable: Any]?) {
        await MediaAccess.requestVideo(asset,network:network,original:original)
    }

    func run() {
        guard !busy, let asset = videos.first(where: {$0.localIdentifier == selected}) else {return}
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

@main struct PhotosProbeApp: App {
    @StateObject private var probe = Probe()
    var body: some Scene {
        WindowGroup("Companion — Photos Preview Probe") {
            VStack(alignment: .leading, spacing: 16) {
                Text("Apple Photos representation probe").font(.title2)
                Text("Reads video metadata and requests a provider-managed fast preview. Apple may cache media. Companion exports no video or image files.")
                Text(probe.status)
                Text(probe.agentStatus).font(.caption)
                HStack {
                    Button("Allow Photos access", action: probe.authorize)
                    Picker("Video", selection: $probe.selected) {
                        ForEach(probe.videos, id: \.localIdentifier) { asset in
                            Text("\(asset.creationDate?.formatted() ?? "Video") · \(Int(asset.duration))s · \(asset.pixelWidth)×\(asset.pixelHeight)").tag(asset.localIdentifier)
                        }
                    }
                    Button("Play preview", action: probe.preview)
                    Button("Analyze in Companion",action:probe.analyzeSelected)
                    Button("Probe fast preview", action: probe.run).disabled(probe.busy || probe.selected.isEmpty)
                }
                if let player = probe.player { NativePlayer(player: player).frame(height: 200) }
                ScrollView { Text(probe.report).font(.system(.caption, design: .monospaced)).textSelection(.enabled).frame(maxWidth:.infinity, alignment:.leading) }
            }.padding(24).frame(minWidth: 850, minHeight: 650)
        }
    }
}
import AVKit
struct NativePlayer: NSViewRepresentable {
    let player: AVPlayer
    func makeNSView(context: Context) -> AVPlayerView { let view=AVPlayerView();view.player=player;return view }
    func updateNSView(_ view: AVPlayerView, context: Context) {view.player=player}
}
