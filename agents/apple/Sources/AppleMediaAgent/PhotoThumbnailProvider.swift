import AppKit
import Foundation
import Photos
import AppleMediaCore

/// Small source-backed posters, separate from temporal sampling and inference.
/// No network-backed Photos downloads, media exports, or persistent proxy files.
@MainActor final class PhotoThumbnailProvider {
    static let shared = PhotoThumbnailProvider()
    private let manager = PHCachingImageManager()
    private let target = CGSize(width: 320, height: 320)

    private func options() -> PHImageRequestOptions {
        let settings = PHImageRequestOptions()
        settings.isNetworkAccessAllowed = false
        settings.deliveryMode = .fastFormat
        settings.resizeMode = .fast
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
        for item in validated {
            var result:[String:Any]=["key":item.key,"asset_id":item.assetID,"revision":item.revision]
            if let asset=item.asset,AssetDiscovery.revision(asset)==item.revision,
               let preview=await image(for:asset),
               let current=AssetDiscovery.asset(localIdentifier:asset.localIdentifier),
               AssetDiscovery.revision(current)==item.revision,
               let cg=preview.cgImage(forProposedRect:nil,context:nil,hints:nil) {
                let bitmap=NSBitmapImageRep(cgImage:cg)
                if let jpeg=bitmap.representation(using:.jpeg,properties:[.compressionFactor:0.68]),
                   jpeg.count>=100 && jpeg.count<=200_000 {
                    result["jpeg"]=jpeg.base64EncodedString()
                }
            }
            returned.append(result)
        }
        return returned
    }

    private func image(for asset:PHAsset) async -> NSImage? {
        await withCheckedContinuation { continuation in
            var completed=false
            _=manager.requestImage(for:asset,targetSize:target,contentMode:.aspectFit,
                                   options:options()) { preview,info in
                Task { @MainActor in
                    guard !completed else {return}
                    completed=true
                    if info?[PHImageCancelledKey] as? Bool == true ||
                       info?[PHImageErrorKey] != nil {
                        continuation.resume(returning:nil)
                    } else {
                        continuation.resume(returning:preview)
                    }
                }
            }
        }
    }
}
