import Foundation
import Photos
import AVFoundation
import CoreGraphics
import CoreImage
import ImageIO
import UniformTypeIdentifiers

public enum MediaAccess {
    public static func requestVideo(_ asset: PHAsset, network: Bool, original: Bool) async -> (AVPlayerItem?,[AnyHashable:Any]?) {
        await withCheckedContinuation { continuation in
            let state=CompletionGate(continuation)
            let options=PHVideoRequestOptions();options.isNetworkAccessAllowed=network
            options.version=original ? .original : .current
            if !original {options.deliveryMode = .fastFormat}
            let manager=PHImageManager.default()
            let id=manager.requestPlayerItem(forVideo:asset,options:options) {item,info in state.finish((item,info))}
            state.setCancellation {manager.cancelImageRequest(id)}
            DispatchQueue.global().asyncAfter(deadline:.now()+45) {
                state.finish((nil,[PHImageErrorKey:NSError(domain:"Companion.PhotosTimeout",code:1)]))
            }
        }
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
    public static func generatedFrame(_ generator:AVAssetImageGenerator,at time:CMTime) async throws -> (image:CGImage,actualTime:CMTime) {
        let result:Result<(CGImage,CMTime),Error> = await withCheckedContinuation { continuation in
            let state=CompletionGate(continuation)
            generator.generateCGImageAsynchronously(for:time) {image,actual,error in
                if let image {state.finish(.success((image,actual)))}
                else {state.finish(.failure(error ?? AccessError.noFrame))}
            }
            state.setCancellation {generator.cancelAllCGImageGeneration()}
            DispatchQueue.global().asyncAfter(deadline:.now()+30) {state.finish(.failure(AccessError.timedOut))}
        }
        let value=try result.get();return (value.0,value.1)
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

    @MainActor public static func playbackFrame(_ item: AVPlayerItem, at seconds: Double) async throws -> (CGImage, Double) {
        let output=AVPlayerItemVideoOutput(pixelBufferAttributes:[kCVPixelBufferPixelFormatTypeKey as String:kCVPixelFormatType_32BGRA])
        item.add(output)
        let player=AVPlayer(playerItem:item);player.isMuted=true
        defer {player.pause();item.remove(output);player.replaceCurrentItem(with:nil)}
        let time=CMTime(seconds:seconds,preferredTimescale:600)
        // Poll seek completion with a deadline rather than indefinitely waiting on a remote stream.
        player.seek(to:time,toleranceBefore:.zero,toleranceAfter:CMTime(seconds:0.15,preferredTimescale:600),completionHandler:{_ in})
        player.play()
        let context=CIContext(options:[.cacheIntermediates:false])
        for _ in 0..<200 {
            try Task.checkCancellation()
            let current=player.currentTime()
            if current.seconds.isFinite && abs(current.seconds-seconds)<1.0 && output.hasNewPixelBuffer(forItemTime:current) {
                var actual=CMTime.zero
                if let buffer=output.copyPixelBuffer(forItemTime:current,itemTimeForDisplay:&actual) {
                    let image=CIImage(cvPixelBuffer:buffer)
                    if let cg=context.createCGImage(image,from:image.extent) {return (cg,actual.seconds)}
                }
            }
            try await Task.sleep(nanoseconds:100_000_000)
        }
        throw AccessError.timedOut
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
    init(_ continuation: CheckedContinuation<T,Never>) {self.continuation=continuation}
    func setCancellation(_ action:@escaping ()->Void) {
        lock.lock();let done=continuation == nil;cancel=action;lock.unlock()
        if done {action()}
    }
    func finish(_ result:T) {
        lock.lock();let saved=continuation;continuation=nil;let action=cancel;lock.unlock()
        saved?.resume(returning:result)
        if saved != nil {action?()}
    }
}
