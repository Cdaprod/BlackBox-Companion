#if COMPANION_QOE_REFERENCE_PROBE
import Foundation
import Photos
import AVFoundation
import AppleMediaCore

// Only compiled into an explicitly staged benchmark build. Never requests
// Photos permission or network access and never copies source media.
@main struct QoEReferenceProbe {
    struct Candidate:Decodable {
        let key:String
        let local_id:String
        let revision:String
        let allow_current:Bool?
    }
    @MainActor static func main() async {
        let args=CommandLine.arguments
        guard args.count==3 else {exit(2)}
        let input=URL(fileURLWithPath:args[1]), output=URL(fileURLWithPath:args[2])
        guard input.deletingLastPathComponent()==output.deletingLastPathComponent(),
              let attrs=try? FileManager.default.attributesOfItem(atPath:input.deletingLastPathComponent().path),
              let mode=attrs[.posixPermissions] as? NSNumber, mode.intValue & 0o077 == 0,
              let data=try? Data(contentsOf:input), data.count<65536,
              let candidates=try? JSONDecoder().decode([Candidate].self,from:data),
              candidates.count<=12 else {exit(2)}
        let permission=PHPhotoLibrary.authorizationStatus(for:.readWrite)
        guard permission == .authorized || permission == .limited else {exit(3)}
        var results=[[String:String]]()
        for c in candidates {
            guard let asset=AssetDiscovery.asset(localIdentifier:c.local_id),
                  asset.mediaType == .video, AssetDiscovery.revision(asset)==c.revision,
                  asset.duration>=3 else {results.append(["key":c.key,"status":"stale"]);continue}
            do {
                let (original,cloud)=try await MediaAccess.scopedLocalOriginal(asset,seconds:8)
                var url=original?.url
                var reference="local_original"
                if url == nil && c.allow_current == true {
                    let (current,_)=await MediaAccess.localCurrentVideo(asset,timeout:8,highQuality:true)
                    url=(current as? AVURLAsset)?.url
                    reference="local_current"
                }
                guard let url, url.isFileURL,
                      url.host == nil || url.host == "" || url.host == "localhost" else {
                    results.append(["key":c.key,"status":cloud ? "network_required":"unavailable"]);continue
                }
                let size=(try FileManager.default.attributesOfItem(atPath:url.path)[.size] as? NSNumber)?.int64Value ?? 0
                guard size>0,size<=1_073_741_824,AssetDiscovery.revision(asset)==c.revision else {
                    results.append(["key":c.key,"status":"size_or_revision"]);continue
                }
                results.append(["key":c.key,"status":reference,"path":url.path,
                                "revision":c.revision,"bytes":String(size)])
            } catch {results.append(["key":c.key,"status":"unavailable"])}
        }
        guard let data=try? JSONSerialization.data(withJSONObject:results),
              (try? data.write(to:output,options:.atomic)) != nil else {exit(4)}
        try? FileManager.default.setAttributes([.posixPermissions:0o600],ofItemAtPath:output.path)
        exit(0)
    }
}
#endif
