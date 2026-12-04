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
            player = AVPlayer(playerItem: preview)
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
                        player?.replaceCurrentItem(with:nil);player=nil
                        let (image, actual)=try await MediaAccess.playbackFrame(preview,at:requested)
                        let data=try await MediaAccess.jpeg(image)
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
            }
            status = "Probe finished. Review actual frame times, dimensions and original availability below."
            player?.pause();player?.replaceCurrentItem(with:nil);player=nil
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
                HStack {
                    Button("Allow Photos access", action: probe.authorize)
                    Picker("Video", selection: $probe.selected) {
                        ForEach(probe.videos, id: \.localIdentifier) { asset in
                            Text("\(asset.creationDate?.formatted() ?? "Video") · \(Int(asset.duration))s · \(asset.pixelWidth)×\(asset.pixelHeight)").tag(asset.localIdentifier)
                        }
                    }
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
