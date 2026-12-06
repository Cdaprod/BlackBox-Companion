import Foundation
import Photos

// Not instantiated by the application. The normal build never defines this flag.
// No environment variable, approval record, or remote request can activate it.
#if COMPANION_PHOTOS_METADATA_MUTATION
@available(macOS 27.0, iOS 27.0, *)
struct PhotoMetadataMutationProvider: MetadataMutationProvider {
    private func asset(_ identifier: String) throws -> PHAsset {
        let status = PHPhotoLibrary.authorizationStatus(for: .readWrite)
        guard status == .authorized || status == .limited,
              let value = AssetDiscovery.asset(localIdentifier: identifier),
              value.mediaType == .image || value.mediaType == .video else {
            throw MutationContractError.unsupported
        }
        return value
    }

    private func resolve(_ identifier: String) throws -> (PHAsset, MutationSnapshot) {
        let first = try asset(identifier)
        let revision = AssetDiscovery.revision(first)
        let metadata = first.extendedMetadata
        let caption = metadata.caption
        let words = metadata.keywords
        let normalizedCaption: String? = caption == "" ? nil : caption
        let second = try asset(identifier)
        guard MutationSnapshot.exact(revision, AssetDiscovery.revision(second)) else {
            throw MutationContractError.conflict
        }
        return (second, MutationSnapshot(revision:revision, caption:normalizedCaption, keywords:words))
    }

    func read(localIdentifier: String) throws -> MutationSnapshot {
        try resolve(localIdentifier).1
    }

    func apply(_ plan: MutationPlan, stillAllowed: @escaping () -> Bool) throws {
        // Future caller must own the existing worker reservation and run off main.
        // Callback must be thread-safe and nonblocking, with current authorization.
        guard !Thread.isMainThread, stillAllowed(),
              try read(localIdentifier:plan.localIdentifier).matches(plan.baseline) else {
            throw MutationContractError.conflict
        }
        // PhotoKit offers an atomic change batch, not a documented conditional CAS.
        // Recheck in the change block; an external writer can still race the commit.
        var requested = false
        try PHPhotoLibrary.shared().performChangesAndWait {
            guard stillAllowed(), let (current, snapshot) = try? resolve(plan.localIdentifier),
                  snapshot.matches(plan.baseline), stillAllowed() else { return }
            let request = PHAssetChangeRequest(for:current)
            if let caption = plan.captionAddition { request.caption = caption }
            for keyword in plan.keywordAdditions { request.addKeyword(keyword) }
            requested = true
        }
        guard requested else { throw MutationContractError.conflict }
    }
}
#endif
