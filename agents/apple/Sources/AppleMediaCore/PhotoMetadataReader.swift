import Foundation
import Photos

/// Reads metadata from one explicitly assigned, authorized PHAsset. Never requests
/// image/video data, resource bytes, edits, or a broader asset fetch.
public enum PhotoMetadataReader {
    public struct Reading: Sendable {
        public let before: String, after: String
        public let fields: [MetadataField: MetadataObservation]
    }

    private static func authorizedAsset(_ job: MetadataJob) throws -> PHAsset {
        try Task.checkCancellation()
        let status = PHPhotoLibrary.authorizationStatus(for: .readWrite)
        guard status == .authorized || status == .limited,
              let asset = AssetDiscovery.asset(localIdentifier: job.localIdentifier),
              asset.mediaType == .image || asset.mediaType == .video,
              AssetDiscovery.revision(asset) == job.revision else { throw MetadataError.sourceChanged }
        try Task.checkCancellation()
        return asset
    }

    public static func currentRevision(_ job: MetadataJob) throws -> String {
        AssetDiscovery.revision(try authorizedAsset(job))
    }

    public static func read(_ job: MetadataJob, seconds: Double) throws -> Reading {
        guard seconds.isFinite, (2...15).contains(seconds) else { throw MetadataError.deadline }
        let deadline = ContinuousClock.now.advanced(by: .seconds(seconds))
        func checkpoint() throws {
            try Task.checkCancellation()
            guard ContinuousClock.now < deadline else { throw MetadataError.deadline }
        }
        try checkpoint()
        let asset = try authorizedAsset(job)
        let before = AssetDiscovery.revision(asset)
        var fields: [MetadataField: MetadataObservation] = [:]
        for field in job.fields {
            try checkpoint()
            switch field {
            case .creationDate: fields[field] = .date(asset.creationDate)
            case .modificationDate: fields[field] = .date(asset.modificationDate)
            case .favorite: fields[field] = .flag(asset.isFavorite)
            case .hidden: fields[field] = .flag(asset.isHidden)
            case .originalFilename, .caption, .keywords:
                fields[field] = .unsupported
            }
        }
        #if COMPANION_PHOTOS_EXTENDED_METADATA
        if #available(macOS 27.0, iOS 27.0, *) {
            let requested = job.fields.filter { $0 == .originalFilename || $0 == .caption || $0 == .keywords }
            if !requested.isEmpty {
                try checkpoint()
                let extended = asset.extendedMetadata
                for field in requested {
                    try checkpoint()
                    switch field {
                    case .originalFilename: fields[field] = .text(extended.originalFilename, for: field)
                    case .caption: fields[field] = .text(extended.caption, for: field)
                    case .keywords: fields[field] = .keywords(extended.keywords)
                    default: throw MetadataError.invalidJob
                    }
                }
            }
        }
        #endif
        try checkpoint()
        let after = try currentRevision(job)
        try checkpoint()
        return Reading(before: before, after: after, fields: fields)
    }
}
