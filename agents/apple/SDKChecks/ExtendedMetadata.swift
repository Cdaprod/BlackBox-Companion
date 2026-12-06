// Compile-only probe. Never called or linked into the application.
import Photos

@available(macOS 27.0, iOS 27.0, *)
func checkExtendedMetadata(_ asset: PHAsset) {
    let metadata = asset.extendedMetadata
    let _: String? = metadata.originalFilename
    let _: String? = metadata.caption
    let _: [String] = metadata.keywords
}
