// Compile-only public SDK probe. Never called, linked or used to enable execution.
import Photos

@available(macOS 27.0, iOS 27.0, *)
func checkMetadataMutation(_ asset: PHAsset) throws {
    let _: String? = asset.extendedMetadata.caption
    let _: [String] = asset.extendedMetadata.keywords
    try PHPhotoLibrary.shared().performChangesAndWait {
        let request = PHAssetChangeRequest(for: asset)
        request.caption = "compile-only"
        request.addKeyword("compile-only")
    }
}
