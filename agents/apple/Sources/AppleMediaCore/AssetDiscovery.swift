import Foundation
import Photos
import CoreLocation

/// Metadata-only snapshot access. Pages retain at most 100 PHAsset handles, never media bytes.
public enum AssetDiscovery {
    public static func snapshot() -> PHFetchResult<PHAsset> {
        let options=PHFetchOptions()
        options.predicate=NSPredicate(format:"mediaType == %d OR mediaType == %d",PHAssetMediaType.video.rawValue,PHAssetMediaType.image.rawValue)
        options.sortDescriptors=[NSSortDescriptor(key:"creationDate",ascending:false)]
        return PHAsset.fetchAssets(with:options)
    }
    public static func revision(_ asset:PHAsset) -> String {
        let prefix=asset.mediaType == .video ? "photos-observation-v1" : "photos-image-observation-v1"
        return "\(prefix):\(asset.modificationDate?.timeIntervalSince1970 ?? 0):\(asset.duration):\(asset.pixelWidth):\(asset.pixelHeight)"
    }
    public static func page(_ snapshot:PHFetchResult<PHAsset>,offset:Int, includeLocation:Bool = false) -> [[String:Any]] {
        guard offset>=0,offset<snapshot.count else {return []}
        let assets=(offset..<min(offset+100,snapshot.count)).map {snapshot.object(at:$0)}
        return records(assets,includeLocation:includeLocation)
    }
    public static func page(localIdentifiers:[String],includeLocation:Bool = false) -> [[String:Any]] {
        let fetched=PHAsset.fetchAssets(withLocalIdentifiers:localIdentifiers,options:nil)
        var found:[String:PHAsset]=[:]
        fetched.enumerateObjects {asset,_,_ in found[asset.localIdentifier]=asset}
        return records(localIdentifiers.compactMap {found[$0]},includeLocation:includeLocation)
    }
    private static func records(_ assets:[PHAsset],includeLocation:Bool) -> [[String:Any]] {
        let mapping=PHPhotoLibrary.shared().cloudIdentifierMappings(forLocalIdentifiers:assets.map(\.localIdentifier))
        return assets.compactMap {asset in
            guard asset.mediaType == .image || asset.mediaType == .video else {return nil}
            guard asset.pixelWidth>0,asset.pixelHeight>0,asset.pixelWidth<=32768,asset.pixelHeight<=32768,asset.duration.isFinite,asset.duration<=86400,
                  asset.mediaType == .image || asset.duration>0 else {return nil}
            var record:[String:Any]=["local_identifier":asset.localIdentifier,"revision":revision(asset),
                "media_type":asset.mediaType == .video ? "video" : "image",
                "filename":"\(asset.creationDate?.ISO8601Format() ?? "Photos") · \(PHAssetResource.assetResources(for:asset).first?.originalFilename ?? "media")",
                "duration":asset.mediaType == .video ? asset.duration : 0,"width":asset.pixelWidth,"height":asset.pixelHeight]
            if let creation = asset.creationDate {
                let milliseconds = (creation.timeIntervalSince1970 * 1000).rounded()
                if milliseconds.isFinite && milliseconds >= -62135596800000 && milliseconds <= 253402300799999 {
                    record["creation_date_ms"] = Int64(milliseconds)
                }
            }
            if includeLocation && asset.mediaType == .video {
                if let location=asset.location, CLLocationCoordinate2DIsValid(location.coordinate) {
                    let c=location.coordinate
                    // Do not transport original precision, altitude, or address.
                    var observation:[String:Any]=["state":"observed",
                        "latitude":(c.latitude*10000).rounded()/10000,
                        "longitude":(c.longitude*10000).rounded()/10000]
                    if location.horizontalAccuracy.isFinite && location.horizontalAccuracy>=0 && location.horizontalAccuracy<=100000 {
                        observation["accuracy_m"]=Int(ceil(location.horizontalAccuracy))
                    }
                    record["location_observation"]=observation
                } else {
                    record["location_observation"]=["state":"unavailable"]
                }
            }
            let screenshot=asset.mediaSubtypes.contains(.photoScreenshot)
            let recording=asset.mediaSubtypes.contains(.videoScreenRecording)
            record["capture_kind"]=screenshot ? "screenshot" : recording ? "screen_recording" : "unknown"
            record["classification_evidence"]=["provider":"apple_photos","media_subtypes_raw":asset.mediaSubtypes.rawValue,"photo_screenshot":screenshot,"video_screen_recording":recording]
            if let cloud=(try? mapping[asset.localIdentifier]?.get())?.stringValue {record["cloud_identifier"]=cloud}
            return record
        }
    }
    public static func asset(localIdentifier:String) -> PHAsset? {
        PHAsset.fetchAssets(withLocalIdentifiers:[localIdentifier],options:nil).firstObject
    }
}
