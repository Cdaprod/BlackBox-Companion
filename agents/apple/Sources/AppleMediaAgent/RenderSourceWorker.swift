import Foundation
import Photos
import AVFoundation
import CryptoKit
import AppleMediaCore

/// Bounded current-quality processing copy under an exact render lease.
/// Never transcodes a preview or mutates the Photos library.
@MainActor enum RenderSourceWorker {
    enum Failure: Error { case invalid, inactive, unavailable, cleanup }
    static func failureCode(_ error:Error)->String {
        if let own=error as? Failure{return "worker_"+String(describing:own)}
        if let client=error as? CompanionClient.ClientError {
            switch client {
            case .response(let status):return "http_"+String(status)
            case .configuration:return "client_configuration"
            case .oversized:return "client_oversized"
            }
        }
        return CompositionEncoding.failureCode(error)
    }
    static func process(_ job: [String:Any], client: CompanionClient,
                        permitted: @escaping @MainActor () -> Bool) async throws {
        func hex(_ value: Any?, _ count: Int) -> Bool {
            guard let s=value as? String, s.count==count else {return false}
            return s.allSatisfy { "0123456789abcdef".contains($0) }
        }
        if job["mode"] as? String == "native_local" {
            try await encodeLocal(job,client:client,permitted:permitted)
            return
        }
        guard let key=job["session_id"] as? String,hex(key,48),
              hex(job["execution_grant"],48),hex(job["job_id"],32),
              hex(job["composition_revision"],64),hex(job["plan_id"],64),
              hex(job["request_id"],64),hex(job["asset_id"],64),
              let local=job["local_identifier"] as? String,
              let revision=job["revision"] as? String,
              let intervals=job["intervals_us"] as? [[Int]],!intervals.isEmpty,
              intervals.allSatisfy({$0.count==2 && $0[0]>=0 && $0[1]>$0[0]}),
              let end=intervals.map({$0[1]}).max(),
              let grant=job["acquisition"] as? [String:Any],
              let acquisitionID=grant["id"] as? String,hex(acquisitionID,48),
              let maximum=grant["max_source_bytes"] as? Int,
              (8*1024*1024...1024*1024*1024).contains(maximum),
              grant["network_allowed"] as? Bool == true,
              let unmetered=grant["unmetered_only"] as? Bool else {throw Failure.invalid}
        let route="api/media/agent/render-sources/"+key
        func current() -> PHAsset? {
            let auth=PHPhotoLibrary.authorizationStatus(for:.readWrite)
            guard permitted(),auth == .authorized || auth == .limited,
                  let asset=AssetDiscovery.asset(localIdentifier:local),asset.mediaType == .video,
                  AssetDiscovery.revision(asset)==revision,asset.duration.isFinite,
                  Double(end)/1_000_000<=asset.duration+0.000001 else {return nil}
            return asset
        }
        func active() async throws {
            try Task.checkCancellation()
            guard current() != nil,
                  try await client.post(route+"/active",timeout:5)["active"] as? Bool == true
            else {throw Failure.inactive}
        }
        try await active()
        guard let asset=current() else {throw Failure.unavailable}
        let worker=Task {try await ManagedAcquisition.acquire(asset,maximumBytes:maximum,unmeteredOnly:unmetered)}
        let watchdog=Task {
            while !Task.isCancelled {
                do {try await Task.sleep(nanoseconds:1_000_000_000);try await active()}
                catch {if !Task.isCancelled {worker.cancel()};return}
            }
        }
        defer {watchdog.cancel()}
        let source=try await withTaskCancellationHandler(operation:{try await worker.value},onCancel:{worker.cancel()})
        defer {source.cleanup()}
        try await active()
        _=try await client.post("api/media/agent/acquisition/"+acquisitionID+"/receipt",
                                ["actual_bytes":source.bytes,"state":"active"],timeout:5)
        guard source.bytes>0,source.bytes<=maximum else {throw Failure.invalid}
        let file=try FileHandle(forReadingFrom:source.url)
        defer {try? file.close()}
        var digest=SHA256()
        var offset=0
        while offset<source.bytes {
            try await active()
            guard let bytes=try file.read(upToCount:min(512*1024,source.bytes-offset)),!bytes.isEmpty
            else {throw Failure.unavailable}
            digest.update(data:bytes)
            let reply=try await client.post(route+"/chunk",["offset":offset,"data":bytes.base64EncodedString()],timeout:15)
            offset+=bytes.count
            guard reply["offset"] as? Int == offset else {throw Failure.inactive}
        }
        guard (try file.read(upToCount:1) ?? Data()).isEmpty else {throw Failure.invalid}
        try file.close()
        try await active()
        source.cleanup()
        guard !FileManager.default.fileExists(atPath:source.url.deletingLastPathComponent().path)
        else {throw Failure.cleanup}
        try await active()
        let hash=digest.finalize().map {String(format:"%02x",$0)}.joined()
        let result=try await client.post(route+"/complete",
            ["bytes":offset,"sha256":hash,"native_copy_removed":true],timeout:10)
        guard result["state"] as? String == "ready",result["bytes"] as? Int == offset
        else {throw Failure.inactive}
    }

    private static func encodeLocal(_ raw:[String:Any],client:CompanionClient,
                                    permitted:@escaping @MainActor ()->Bool) async throws {
        func hex(_ value:Any?,_ length:Int)->Bool {
            guard let s=value as? String,s.count==length else {return false}
            return s.allSatisfy{"0123456789abcdef".contains($0)}
        }
        guard let key=raw["session_id"] as? String,hex(key,48),
              hex(raw["execution_grant"],48),hex(raw["request_id"],64),
              let manifest=(raw["render"] ?? raw["playback"]) as? [String:Any],
              let maximum=raw["max_bytes"] as? Int,(1024...64*1024*1024).contains(maximum)
        else {throw Failure.invalid}
        guard (raw["render"]==nil) != (raw["playback"]==nil) else {throw Failure.invalid}
        let job=try raw["render"] != nil ? PlaybackJob.parseRender(manifest):PlaybackJob.parse(manifest)
        guard (job.dialogueSegments != nil)==(raw["render"] != nil) else {throw Failure.invalid}
        guard job.sessionID==raw["job_id"] as? String,job.planID==raw["plan_id"] as? String,
              job.compositionRevision==raw["composition_revision"] as? String else {throw Failure.invalid}
        let route="api/media/agent/render-sources/"+key
        func active() async throws {
            // Only an idempotent authority query may retry on a transient
            // connection error. Never retry a denial or any media chunk.
            for attempt in 0..<2 {
                try Task.checkCancellation()
                guard permitted(),CompositionPlayback.currentSources(job) else {throw Failure.inactive}
                do {
                    guard try await client.post(route+"/active",timeout:5)["active"] as? Bool==true
                    else {throw Failure.inactive}
                    try Task.checkCancellation()
                    return
                } catch let error as URLError where attempt==0 &&
                    [.timedOut,.networkConnectionLost].contains(error.code) {
                    try await Task.sleep(nanoseconds:100_000_000)
                }
            }
            throw Failure.inactive
        }
        let (receipt,hashes,fidelity)=try await CompositionEncoding.renderLocal(job,maximumBytes:maximum,authorize:active,consume:{url in
            let size=try url.resourceValues(forKeys:[.fileSizeKey]).fileSize ?? 0
            guard size>0,size<=maximum else {throw Failure.invalid}
            let file=try FileHandle(forReadingFrom:url);defer {try? file.close()}
            var digest=SHA256(),offset=0
            while offset<size {
                try await active()
                guard let data=try file.read(upToCount:min(512*1024,size-offset)),!data.isEmpty
                else {throw Failure.unavailable}
                digest.update(data:data)
                let reply=try await client.post(route+"/chunk",["offset":offset,"data":data.base64EncodedString()],timeout:15)
                offset+=data.count
                guard reply["offset"] as? Int==offset else {throw Failure.inactive}
            }
            guard (try file.read(upToCount:1) ?? Data()).isEmpty else {throw Failure.invalid}
            return (offset,digest.finalize().map{String(format:"%02x",$0)}.joined())
        })
        try await active()
        let result=try await client.post(route+"/complete",
            ["bytes":receipt.0,"sha256":receipt.1,"native_copy_removed":true,"source_hashes":hashes,"fidelity":fidelity],timeout:10)
        guard result["state"] as? String=="ready",result["bytes"] as? Int==receipt.0 else {throw Failure.inactive}
    }
}
