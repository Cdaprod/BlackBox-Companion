import Foundation
import Photos
import AVFoundation
import CryptoKit
import Photos
import AppleMediaCore

/// Bounded current-quality processing copy under an exact render lease.
/// Never transcodes a preview or mutates the Photos library.
@MainActor enum RenderSourceWorker {
    private struct Outcome:Codable {
        let session:String
        let acquisition:String?
        let reason:String
        let phase:String
        let operation:String
        let status:Int?
        let elapsed_ms:Int
        let confirmed_bytes:Int
        let reconciliation:String
        let size:Int
        var measurement:String?=nil
        var observed_bytes:Int?=nil
        var receipt_state:String?=nil
    }
    private static var outcomeDirectory:URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/BlackBoxCompanion/RenderOutcomes",isDirectory:true)
    }
    private static func save(_ outcome:Outcome) throws {
        let fm=FileManager.default
        try fm.createDirectory(at:outcomeDirectory,withIntermediateDirectories:true,attributes:[.posixPermissions:0o700])
        let files=try fm.contentsOfDirectory(at:outcomeDirectory,includingPropertiesForKeys:nil)
        guard files.count<64 || fm.fileExists(atPath:outcomeDirectory.appendingPathComponent(outcome.session).path)
        else {throw Failure.cleanup}
        let path=outcomeDirectory.appendingPathComponent(outcome.session)
        try JSONEncoder().encode(outcome).write(to:path,options:.atomic)
        try fm.setAttributes([.posixPermissions:0o600],ofItemAtPath:path.path)
    }
    // Reporting is independent of cancelled execution tasks. No media is read.
    private static func report(_ outcome:Outcome, client:CompanionClient) async -> Bool {
        do {
            var body:[String:Any]=["reason":outcome.reason,"phase":outcome.phase,
                "operation":outcome.operation,"elapsed_ms":outcome.elapsed_ms,
                "confirmed_bytes":outcome.confirmed_bytes,"reconciliation":outcome.reconciliation]
            if let id=outcome.acquisition {body["acquisition_id"]=id}
            if let status=outcome.status {body["status"]=status}
            let reply=try await TerminalReceiptRecovery.send(operation:{
                try await client.post("api/media/agent/render-sources/"+outcome.session+"/fail",body,timeout:5)
            })
            if reply["state"] as? String == "ready" {return true}
            guard reply["state"] as? String == "failed" else {return false}
            if let id=outcome.acquisition {
                guard ManagedAcquisition.removeRenderCopy(id) else {return false}
                var receiptBody:[String:Any]=["actual_bytes":outcome.observed_bytes ?? outcome.size,"state":outcome.receipt_state ?? "failed"]
                if let kind=outcome.measurement {receiptBody["measurement"]=kind}
                let receipt=try await TerminalReceiptRecovery.send(operation:{
                    try await client.post("api/media/agent/acquisition/"+id+"/receipt",receiptBody,timeout:5)
                })
                guard receipt["recorded"] as? Bool == true else {return false}
            }
            return true
        } catch {
            fputs("render terminal report pending: "+failureCode(error).lowercased()+"\n",stderr)
            return false
        }
    }
    private static func drainOutcomes(_ client:CompanionClient) async {
        let fm=FileManager.default
        let files=(try? fm.contentsOfDirectory(at:outcomeDirectory,includingPropertiesForKeys:nil)) ?? []
        for path in files.prefix(4) {
            let key=path.lastPathComponent
            guard key.count==48,key.allSatisfy({"0123456789abcdef".contains($0)}),
                  let data=try? Data(contentsOf:path),let outcome=try? JSONDecoder().decode(Outcome.self,from:data),
                  outcome.session==key else {continue}
            if await report(outcome,client:client) {try? fm.removeItem(at:path)}
        }
    }
    private static var nextRecovery=ContinuousClock.now
    static func recoverManagedCopies(_ client:CompanionClient) async {
        await drainOutcomes(client)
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
        if let own=error as? Failure{return "worker_"+String(describing:own).lowercased()}
        if let network=error as? URLError {return "transport_"+String(abs(network.code.rawValue))}
        if let client=error as? CompanionClient.ClientError {
            switch client {
            case .response(let status):return "http_"+String(status)
            case .configuration:return "client_configuration"
            case .oversized:return "client_oversized"
            }
        }
        return CompositionEncoding.failureCode(error).lowercased()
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
        let acquisitionMeter=ManagedAcquisition.Meter()
        var size=0
        let began=ContinuousClock.now
        var phase="acquisition",operation="active",confirmed=0,reconciliation="not_started"
        do {
            if sourceURL==nil {
                guard let grant,let id=grant["id"] as? String,hex(id,48),
                      let limit=grant["max_source_bytes"] as? Int,
                      (8*1024*1024...1024*1024*1024).contains(limit),
                      !jit || limit<=maximum,
                      grant["network_allowed"] as? Bool == true,
                      let unmetered=grant["unmetered_only"] as? Bool else {throw Failure.invalid}
                acquisitionID=id;maximum=limit
                let worker=Task {try await ManagedAcquisition.acquire(asset,maximumBytes:limit,unmeteredOnly:unmetered,renderLease:jit ? id:nil,meter:acquisitionMeter)}
                let watchdog=Task {
                    while !Task.isCancelled {
                        do {try await Task.sleep(nanoseconds:1_000_000_000);try await active()}
                        catch {if !Task.isCancelled {worker.cancel()};return}
                    }
                }
                defer {watchdog.cancel()}
                let source=try await withTaskCancellationHandler(operation:{try await worker.value},onCancel:{worker.cancel()})
                managed=source;sourceURL=source.url;size=source.bytes
                phase="acquisition_receipt";operation="receipt"
                try await active()
                _=try await client.post("api/media/agent/acquisition/"+id+"/receipt",
                    ["actual_bytes":size,"state":"active"],timeout:5)
            }
            guard let url=sourceURL else {throw Failure.unavailable}
            if managed==nil {size=try url.resourceValues(forKeys:[.fileSizeKey]).fileSize ?? 0}
            guard size>0,size<=maximum else {throw Failure.invalid}
            phase="transfer";operation="chunk"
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
                confirmed=offset
            }
            phase="final_validation";operation="active"
            guard (try file.read(upToCount:1) ?? Data()).isEmpty else {throw Failure.invalid}
            try file.close()
            try await active()
            if let source=managed {
                phase="native_cleanup";operation="remove_copy"
                if jit,let id=acquisitionID {
                    guard ManagedAcquisition.removeRenderCopy(id) else {throw Failure.cleanup}
                } else {
                    source.cleanup()
                    guard !FileManager.default.fileExists(atPath:source.url.deletingLastPathComponent().path)
                    else {throw Failure.cleanup}
                }
            }
            phase="completion";operation="active"
            try await active()
            let hash=digest.finalize().map {String(format:"%02x",$0)}.joined()
            operation="complete";reconciliation="attempted"
            let result=try await TerminalReceiptRecovery.send(operation:{
                try await client.post(route+"/complete",
                    ["bytes":offset,"sha256":hash,"native_copy_removed":true],timeout:10)
            },retry:{reconciliation="retrying"})
            guard result["state"] as? String == "ready",result["bytes"] as? Int == offset
            else {throw Failure.inactive}
            reconciliation="confirmed"
        } catch {
            if jit {
                let elapsed=began.duration(to:.now).components
                let status:Int?
                if let e=error as? CompanionClient.ClientError,case .response(let code)=e {status=code}
                else {status=nil}
                var outcome=Outcome(session:key,acquisition:acquisitionID,reason:failureCode(error),
                    phase:phase,operation:operation,status:status,
                    elapsed_ms:min(3600000,max(0,Int(elapsed.seconds)*1000+Int(elapsed.attoseconds/1_000_000_000_000_000))),
                    confirmed_bytes:confirmed,reconciliation:reconciliation,size:size)
                if acquisitionID != nil && managed == nil {
                    let state=Task.isCancelled || ManagedAcquisition.wasCancelled(error) ? "cancelled":"failed"
                    outcome.receipt_state=state
                    let receipt=acquisitionMeter.receipt(state:state)
                    outcome.measurement=receipt["measurement"] as? String
                    outcome.observed_bytes=receipt["actual_bytes"] as? Int
                }
                do {try save(outcome)} catch {
                    fputs("render outcome persistence failed\n",stderr)
                }
                if let id=acquisitionID {_ = ManagedAcquisition.removeRenderCopy(id)}
                // An unstructured task can report after execution cancellation.
                let sent=await Task {await report(outcome,client:client)}.value
                if sent {try? FileManager.default.removeItem(at:outcomeDirectory.appendingPathComponent(key))}
                else {fputs("render outcome pending reconciliation\n",stderr)}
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
                let meter=ManagedAcquisition.Meter()
                let worker=Task {try await ManagedAcquisition.acquire(photo,maximumBytes:limit,unmeteredOnly:unmetered,renderLease:id,meter:meter)}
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
                            meter.receipt(state:Task.isCancelled || ManagedAcquisition.wasCancelled(error) ? "cancelled":"failed"),timeout:5)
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
