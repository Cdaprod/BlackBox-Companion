import Foundation
import Photos
import CoreGraphics
import CoreImage
#if canImport(AppKit)
import AppKit
#else
import UIKit
#endif

// The lock serializes access to the single-use continuation across callback/timeout queues.
private final class PhotoCompletion: @unchecked Sendable {
    private let lock=NSLock()
    private var continuation:CheckedContinuation<CGImage,Error>?
    init(_ continuation:CheckedContinuation<CGImage,Error>){self.continuation=continuation}
    func finish(_ result:Result<CGImage,Error>){
        lock.lock();let saved=continuation;continuation=nil;lock.unlock()
        saved?.resume(with:result)
    }
}

public enum PhotoSampling {
    /// Only a bounded locally available representation; never enables iCloud retrieval.
    public static func image(_ asset:PHAsset) async throws -> CGImage {
        try await withCheckedThrowingContinuation { continuation in
            let completion=PhotoCompletion(continuation)
            let options=PHImageRequestOptions()
            options.isNetworkAccessAllowed=false;options.deliveryMode = .fastFormat
            options.resizeMode = .fast;options.isSynchronous=false
            let manager=PHImageManager.default()
            let request=manager.requestImage(for:asset,targetSize:CGSize(width:768,height:768),contentMode:.aspectFit,options:options) { image,info in
                guard let image else {completion.finish(.failure(MediaAccess.AccessError.noFrame));return}
                #if canImport(AppKit)
                let original=image.cgImage(forProposedRect:nil,context:nil,hints:nil)
                #else
                let original=image.cgImage
                #endif
                guard let original else {completion.finish(.failure(MediaAccess.AccessError.noFrame));return}
                let scale=min(1,768.0/Double(max(original.width,original.height)))
                if scale==1 {completion.finish(.success(original));return}
                let bounded=CIImage(cgImage:original).transformed(by:CGAffineTransform(scaleX:scale,y:scale))
                if let output=CIContext().createCGImage(bounded,from:bounded.extent){completion.finish(.success(output))}
                else {completion.finish(.failure(MediaAccess.AccessError.noFrame))}
            }
            DispatchQueue.global().asyncAfter(deadline:.now()+20) {
                manager.cancelImageRequest(request)
                completion.finish(.failure(MediaAccess.AccessError.noFrame))
            }
        }
    }
}
