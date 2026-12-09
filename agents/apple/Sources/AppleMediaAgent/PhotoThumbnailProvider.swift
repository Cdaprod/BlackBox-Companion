import AppKit
import Foundation
import Photos
import AppleMediaCore

/// Small source-backed posters, separate from temporal sampling and inference.
/// No network-backed Photos downloads, media exports, or persistent proxy files.
@MainActor final class PhotoThumbnailProvider {
    static let shared = PhotoThumbnailProvider()
    private let manager = PHCachingImageManager()
    private let target = CGSize(width: 768, height: 768)

    private func options() -> PHImageRequestOptions {
        let settings = PHImageRequestOptions()
        settings.isNetworkAccessAllowed = false
        settings.deliveryMode = .opportunistic
        settings.resizeMode = .exact
        return settings
    }

    func resolve(_ jobs: [[String:Any]]) async -> [[String:Any]] {
        guard jobs.count <= 8 else { return [] }
        let access = PHPhotoLibrary.authorizationStatus(for: .readWrite)
        guard access == .authorized || access == .limited else { return [] }
        let validated: [(key:String, assetID:String, revision:String, asset:PHAsset?)] = jobs.compactMap { job in
            guard let key=job["key"] as? String,
                  let assetID=job["asset_id"] as? String,
                  let local=job["local_identifier"] as? String,
                  let revision=job["revision"] as? String else {return nil}
            let asset = AssetDiscovery.asset(localIdentifier:local)
            return (key,assetID,revision,asset)
        }
        let live = validated.compactMap { item -> PHAsset? in
            guard let asset=item.asset, AssetDiscovery.revision(asset)==item.revision else {return nil}
            return asset
        }
        let config=options()
        manager.startCachingImages(for: live, targetSize:target, contentMode:.aspectFit, options:config)
        defer {
            manager.stopCachingImages(for: live, targetSize:target, contentMode:.aspectFit, options:config)
        }
        var returned: [[String:Any]] = []
        // Keep the native lane small even when two clients are browsing.
        for start in stride(from: 0, to: validated.count, by: 4) {
            let tasks = validated[start..<min(start+4,validated.count)].map { item in
                Task { @MainActor in
                    var result:[String:Any]=["key":item.key,"asset_id":item.assetID,"revision":item.revision]
                    if let asset=item.asset,AssetDiscovery.revision(asset)==item.revision,
                       let preview=await image(for:asset),
                       let current=AssetDiscovery.asset(localIdentifier:asset.localIdentifier),
                       AssetDiscovery.revision(current)==item.revision,
                       let cg=preview.cgImage(forProposedRect:nil,context:nil,hints:nil) {
                        let bitmap=NSBitmapImageRep(cgImage:cg)
                        if let jpeg=bitmap.representation(using:.jpeg,properties:[.compressionFactor:0.86]),
                           jpeg.count>=100 && jpeg.count<=500_000 {
                            result["jpeg"]=jpeg.base64EncodedString()
                        }
                    }
                    return result
                }
            }
            for task in tasks { returned.append(await task.value) }
        }
        return returned
    }

    @MainActor private final class ImageRequest {
        let continuation: CheckedContinuation<NSImage?, Never>
        var preview: NSImage?
        var request: PHImageRequestID?
        var timer: Task<Void,Never>?
        var completed = false
        init(_ continuation: CheckedContinuation<NSImage?, Never>) { self.continuation=continuation }
        func finish(_ image: NSImage?) {
            guard !completed else { return }
            completed=true
            timer?.cancel()
            continuation.resume(returning:image)
        }
    }

    private func image(for asset:PHAsset) async -> NSImage? {
        let primary = await requestImage(for: asset, size: target, settings: options(), timeout: 6)
        if let primary, let cg = primary.cgImage(forProposedRect:nil,context:nil,hints:nil),
           max(cg.width,cg.height) >= 320, min(cg.width,cg.height) >= 96 { return primary }
        guard !Task.isCancelled else { return nil }
        // A smaller locally cached representation may exist even when the
        // exact retina request needs an iCloud transfer. Never enable network.
        let fallback = PHImageRequestOptions()
        fallback.isNetworkAccessAllowed = false
        fallback.deliveryMode = .fastFormat
        fallback.resizeMode = .fast
        return await requestImage(for: asset, size: CGSize(width:320,height:320), settings:fallback, timeout:4)
    }

    private func requestImage(for asset:PHAsset, size:CGSize, settings:PHImageRequestOptions, timeout:UInt64) async -> NSImage? {
        await withCheckedContinuation { continuation in
            let state=ImageRequest(continuation)
            state.request=manager.requestImage(for:asset,targetSize:size,contentMode:.aspectFit,
                                               options:settings) { preview,info in
                Task { @MainActor in
                    guard !state.completed else {return}
                    if info?[PHImageCancelledKey] as? Bool == true ||
                       info?[PHImageErrorKey] != nil {
                        state.finish(state.preview)
                        return
                    }
                    if info?[PHImageResultIsDegradedKey] as? Bool == true {
                        if let preview {state.preview=preview}
                        return
                    }
                    state.finish(preview ?? state.preview)
                }
            }
            state.timer=Task { @MainActor in
                try? await Task.sleep(nanoseconds:timeout * 1_000_000_000)
                guard !Task.isCancelled,!state.completed else {return}
                if let request=state.request {manager.cancelImageRequest(request)}
                state.finish(state.preview)
            }
        }
    }
}
