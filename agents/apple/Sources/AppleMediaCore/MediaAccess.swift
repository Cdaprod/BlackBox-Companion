import Foundation
import Photos
import AVFoundation
import CoreGraphics
import CoreImage
import ImageIO
import UniformTypeIdentifiers
import VideoToolbox

public enum MediaAccess {
    public static func requestVideo(_ asset: PHAsset, network: Bool, original: Bool, highQuality: Bool = false, timeout: Double = 45) async -> (AVPlayerItem?,[AnyHashable:Any]?) {
        await withCheckedContinuation { continuation in
            let state=CompletionGate(continuation)
            let options=PHVideoRequestOptions();options.isNetworkAccessAllowed=network
            options.version=original ? .original : .current
            if !original {options.deliveryMode = highQuality ? .highQualityFormat : .fastFormat}
            let manager=PHImageManager.default()
            let id=manager.requestPlayerItem(forVideo:asset,options:options) {item,info in state.finish((item,info), cancelRequest: false)}
            state.setCancellation {manager.cancelImageRequest(id)}
            DispatchQueue.global().asyncAfter(deadline:.now()+timeout) {
                state.finish((nil,[PHImageErrorKey:NSError(domain:"Companion.PhotosTimeout",code:1)]))
            }
        }
    }

    public static func networkRequired(_ info:[AnyHashable:Any]?) -> Bool {
        let error=info?[PHImageErrorKey] as? NSError
        return info?[PHImageResultIsInCloudKey] as? Bool == true ||
            (error?.domain == PHPhotosErrorDomain && error?.code == PHPhotosError.Code.networkAccessRequired.rawValue)
    }

    public static func verifiedLocalFile(_ asset:AVAsset) -> Bool {
        guard let url=(asset as? AVURLAsset)?.url, url.isFileURL,
              url.host == nil || url.host == "" || url.host == "localhost" else {return false}
        return true
    }

    /// A composition is local only when every nonempty segment has a local
    /// file source. Never infer locality from a PhotoKit callback alone.
    public static func verifiedLocalRepresentation(_ asset:AVAsset) async -> Bool {
        if verifiedLocalFile(asset) {return true}
        guard let composition=asset as? AVComposition else {return false}
        // Composition tracks/segments are already materialized metadata.
        var count=0
        for track in composition.tracks {
            for segment in track.segments where !segment.isEmpty {
                guard let source=segment.sourceURL, source.isFileURL,
                      source.host == nil || source.host == "" || source.host == "localhost" else {return false}
                count += 1
            }
        }
        return count>0
    }

    /// Current representation; no original copy, export or network consent.
    @MainActor public static func localCurrentVideo(_ asset:PHAsset, timeout:Double=20, highQuality:Bool=false) async -> (AVAsset?,Bool) {
        let reply:(AVAsset?,Bool) = await withCheckedContinuation { continuation in
            let state=CompletionGate(continuation)
            let options=PHVideoRequestOptions()
            options.version = .current; options.deliveryMode = highQuality ? .highQualityFormat : .fastFormat
            options.isNetworkAccessAllowed=false
            let manager=PHImageManager.default()
            let id=manager.requestAVAsset(forVideo:asset,options:options) { source,_,info in
                let error=info?[PHImageErrorKey] as? NSError
                let cloud=(info?[PHImageResultIsInCloudKey] as? Bool == true) ||
                    (error?.domain == PHPhotosErrorDomain && error?.code == PHPhotosError.Code.networkAccessRequired.rawValue)
                state.finish((source,cloud),cancelRequest:false)
            }
            state.setCancellation {manager.cancelImageRequest(id)}
            DispatchQueue.global().asyncAfter(deadline:.now()+timeout) {state.finish((nil,false))}
        }
        if let source=reply.0, await verifiedLocalRepresentation(source) {return (source,false)}
        return (nil,reply.1)
    }

    /// Resolve the same network-disabled representation for probes and playback.
    @MainActor public static func localVideoRepresentation(_ asset:PHAsset,
        timing: ((String,Double)->Void)? = nil) async -> (AVAsset?,Bool) {
        let clock=ProcessInfo.processInfo
        var began=clock.systemUptime
        let (fast,fastCloud)=await localCurrentVideo(asset,timeout:8)
        timing?("local_fast_ms",(clock.systemUptime-began)*1000)
        if let fast {return (fast,false)}
        began=clock.systemUptime
        let (item,info)=await requestVideo(asset,network:false,original:false,timeout:8)
        timing?("local_player_ms",(clock.systemUptime-began)*1000)
        if let item,await verifiedLocalRepresentation(item.asset) {return (item.asset,false)}
        began=clock.systemUptime
        let (full,fullCloud)=await localCurrentVideo(asset,timeout:12,highQuality:true)
        timing?("local_quality_ms",(clock.systemUptime-began)*1000)
        if let full {return (full,false)}
        return (nil,fastCloud || fullCloud || networkRequired(info))
    }

    /// Match the visual worker's local-only acquisition fallbacks. Neither a
    /// PhotoKit callback nor a player item alone establishes local residency.
    @MainActor public static func localAudioSource(_ asset:PHAsset, permitted:() -> Bool) async -> (AVAsset?,Bool) {
        guard permitted() else {return (nil,false)}
        let (fast,cloud)=await localCurrentVideo(asset,timeout:8)
        guard permitted() else {return (nil,false)}
        if let fast {return (fast,false)}
        let (item,info)=await requestVideo(asset,network:false,original:false,timeout:8)
        guard permitted() else {return (nil,false)}
        if let item,await verifiedLocalRepresentation(item.asset),permitted() {return (item.asset,false)}
        guard permitted() else {return (nil,false)}
        let (full,fullCloud)=await localCurrentVideo(asset,timeout:10,highQuality:true)
        guard permitted() else {return (nil,false)}
        if let full {return (full,false)}
        return (nil,cloud || fullCloud || networkRequired(info))
    }

    /// Request only the original AVAsset with PhotoKit network access disabled.
    /// Do not play, export, decode, or read the resource into application storage.
    static func localOriginal(_ asset: PHAsset, seconds: Double) async throws -> (AVAsset?, OriginalAccess) {
        let gate = InspectionGate<(AVAsset?, OriginalAccess)>()
        return try await gate.wait(seconds: seconds) {
            let options = PHVideoRequestOptions()
            options.version = .original
            options.isNetworkAccessAllowed = false
            let manager = PHImageManager.default()
            let id = manager.requestAVAsset(forVideo: asset, options: options) { original, _, info in
                if let original {
                    // Reject streaming URLs and other representations whose locality is not established.
                    guard let url = (original as? AVURLAsset)?.url, url.isFileURL,
                          url.host == nil || url.host == "" || url.host == "localhost" else {
                        gate.finish(.success((nil, .unsupported))); return
                    }
                    gate.finish(.success((original, .originalItemResolved)))
                } else {
                    let error = info?[PHImageErrorKey] as? NSError
                    let network = (info?[PHImageResultIsInCloudKey] as? Bool == true) ||
                        (error?.domain == PHPhotosErrorDomain && error?.code == PHPhotosError.Code.networkAccessRequired.rawValue)
                    gate.finish(.success((nil, network ? .networkRequired : .unavailable)))
                }
            }
            return { manager.cancelImageRequest(id) }
        }
    }

    /// Exact original, network disabled. A nil value with networkRequired
    /// is the only reason a scoped transfer worker may request acquisition.
    public static func scopedLocalOriginal(_ asset:PHAsset,seconds:Double) async throws -> (AVURLAsset?,Bool) {
        let (value,access)=try await localOriginal(asset,seconds:seconds)
        return (access == .originalItemResolved ? value as? AVURLAsset:nil,access == .networkRequired)
    }

    /// A sole original video resource is a conservative signal that no edited
    /// full-size or adjustment resource must be preserved. Never substitute an
    /// original for an edited or ambiguous current representation.
    static func isSingleOriginalVideoResource(_ types:[PHAssetResourceType]) -> Bool {
        types.count == 1 && types[0] == .video
    }

    /// Local-only fallback for unadjusted videos whose current representation
    /// is unavailable. A resolved file URL is still validated by the exporter.
    @MainActor public static func localUnadjustedOriginalVideo(_ asset:PHAsset) async -> AVURLAsset? {
        guard asset.mediaType == .video,
              isSingleOriginalVideoResource(PHAssetResource.assetResources(for:asset).map(\.type)),
              let result=try? await scopedLocalOriginal(asset,seconds:8) else {return nil}
        return result.0
    }

    private static func advertisedH264Encoder() -> Bool? {
        #if os(macOS)
        var list: CFArray?
        guard VTCopyVideoEncoderList(nil, &list) == noErr, let entries = list as? [[String: Any]] else { return nil }
        return entries.contains { ($0[kVTVideoEncoderList_CodecType as String] as? NSNumber)?.uint32Value == kCMVideoCodecType_H264 }
        #else
        return nil
        #endif
    }

    /// Metadata only, bounded by a cancellable monotonic deadline. A resolved item is
    /// not proof of complete residency, stream integrity, or a working encoder.
    public static func inspectCapabilities(_ asset: PHAsset, revision: String, seconds: Double, technicalInterval:CapabilityJob.Interval?=nil) async throws -> CapabilityReport {
        guard asset.mediaType == .video, AssetDiscovery.revision(asset) == revision,
              seconds.isFinite, (2...30).contains(seconds) else { throw CapabilityError.invalidJob }
        let gate = InspectionGate<CapabilityReport>()
        do {
            return try await gate.wait(seconds: seconds) {
                let worker = Task {
                    do {
                        try Task.checkCancellation()
                        var report = CapabilityReport(revision: revision)
                        let (original, access) = try await localOriginal(asset, seconds: min(12, seconds))
                        report.access = access
                        try Task.checkCancellation()
                        if let original {
                            report = try await withTaskCancellationHandler(operation: {
                                var measured = report
                                if let duration = try? await original.load(.duration) {
                                    measured.durationUS = CapabilityReport.measured(duration.seconds, scale: 1_000_000, maximum: 86_400_000_000)
                                }
                                try Task.checkCancellation()
                                if let tracks = try? await original.loadTracks(withMediaType: .video), let video = tracks.first {
                                    if let natural = try? await video.load(.naturalSize), let transform = try? await video.load(.preferredTransform) {
                                        let size = CGRect(origin: .zero, size: natural).applying(transform).standardized.size
                                        measured.width = CapabilityReport.measured(Double(size.width), maximum: 32768)
                                        measured.height = CapabilityReport.measured(Double(size.height), maximum: 32768)
                                    }
                                    if let fps = try? await video.load(.nominalFrameRate) {
                                        measured.nominalFPSMilli = CapabilityReport.measured(Double(fps), scale: 1000, maximum: 1_000_000)
                                    }
                                }
                                if let interval=technicalInterval {measured.technical=try await technicalMetadata(original,interval:interval)}
                                try Task.checkCancellation()
                                if let tracks = try? await original.loadTracks(withMediaType: .audio), tracks.count <= 64 {
                                    measured.audioTracks = Int64(tracks.count)
                                }
                                try Task.checkCancellation()
                                return measured
                            }, onCancel: { original.cancelLoading() })
                        }
                        try Task.checkCancellation()
                        report.h264EncoderAdvertised = advertisedH264Encoder()
                        let values = try? FileManager.default.temporaryDirectory.resourceValues(forKeys: [.volumeAvailableCapacityKey])
                        if let capacity = values?.volumeAvailableCapacity, capacity >= 0 { report.temporaryFreeBytes = Int64(capacity) }
                        try Task.checkCancellation()
                        gate.finish(.success(report))
                    } catch { gate.finish(.failure(error)) }
                }
                return { worker.cancel() }
            }
        } catch CapabilityError.timedOut {
            return CapabilityReport(revision: revision, access: .timeout)
        }
    }

    /// Local bounded metadata and three frame descriptions, never frame bytes.
    static func technicalMetadata(_ original:AVAsset,interval:CapabilityJob.Interval) async throws -> [String:Any] {
        let tracks=try await original.loadTracks(withMediaType:.video)
        guard tracks.count==1,let video=tracks.first else {throw CapabilityError.invalidJob}
        let natural=try await video.load(.naturalSize),t=try await video.load(.preferredTransform)
        let formats=try await video.load(.formatDescriptions)
        guard formats.count==1,let format=formats.first,
              let w=CapabilityReport.measured(Double(natural.width),maximum:32768),
              let h=CapabilityReport.measured(Double(natural.height),maximum:32768) else {throw CapabilityError.invalidJob}
        let transform=[t.a,t.b,t.c,t.d,t.tx,t.ty].compactMap{CapabilityReport.measured(Double($0),scale:1e6,minimum:-32768000000,maximum:32768000000)}
        guard transform.count==6 else {throw CapabilityError.invalidJob}
        func color(_ key:CFString)->Any {
            if let s=CMFormatDescriptionGetExtension(format,extensionKey:key) as? String,s.count<=80 {return s}
            return NSNull()
        }
        let g=AVAssetImageGenerator(asset:original)
        g.appliesPreferredTrackTransform=true;g.maximumSize=CGSize(width:192,height:192)
        g.requestedTimeToleranceBefore=CMTime(value:33334,timescale:1000000)
        g.requestedTimeToleranceAfter=g.requestedTimeToleranceBefore
        let requests=[1,2,3].map{interval.start+(interval.end-interval.start)*Int64($0)/4}
        let frames=try await generatedFrames(g,at:requests.map{CMTime(value:$0,timescale:1000000)},timeout:8)
        var measured:[[String:Any]]=[]
        for (at,frame) in zip(requests,frames) {
            try Task.checkCancellation()
            guard let frame,let actual=CapabilityReport.measured(frame.actualTime.seconds,scale:1e6,minimum:0,maximum:86400000000) else {throw CapabilityError.invalidJob}
            let name=frame.image.colorSpace?.name.map{$0 as String}
            measured.append(["requested_us":at,"actual_us":actual,"width":frame.image.width,"height":frame.image.height,"color_space":name.map{$0 as Any} ?? NSNull()])
        }
        return ["codec_fourcc":Int64(CMFormatDescriptionGetMediaSubType(format)),"natural_width":w,"natural_height":h,"transform_ppm":transform,
            "primaries":color(kCMFormatDescriptionExtension_ColorPrimaries),"transfer":color(kCMFormatDescriptionExtension_TransferFunction),
            "matrix":color(kCMFormatDescriptionExtension_YCbCrMatrix),"frames":measured]
    }

    // Encoding executes on a worker, not the UI actor. Both macOS and iOS use ImageIO.
    public static func jpeg(_ image: CGImage, maxEdge: Int = 768) async throws -> Data {
        try await Task.detached(priority: .utility) {
            let ratio = min(1, Double(maxEdge) / Double(max(image.width, image.height)))
            let width = max(1, Int(Double(image.width)*ratio)), height = max(1, Int(Double(image.height)*ratio))
            guard let context = CGContext(data:nil,width:width,height:height,bitsPerComponent:8,bytesPerRow:0,
                space:CGColorSpaceCreateDeviceRGB(),bitmapInfo:CGImageAlphaInfo.noneSkipLast.rawValue) else {throw AccessError.encoding}
            context.draw(image,in:CGRect(x:0,y:0,width:width,height:height))
            guard let resized=context.makeImage() else {throw AccessError.encoding}
            let buffer=NSMutableData()
            guard let destination=CGImageDestinationCreateWithData(buffer,UTType.jpeg.identifier as CFString,1,nil) else {throw AccessError.encoding}
            CGImageDestinationAddImage(destination,resized,[kCGImageDestinationLossyCompressionQuality:0.75] as CFDictionary)
            guard CGImageDestinationFinalize(destination),buffer.length<=1_000_000 else {throw AccessError.encoding}
            return buffer as Data
        }.value
    }
    public static func generatedFrame(_ generator:AVAssetImageGenerator,at time:CMTime, timeout:Double=30) async throws -> (image:CGImage,actualTime:CMTime) {
        let result:Result<(CGImage,CMTime),Error> = await withCheckedContinuation { continuation in
            let state=CompletionGate(continuation)
            generator.generateCGImageAsynchronously(for:time) {image,actual,error in
                if let image {state.finish(.success((image,actual)),cancelRequest:false)}
                else {state.finish(.failure(error ?? AccessError.noFrame))}
            }
            state.setCancellation {generator.cancelAllCGImageGeneration()}
            DispatchQueue.global().asyncAfter(deadline:.now()+timeout) {state.finish(.failure(AccessError.timedOut))}
        }
        let value=try result.get();return (value.0,value.1)
    }
    public struct GeneratedSample {
        public let image: CGImage
        public let actualTime: CMTime
    }

    /// Submit all requested times to a single generator, preserve request
    /// ordering despite callbacks completing out of order, and retain valid
    /// samples when only part of the batch times out or fails.
    public static func generatedFrames(_ generator: AVAssetImageGenerator,
                                       at times: [CMTime], timeout: Double) async throws -> [GeneratedSample?] {
        guard !times.isEmpty, times.count <= 3, timeout.isFinite, timeout > 0 else {throw AccessError.noFrame}
        for i in times.indices {
            guard times[i].seconds.isFinite, times[i].seconds >= 0 else {throw AccessError.noFrame}
            if i>0 && CMTimeCompare(times[i-1],times[i])>=0 {throw AccessError.noFrame}
        }
        let gate=InspectionGate<[GeneratedSample?]>()
        let collector=FrameBatchCollector(times:times,gate:gate)
        return try await gate.wait(seconds:timeout+1) {
            generator.generateCGImagesAsynchronously(forTimes:times.map {NSValue(time:$0)}) {requested,image,actual,result,_ in
                let sample:GeneratedSample? = result == .succeeded ? image.map {GeneratedSample(image:$0,actualTime:actual)} : nil
                collector.receive(requested,sample)
            }
            DispatchQueue.global().asyncAfter(deadline:.now()+timeout) {collector.finish(abort:true)}
            return {generator.cancelAllCGImageGeneration()}
        }
    }

    public enum AccessError: Error {case encoding, timedOut, noFrame}

    // Resource-prefix probe does not export or aggregate the video. A successful prefix
    // is evidence of a readable resource, never proof of full original residency.
    public static func resourceAvailability(_ asset: PHAsset) async -> [String: Any] {
        guard let resource=PHAssetResource.assetResources(for:asset).first(where:{$0.type == .video}) else {
            return ["state":"unknown","reason":"No video resource"]
        }
        return await withCheckedContinuation { continuation in
            let state=CompletionGate(continuation)
            let manager=PHAssetResourceManager.default()
            let options=PHAssetResourceRequestOptions();options.isNetworkAccessAllowed=false
            let id=manager.requestData(for:resource,options:options,dataReceivedHandler:{ data in
                state.finish(["state":"readable_prefix","resource_type":resource.type.rawValue,
                              "delivered_chunk_bytes":data.count,"network_allowed":false,"full_original_residency":"unverified"])
            },completionHandler:{ error in
                if let error=error as NSError? {
                    let requiresNetwork = error.domain == PHPhotosErrorDomain && error.code == PHPhotosError.Code.networkAccessRequired.rawValue
                    state.finish(["state":requiresNetwork ? "network_required" : "unavailable_or_error","error_domain":error.domain,"error_code":error.code,"network_allowed":false])
                } else {state.finish(["state":"resource_read_completed","network_allowed":false])}
            })
            state.setCancellation {manager.cancelDataRequest(id)}
            DispatchQueue.global().asyncAfter(deadline:.now()+15) {state.finish(["state":"timeout","network_allowed":false])}
        }
    }

    /// One player, decoder output and Core Image context per acquisition.
    /// Avoid tearing down an iCloud stream and rebuilding its buffers per sample.
    @MainActor public final class SamplingPlaybackSession {
        private let item:AVPlayerItem
        private let output:AVPlayerItemVideoOutput
        private let player:AVPlayer
        private let context=CIContext(options:[.cacheIntermediates:false])
        private var closed=false
        public init(_ item:AVPlayerItem,network:Bool=false) {
            self.item=item
            output=AVPlayerItemVideoOutput(pixelBufferAttributes:[kCVPixelBufferPixelFormatTypeKey as String:kCVPixelFormatType_32BGRA])
            if network {
                item.preferredPeakBitRate=1_000_000
                item.preferredForwardBufferDuration=2
                item.canUseNetworkResourcesForLiveStreamingWhilePaused=false
            }
            item.add(output)
            player=AVPlayer(playerItem:item);player.isMuted=true
        }
        public func close() {
            guard !closed else {return};closed=true
            player.pause();item.cancelPendingSeeks();item.remove(output);player.replaceCurrentItem(with:nil)
        }
        public func frame(at seconds:Double,timeout:Double=20) async throws -> (CGImage,Double) {
            guard !closed else {throw AccessError.noFrame}
            try Task.checkCancellation()
            defer {player.pause();item.cancelPendingSeeks()}
            let time=CMTime(seconds:seconds,preferredTimescale:600)
            let tolerance=CMTime(seconds:0.15,preferredTimescale:600)
            player.seek(to:time,toleranceBefore:tolerance,toleranceAfter:tolerance,completionHandler:{_ in})
            player.play()
            let deadline=ContinuousClock.now.advanced(by:.seconds(timeout))
            while ContinuousClock.now<deadline {
                try Task.checkCancellation()
                let current=player.currentTime()
                if current.seconds.isFinite && abs(current.seconds-seconds)<1.0 && output.hasNewPixelBuffer(forItemTime:current) {
                    var actual=CMTime.zero
                    if let buffer=output.copyPixelBuffer(forItemTime:current,itemTimeForDisplay:&actual) {
                        let image=CIImage(cvPixelBuffer:buffer)
                        if actual.seconds.isFinite,abs(actual.seconds-seconds)<1.0,
                           let cg=context.createCGImage(image,from:image.extent) {return (cg,actual.seconds)}
                    }
                }
                try await Task.sleep(nanoseconds:100_000_000)
            }
            throw AccessError.timedOut
        }
    }

    @MainActor public static func playbackFrame(_ item:AVPlayerItem,at seconds:Double,timeout:Double=20) async throws -> (CGImage,Double) {
        let session=SamplingPlaybackSession(item)
        defer {session.close()}
        return try await session.frame(at:seconds,timeout:timeout)
    }

    public static func accessTelemetry(_ item: AVPlayerItem) -> [[String:Any]] {
        (item.accessLog()?.events ?? []).map { event in
            // Do not include URIs/server addresses: they may contain playback credentials.
            func known(_ value:Double) -> Any {value.isFinite && value >= 0 ? value as Any : NSNull()}
            return ["playback_bytes_transferred":known(Double(event.numberOfBytesTransferred)),"observed_bitrate":known(event.observedBitrate),
             "transfer_duration_seconds":known(event.transferDuration),"startup_seconds":known(event.startupTime),
             "dropped_video_frames":known(Double(event.numberOfDroppedVideoFrames))]
        }
    }
}
private final class CompletionGate<T>: @unchecked Sendable {
    private let lock=NSLock()
    private var continuation: CheckedContinuation<T,Never>?
    private var cancel: (() -> Void)?
    private var shouldCancel=false
    init(_ continuation: CheckedContinuation<T,Never>) {self.continuation=continuation}
    func setCancellation(_ action:@escaping ()->Void) {
        lock.lock();let done=continuation == nil && shouldCancel;cancel=action;lock.unlock()
        if done {action()}
    }
    func finish(_ result:T,cancelRequest:Bool=true) {
        lock.lock();let saved=continuation
        if saved != nil {shouldCancel=cancelRequest}
        continuation=nil;let action=cancel;lock.unlock()
        saved?.resume(returning:result)
        if saved != nil && cancelRequest {action?()}
    }
}

// Holds at most three bounded images. Completion releases its own copies
// immediately, including on timeout. Duplicate/late callbacks are ignored.
private final class FrameBatchCollector: @unchecked Sendable {
    private let lock=NSLock()
    private let times:[CMTime]
    private let gate:InspectionGate<[MediaAccess.GeneratedSample?]>
    private var values:[MediaAccess.GeneratedSample?]
    private var received=Set<Int>()
    private var finished=false
    init(times:[CMTime],gate:InspectionGate<[MediaAccess.GeneratedSample?]>) {
        self.times=times;self.gate=gate;values=Array(repeating:nil,count:times.count)
    }
    func receive(_ requested:CMTime,_ value:MediaAccess.GeneratedSample?) {
        lock.lock()
        guard !finished,let i=times.firstIndex(where:{CMTimeCompare($0,requested)==0}),received.insert(i).inserted else {lock.unlock();return}
        values[i]=value
        let complete=received.count==times.count
        lock.unlock()
        if complete {finish(abort:false)}
    }
    func finish(abort:Bool) {
        lock.lock()
        guard !finished else {lock.unlock();return}
        finished=true
        let result=values;values.removeAll()
        lock.unlock()
        gate.finish(.success(result),abort:abort)
    }
}
