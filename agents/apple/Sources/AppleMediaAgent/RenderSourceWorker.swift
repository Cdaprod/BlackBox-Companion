import Foundation
import Photos
import AVFoundation
import CryptoKit
import Photos
import AppleMediaCore

/// Bounded current-quality processing copy under an exact render lease.
/// Never transcodes a preview or mutates the Photos library.
@MainActor enum RenderSourceWorker {
    private static var nextRecovery=ContinuousClock.now
    static func recoverManagedCopies(_ client:CompanionClient) async {
        guard ContinuousClock.now>=nextRecovery else {return}
        nextRecovery=ContinuousClock.now.advanced(by:.seconds(3600))
        guard let reply=try? await client.post("api/media/agent/acquisition/abandoned-native",timeout:5),
              let ids=reply["ids"] as? [String] else {return}
        for id in ids where ManagedAcquisition.removeRenderCopy(id) {
            _=try? await client.post("api/media/agent/acquisition/"+id+"/receipt",
                ["actual_bytes":0,"state":"cancelled"],timeout:5)
        }
    }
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
        if ["native_local","native_managed"].contains(job["mode"] as? String ?? "") {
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
              let assetID=job["asset_id"] as? String else {throw Failure.invalid}
        let jit=job["jit_source_transfer"] as? Bool == true
        if jit && job["acquisition"] != nil {throw Failure.invalid}
        // Only the new bridge may advertise the bounded JIT chunk contract.
        // Older bridges and non-JIT modes retain their existing wire behavior.
        let largeJITChunks=jit && job["chunk_max_bytes"] as? Int == 2*1024*1024
        let chunkMaximum=largeJITChunks ? 2*1024*1024 : 512*1024
        let binaryTransfer=jit && job["binary_source_transfer"] as? Bool == true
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
            // Retry only the idempotent authority query, never acquisition or receipts.
            for attempt in 0..<2 {
                try Task.checkCancellation()
                guard current() != nil else {throw Failure.inactive}
                do {
                    guard try await client.post(route+"/active",timeout:5)["active"] as? Bool == true
                    else {throw Failure.inactive}
                    try Task.checkCancellation()
                    guard current() != nil else {throw Failure.inactive}
                    return
                } catch let error as URLError where attempt==0 &&
                    [.timedOut,.networkConnectionLost].contains(error.code) {
                    try await Task.sleep(nanoseconds:100_000_000)
                }
            }
            throw Failure.inactive
        }
        // Retain the same bytes until the server confirms their exact end offset.
        // A lost response may mean the write committed; never blindly replay it.
        func uploadRecovering(_ offset:Int,_ bytes:Data) async throws -> Int {
            try await SourceChunkRecovery.upload(offset:offset,bytes:bytes,
                validate:{guard current() != nil else {throw Failure.inactive}},
                active:{try await active()},
                send:{try await client.uploadSourceChunk(route,offset:$0,data:$1)},
                query:{try await client.sourceOffset(route)})
        }
        try await active()
        guard let asset=current() else {throw Failure.unavailable}
        var grant=job["acquisition"] as? [String:Any]
        var sourceURL:URL?
        var localReference:AVURLAsset?
        defer {withExtendedLifetime(localReference){}}
        var maximum:Int=0
        if jit {
            guard let bound=job["max_bytes"] as? Int,(8*1024*1024...256*1024*1024).contains(bound),
                  let allowed=job["network_approved"] as? Bool,
                  !PHAssetResource.assetResources(for:asset).contains(where:{$0.type == .adjustmentData || $0.type == .fullSizeVideo})
            else {throw Failure.invalid}
            maximum=bound
            let (local,networkRequired)=try await MediaAccess.scopedLocalOriginal(asset,seconds:12)
            try await active()
            if let local {localReference=local;sourceURL=local.url}
            else {
                guard allowed,networkRequired else {throw Failure.unavailable}
                grant=try await client.post(route+"/managed",["asset_id":assetID,"revision":revision],timeout:10)
            }
        }
        var managed:ManagedAcquisition.Source?
        var acquisitionID:String?
        var size=0
        do {
            if sourceURL==nil {
                guard let grant,let id=grant["id"] as? String,hex(id,48),
                      let limit=grant["max_source_bytes"] as? Int,
                      (8*1024*1024...1024*1024*1024).contains(limit),
                      !jit || limit<=maximum,
                      grant["network_allowed"] as? Bool == true,
                      let unmetered=grant["unmetered_only"] as? Bool else {throw Failure.invalid}
                acquisitionID=id;maximum=limit
                let worker=Task {try await ManagedAcquisition.acquire(asset,maximumBytes:limit,unmeteredOnly:unmetered,renderLease:jit ? id:nil)}
                let watchdog=Task {
                    while !Task.isCancelled {
                        do {try await Task.sleep(nanoseconds:1_000_000_000);try await active()}
                        catch {if !Task.isCancelled {worker.cancel()};return}
                    }
                }
                defer {watchdog.cancel()}
                let source=try await withTaskCancellationHandler(operation:{try await worker.value},onCancel:{worker.cancel()})
                managed=source;sourceURL=source.url;size=source.bytes
                try await active()
                _=try await client.post("api/media/agent/acquisition/"+id+"/receipt",
                    ["actual_bytes":size,"state":"active"],timeout:5)
            }
            guard let url=sourceURL else {throw Failure.unavailable}
            if managed==nil {size=try url.resourceValues(forKeys:[.fileSizeKey]).fileSize ?? 0}
            guard size>0,size<=maximum else {throw Failure.invalid}
            let file=try FileHandle(forReadingFrom:url)
            defer {try? file.close()}
            var digest=SHA256(),offset=0
            if binaryTransfer {
                guard try await client.sourceOffset(route)==0 else {throw Failure.inactive}
            }
            while offset<size {
                if largeJITChunks {
                    // The authenticated chunk handler performs the same server
                    // lease, grant, plan and acquisition check before writing.
                    try Task.checkCancellation()
                    guard current() != nil else {throw Failure.inactive}
                } else {try await active()}
                guard let bytes=try file.read(upToCount:min(chunkMaximum,size-offset)),!bytes.isEmpty
                else {throw Failure.unavailable}
                let expected=offset+bytes.count
                if binaryTransfer {
                    let received=try await uploadRecovering(offset,bytes)
                    guard received==expected else {throw Failure.inactive}
                } else {
                    let reply=try await client.post(route+"/chunk",["offset":offset,"data":bytes.base64EncodedString()],timeout:15)
                    guard reply["offset"] as? Int == expected else {throw Failure.inactive}
                }
                digest.update(data:bytes)
                offset=expected
            }
            guard (try file.read(upToCount:1) ?? Data()).isEmpty else {throw Failure.invalid}
            try file.close()
            try await active()
            if let source=managed {
                if jit,let id=acquisitionID {
                    guard ManagedAcquisition.removeRenderCopy(id) else {throw Failure.cleanup}
                } else {
                    source.cleanup()
                    guard !FileManager.default.fileExists(atPath:source.url.deletingLastPathComponent().path)
                    else {throw Failure.cleanup}
                }
            }
            try await active()
            let hash=digest.finalize().map {String(format:"%02x",$0)}.joined()
            let result=try await client.post(route+"/complete",
                ["bytes":offset,"sha256":hash,"native_copy_removed":true],timeout:10)
            guard result["state"] as? String == "ready",result["bytes"] as? Int == offset
            else {throw Failure.inactive}
        } catch {
            if jit {
                // Preserve the initiating failure before a terminal
                // acquisition receipt invalidates execution authority.
                _=try? await client.post(
                    route+"/fail",
                    ["reason":failureCode(error)],timeout:5)
            }
            if jit,let id=acquisitionID {
                if ManagedAcquisition.removeRenderCopy(id) {
                    _=try? await client.post("api/media/agent/acquisition/"+id+"/receipt",
                        ["actual_bytes":size,"state":"failed"],timeout:5)
                }
            } else {managed?.cleanup()}
            throw error
        }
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
        var copies:[(ManagedAcquisition.Source,String)]=[]
        func cleanup(_ state:String) async {
            for (source,id) in copies {
                if ManagedAcquisition.removeRenderCopy(id) {
                    _=try? await client.post("api/media/agent/acquisition/"+id+"/receipt",
                        ["actual_bytes":source.bytes,"state":state],timeout:5)
                }
            }
            copies.removeAll()
        }
        let resolver: (@MainActor (PlaybackJob.Source,PHAsset) async throws -> AVURLAsset)?
        if raw["mode"] as? String == "native_managed" {
            resolver={source,photo in
                try await active()
                let reply=try await client.post(route+"/managed",
                    ["asset_id":source.assetID,"revision":source.revision],timeout:10)
                guard let id=reply["id"] as? String,hex(id,48),
                      let limit=reply["max_source_bytes"] as? Int,
                      (8*1024*1024...256*1024*1024).contains(limit),
                      let unmetered=reply["unmetered_only"] as? Bool,
                      reply["network_allowed"] as? Bool==true else {throw Failure.invalid}
                let worker=Task {try await ManagedAcquisition.acquire(photo,maximumBytes:limit,unmeteredOnly:unmetered,renderLease:id)}
                let watchdog=Task {
                    while !Task.isCancelled {
                        do {
                            try await Task.sleep(nanoseconds:1_000_000_000)
                            try await active()
                            guard try await client.post("api/media/agent/acquisition/"+id+"/active",timeout:5)["active"] as? Bool==true
                            else {throw Failure.inactive}
                        } catch {if !Task.isCancelled {worker.cancel()};return}
                    }
                }
                defer {watchdog.cancel()}
                let copy:ManagedAcquisition.Source
                do {
                    copy=try await withTaskCancellationHandler(operation:{try await worker.value},onCancel:{worker.cancel()})
                } catch {
                    if ManagedAcquisition.removeRenderCopy(id) {
                        _=try? await client.post("api/media/agent/acquisition/"+id+"/receipt",
                            ["actual_bytes":0,"state":"failed"],timeout:5)
                    }
                    throw error
                }
                copies.append((copy,id))
                try await active()
                _=try await client.post("api/media/agent/acquisition/"+id+"/receipt",
                    ["actual_bytes":copy.bytes,"state":"retained"],timeout:5)
                return AVURLAsset(url:copy.url)
            }
        } else {resolver=nil}
        do {
        let (receipt,hashes,fidelity)=try await CompositionEncoding.renderLocal(job,maximumBytes:maximum,authorize:active,managedOriginal:resolver,releaseManaged:{_,url in
            try await active()
            guard let index=copies.firstIndex(where:{$0.0.url==url}) else {throw Failure.invalid}
            let (copy,id)=copies[index]
            guard ManagedAcquisition.removeRenderCopy(id) else {throw Failure.cleanup}
            let receipt=try await client.post("api/media/agent/acquisition/"+id+"/receipt",
                ["actual_bytes":copy.bytes,"state":"completed"],timeout:5)
            guard receipt["recorded"] as? Bool==true else {throw Failure.cleanup}
            copies.remove(at:index)
            try await active()
        },consume:{url in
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
        for (_,id) in copies {
            guard ManagedAcquisition.removeRenderCopy(id) else {throw Failure.cleanup}
        }
        try await active()
        let result=try await client.post(route+"/complete",
            ["bytes":receipt.0,"sha256":receipt.1,"native_copy_removed":true,"source_hashes":hashes,"fidelity":fidelity],timeout:10)
        guard result["state"] as? String=="ready",result["bytes"] as? Int==receipt.0 else {throw Failure.inactive}
        await cleanup("completed")
        } catch {
            await cleanup("failed")
            throw error
        }
    }
}
