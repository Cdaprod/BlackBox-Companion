import Foundation
import Photos
import AVFoundation
import AppleMediaCore

/// A user-opened, bounded preview derivative; cloud retrieval requires a scoped approval; no original-quality export grant.
@MainActor enum BrowserPreviewWorker {
    enum Failure: String, Error {
        case invalid, unavailable, inactive, export
        case sourceLocalityUnverified = "source_locality_unverified"
    }
    // Shared bounded export for interactive previews and already acquired indexing sources.
    private static func export(_ source:AVAsset,to output:URL,start:Double,end:Double,
                               profile:String?,maxBytes:Int,seconds:Int=60,
                               active:@escaping @MainActor () async throws -> Void) async throws {
        // Reduce intermediate transfer for compact proxies; the bridge enforces the final profile.
        let preset=(profile=="economy" || profile=="standard") ? AVAssetExportPreset640x480 : AVAssetExportPreset1280x720
        guard let exporter=AVAssetExportSession(asset:source,presetName:preset),
              exporter.supportedFileTypes.contains(.mp4) else {throw Failure.export}
        exporter.outputURL=output;exporter.outputFileType = .mp4
        exporter.timeRange=CMTimeRange(start:CMTime(seconds:start,preferredTimescale:600),
                                       end:CMTime(seconds:end,preferredTimescale:600))
        exporter.shouldOptimizeForNetworkUse=true
        exporter.fileLengthLimit=Int64(maxBytes)
        let watchdog=Task {
            for _ in 0..<max(1,seconds/2) {
                do {try await Task.sleep(nanoseconds:2_000_000_000);try await active()}
                catch {if !Task.isCancelled {exporter.cancelExport()};return}
            }
            if !Task.isCancelled {exporter.cancelExport()}
        }
        defer {watchdog.cancel()}
        await withTaskCancellationHandler(operation:{
            await withCheckedContinuation { (done:CheckedContinuation<Void,Never>) in
                exporter.exportAsynchronously {done.resume()}
            }
        },onCancel:{exporter.cancelExport()})
        watchdog.cancel()
        guard exporter.status == .completed else {throw Failure.export}
    }

    static func cacheIndexedVideo(source:AVAsset,duration:Double,key:String,acquisitionID:String,
                                  client:CompanionClient,current:@escaping @MainActor () -> Bool) async {
        guard duration.isFinite,duration>0,!Task.isCancelled,
              (try? await client.post("api/media/agent/jobs/"+key+"/preview-offer",timeout:3))?["needed"] as? Bool == true else {return}
        func active() async throws {
            try Task.checkCancellation()
            guard current(),
                  (try await client.post("api/media/agent/acquisition/"+acquisitionID+"/active",timeout:3))["active"] as? Bool == true
            else {throw Failure.inactive}
        }
        do {
            try await active()
            let dir=FileManager.default.temporaryDirectory.appendingPathComponent("CompanionIndexedProxy-"+UUID().uuidString,isDirectory:true)
            try FileManager.default.createDirectory(at:dir,withIntermediateDirectories:false,attributes:[.posixPermissions:0o700])
            defer {try? FileManager.default.removeItem(at:dir)}
            let output=dir.appendingPathComponent("preview.mp4")
            // Bound background work even when the authorized source is longer.
            try await export(source,to:output,start:0,end:min(duration,20),profile:"standard",maxBytes:3_000_000,seconds:16,active:active)
            try await active()
            let size=try output.resourceValues(forKeys:[.fileSizeKey]).fileSize ?? 0
            guard size>24,size<=3_000_000 else {return}
            let data=try Data(contentsOf:output)
            _=try await client.post("api/media/agent/jobs/"+key+"/preview-cache",["data":data.base64EncodedString()],timeout:15)
        } catch {
            // Optional preparation must never fail the indexing job.
        }
    }
    // Full-duration derivatives are created only for an explicitly nominated pilot.
    // The same exporter is used for indexed sources and network-disabled local pilots.
    static func durable(source:AVAsset,duration:Double,token:String,client:CompanionClient,
                        seconds:Int=600,current:@escaping @MainActor () -> Bool) async throws {
        guard token.count==48,token.allSatisfy({"0123456789abcdef".contains($0)}),
              duration.isFinite,duration>0 else {throw Failure.invalid}
        let route="api/media/agent/durable/"+token
        func active() async throws {
            try Task.checkCancellation()
            guard current(),(try await client.post(route+"/active",timeout:5))["active"] as? Bool == true
            else {throw Failure.inactive}
        }
        var temporary:URL?
        func cleanup()->Bool {
            guard let temporary else {return true}
            do {try FileManager.default.removeItem(at:temporary);return true}
            catch {return !FileManager.default.fileExists(atPath:temporary.path)}
        }
        do {
            try await active()
            _=try await client.post(route+"/prepare",timeout:8)
            let dir=FileManager.default.temporaryDirectory.appendingPathComponent("CompanionDurable-"+token,isDirectory:true)
            try FileManager.default.createDirectory(at:dir,withIntermediateDirectories:false,attributes:[.posixPermissions:0o700])
            temporary=dir
            let output=dir.appendingPathComponent("proxy.mp4")
            let limit=256*1024*1024
            try await export(source,to:output,start:0,end:duration,profile:"standard",maxBytes:limit,seconds:seconds,active:active)
            try await active()
            let size=try output.resourceValues(forKeys:[.fileSizeKey]).fileSize ?? 0
            guard size>24,size<=limit else {throw Failure.export}
            let reply=try await client.post(route+"/start",["size":size],timeout:8)
            if reply["complete"] as? Bool == true {
                if cleanup() {_=try? await client.post(route+"/release",timeout:5)}
                return
            }
            guard reply["offset"] as? Int == 0 else {throw Failure.inactive}
            let file=try FileHandle(forReadingFrom:output);defer {try? file.close()}
            var offset=0
            while offset<size {
                try await active()
                guard let data=try file.read(upToCount:min(2*1024*1024,size-offset)),!data.isEmpty else {throw Failure.export}
                let received=try await client.uploadSourceChunk(route,offset:offset,data:data)
                offset+=data.count
                guard received==offset else {throw Failure.inactive}
            }
            try await active()
            _=try await client.post(route+"/finish",timeout:120)
            if cleanup() {_=try? await client.post(route+"/release",timeout:5)}
        } catch {
            let cleaned=cleanup()
            _=try? await client.post(route+"/abort",timeout:5)
            if cleaned {_=try? await client.post(route+"/release",timeout:5)}
            throw error
        }
    }

    static func cleanupDurable(client:CompanionClient) async {
        guard let reply=try? await client.post("api/media/agent/durable/cleanup",timeout:5),
              let tokens=reply["tokens"] as? [String] else {return}
        for token in tokens where token.count==48 && token.allSatisfy({"0123456789abcdef".contains($0)}) {
            let dir=FileManager.default.temporaryDirectory.appendingPathComponent("CompanionDurable-"+token,isDirectory:true)
            do {
                if FileManager.default.fileExists(atPath:dir.path) {
                    let values=try dir.resourceValues(forKeys:[.isDirectoryKey,.isSymbolicLinkKey])
                    guard values.isDirectory==true,values.isSymbolicLink != true,
                          try FileManager.default.contentsOfDirectory(atPath:dir.path).allSatisfy({$0=="proxy.mp4"})
                    else {continue}
                    try FileManager.default.removeItem(at:dir)
                }
                _=try? await client.post("api/media/agent/durable/"+token+"/release",timeout:5)
            } catch {continue}
        }
    }

    private static var originalRoot:URL {
        FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/BlackBoxCompanion/MaterializationSources",isDirectory:true)
    }
    private static func originalDirectory(_ token:String) throws -> URL {
        guard token.count==48,token.allSatisfy({"0123456789abcdef".contains($0)}) else {throw Failure.invalid}
        return originalRoot.appendingPathComponent(token,isDirectory:true)
    }
    private static func saveOriginal(_ source:URL,token:String) throws -> URL {
        let fm=FileManager.default,dir=try originalDirectory(token)
        try fm.createDirectory(at:originalRoot,withIntermediateDirectories:true,attributes:[.posixPermissions:0o700])
        let rootValues=try originalRoot.resourceValues(forKeys:[.isSymbolicLinkKey])
        guard rootValues.isSymbolicLink != true else {throw Failure.inactive}
        try fm.createDirectory(at:dir,withIntermediateDirectories:true,attributes:[.posixPermissions:0o700])
        guard (try dir.resourceValues(forKeys:[.isSymbolicLinkKey])).isSymbolicLink != true else {throw Failure.inactive}
        let dest=dir.appendingPathComponent("source.mov"),partial=dir.appendingPathComponent("copy.partial")
        let size=try source.resourceValues(forKeys:[.fileSizeKey]).fileSize ?? 0
        if fm.fileExists(atPath:dest.path) {
            let values=try dest.resourceValues(forKeys:[.fileSizeKey,.isSymbolicLinkKey])
            guard values.isSymbolicLink != true,values.fileSize==size else {throw Failure.inactive}
            return dest
        }
        let dirs=try fm.contentsOfDirectory(at:originalRoot,includingPropertiesForKeys:[.isSymbolicLinkKey])
        var retained:Int64=0
        for entry in dirs where entry != dir {
            guard (try entry.resourceValues(forKeys:[.isSymbolicLinkKey])).isSymbolicLink != true else {throw Failure.inactive}
            for file in try fm.contentsOfDirectory(at:entry,includingPropertiesForKeys:[.fileSizeKey,.isSymbolicLinkKey]) {
                let values=try file.resourceValues(forKeys:[.fileSizeKey,.isSymbolicLinkKey])
                guard values.isSymbolicLink != true else {throw Failure.inactive}
                retained+=Int64(values.fileSize ?? 0)
            }
        }
        guard retained+Int64(size)<=2*1024*1024*1024 else {throw Failure.export}
        let free=try dir.resourceValues(forKeys:[.volumeAvailableCapacityForImportantUsageKey]).volumeAvailableCapacityForImportantUsage ?? 0
        guard size>0,size<=1024*1024*1024,free>Int64(size)+512*1024*1024 else {throw Failure.export}
        if fm.fileExists(atPath:partial.path) {try fm.removeItem(at:partial)}
        try fm.copyItem(at:source,to:partial)
        try fm.setAttributes([.posixPermissions:0o600],ofItemAtPath:partial.path)
        guard (try partial.resourceValues(forKeys:[.fileSizeKey])).fileSize==size else {throw Failure.export}
        try fm.moveItem(at:partial,to:dest)
        return dest
    }
    static func releaseOriginal(_ token:String) {
        guard let dir=try? originalDirectory(token),
              (try? dir.resourceValues(forKeys:[.isSymbolicLinkKey])).map({$0.isSymbolicLink != true})==true,
              let names=try? FileManager.default.contentsOfDirectory(atPath:dir.path),
              names.allSatisfy({$0=="source.mov" || $0=="copy.partial"}) else {return}
        try? FileManager.default.removeItem(at:dir)
    }
    // Stage an already authorized source before its temporary copy is released.
    // The bridge resumes desktop publication independently after staging.
    static func stageOriginal(_ url:URL,token:String,client:CompanionClient,
                              current:@escaping @MainActor () -> Bool) async throws -> Bool {
        guard current() else {throw Failure.inactive}
        let saved=try saveOriginal(url,token:token)
        let size=try saved.resourceValues(forKeys:[.fileSizeKey]).fileSize ?? 0
        guard size>0,size<=1024*1024*1024 else {throw Failure.export}
        let route="api/media/agent/durable/"+token+"/original"
        let start=try await client.post(route+"/start",["size":size],timeout:8)
        if start["complete"] as? Bool == true {return false}
        guard var offset=start["offset"] as? Int,offset>=0,offset<=size else {throw Failure.inactive}
        let file=try FileHandle(forReadingFrom:saved);defer {try? file.close()}
        try file.seek(toOffset:UInt64(offset))
        while offset<size {
            guard current() else {throw Failure.inactive}
            guard let data=try file.read(upToCount:min(2*1024*1024,size-offset)),!data.isEmpty else {throw Failure.export}
            let next=try await client.uploadSourceChunk(route,offset:offset,data:data)
            offset+=data.count
            guard next==offset else {throw Failure.inactive}
        }
        let done=try await client.post(route+"/finish",timeout:120)
        guard done["staged"] as? Bool == true else {throw Failure.inactive}
        return done["playback_ready"] as? Bool == true
    }

    static func recoverOriginals(client:CompanionClient,permitted:@escaping @MainActor () -> Bool) async {
        guard permitted(),let names=try? FileManager.default.contentsOfDirectory(atPath:originalRoot.path) else {return}
        for token in names where token.count==48 && token.allSatisfy({"0123456789abcdef".contains($0)}) {
            guard permitted(),let dir=try? originalDirectory(token) else {return}
            let url=dir.appendingPathComponent("source.mov")
            guard FileManager.default.fileExists(atPath:url.path) else {continue}
            do {
                let route="api/media/agent/durable/"+token+"/original"
                let reply=try await client.post(route+"/resume",timeout:8)
                if reply["state"] as? String == "complete" {releaseOriginal(token);continue}
                guard reply["state"] as? String == "resume",let duration=reply["duration"] as? Double else {continue}
                let ready=try await stageOriginal(url,token:token,client:client,current:permitted)
                if !ready {try await durable(source:AVURLAsset(url:url),duration:duration,token:token,client:client,current:permitted)}
                releaseOriginal(token)
            } catch {continue} // Preserve the source for a later authorized retry.
        }
    }

    static func durablePilot(_ job:[String:Any],client:CompanionClient,
                             permitted:@escaping @MainActor () -> Bool) async {
        guard let token=job["token"] as? String,token.count==48,
              token.allSatisfy({"0123456789abcdef".contains($0)}),
              let local=job["local_identifier"] as? String,let revision=job["revision"] as? String,
              let duration=job["duration"] as? Double,let networkAllowed=job["network_allowed"] as? Bool else {return}
        func current()->Bool {
            guard permitted(),let asset=AssetDiscovery.asset(localIdentifier:local) else {return false}
            return asset.mediaType == .video && AssetDiscovery.revision(asset)==revision
        }
        let originalRoute="api/media/agent/durable/"+token+"/original/needed"
        guard let originalReply=try? await client.post(originalRoute,timeout:5),
              let retainOriginal=originalReply["required"] as? Bool else {return}
        if networkAllowed {
            guard let grant=job["acquisition"] as? [String:Any],
                  grant["purpose"] as? String == "background_materialization",
                  let lease=grant["id"] as? String,lease.count==48,
                  lease.allSatisfy({"0123456789abcdef".contains($0)}),
                  let maximum=grant["max_source_bytes"] as? Int,
                  let expected=grant["expected_source_bytes"] as? Int,
                  ((grant["unknown_size"] as? Bool == true && expected==0 && maximum==512*1024*1024) ||
                   (grant["unknown_size"] as? Bool != true && expected>0 && expected<=maximum)),
                  let unmetered=grant["unmetered_only"] as? Bool else {return}
            let route="api/media/agent/acquisition/"+lease
            var sourceBytes=0
            let meter=ManagedAcquisition.Meter()
            do {
                guard current(),let asset=AssetDiscovery.asset(localIdentifier:local),
                      (try await client.post(route+"/active",timeout:5))["active"] as? Bool == true
                else {throw Failure.inactive}
                // Recheck with PhotoKit network access disabled. A stale cloud
                // observation must not cause an avoidable original download.
                let (candidate,_)=await MediaAccess.localVideoRepresentation(asset)
                var localSource=candidate
                if localSource == nil, current() {
                    localSource=await MediaAccess.localUnadjustedOriginalVideo(asset)
                }
                if let localSource {
                    _=try await client.post("api/media/agent/durable/"+token+"/local-probe",["local":true],timeout:5)
                    if retainOriginal {
                        let source=try await ManagedAcquisition.acquire(asset,maximumBytes:1024*1024*1024,
                            unmeteredOnly:false,renderLease:token,networkAllowed:false,originalResource:true)
                        defer {_ = ManagedAcquisition.removeRenderCopy(token)}
                        let ready=try await stageOriginal(source.url,token:token,client:client,current:current)
                        if !ready {try await durable(source:AVURLAsset(url:source.url),duration:duration,token:token,client:client,current:current)}
                        releaseOriginal(token)
                    } else {
                        try await durable(source:localSource,duration:duration,token:token,client:client,current:current)
                    }
                    return
                }
                let (_,requiresNetwork)=try await MediaAccess.scopedLocalOriginal(asset,seconds:8)
                guard current() else {throw Failure.inactive}
                if !requiresNetwork {
                    _=try await client.post("api/media/agent/durable/"+token+"/local-probe",["local":false],timeout:5)
                    return
                }
                let start=try await client.post("api/media/agent/durable/"+token+"/cloud-start",timeout:15)
                guard start["started"] as? Bool == true else {return}
                let worker=Task {
                    try await ManagedAcquisition.acquire(asset,maximumBytes:maximum,
                        unmeteredOnly:unmetered,renderLease:lease,meter:meter,stopAtLimit:expected==0,
                        originalResource:retainOriginal)
                }
                let watchdog=Task {
                    while !Task.isCancelled {
                        try? await Task.sleep(nanoseconds:1_000_000_000)
                        if Task.isCancelled {return}
                        let reply=try? await client.post(route+"/active",timeout:3)
                        if reply?["active"] as? Bool != true {worker.cancel();return}
                    }
                }
                let source:ManagedAcquisition.Source
                do {
                    source=try await withTaskCancellationHandler(operation:{try await worker.value},onCancel:{worker.cancel()})
                } catch {watchdog.cancel();throw error}
                watchdog.cancel()
                sourceBytes=source.bytes
                guard (expected==0 ? sourceBytes>0 && sourceBytes<maximum : sourceBytes==expected),current() else {throw Failure.inactive}
                var sourceReceipt:[String:Any]=["actual_bytes":sourceBytes,"state":"retained"]
                if expected==0 {sourceReceipt["pilot_observation"]=meter.observation(outcome:"acquired")}
                let receipt=try await client.post(route+"/receipt",sourceReceipt,timeout:5)
                guard receipt["recorded"] as? Bool == true else {throw Failure.inactive}
                let ready=retainOriginal ? try await stageOriginal(source.url,token:token,client:client,current:current) : false
                if !ready {
                    try await durable(source:AVURLAsset(url:source.url),duration:duration,
                                      token:token,client:client,current:current)
                }
                if retainOriginal {releaseOriginal(token)}
                guard ManagedAcquisition.removeRenderCopy(lease) else {throw Failure.inactive}
                _=try await client.post(route+"/receipt",["actual_bytes":sourceBytes,"state":"completed"],timeout:5)
            } catch {
                // Unknown transfers retain the full reservation. Never acknowledge
                // cleanup until the exact private staging directory is removed.
                if ManagedAcquisition.removeRenderCopy(lease) {
                    var receipt = expected==0 ? meter.observedReceipt(state:"failed") :
                        ["actual_bytes":sourceBytes,"state":"failed","measurement":"unknown"] as [String:Any]
                    if expected==0 {receipt["pilot_observation"]=meter.observation(outcome:ManagedAcquisition.pilotOutcome(error))}
                    _=try? await client.post(route+"/receipt",receipt,timeout:5)
                }
                _=try? await client.post("api/media/agent/durable/"+token+"/abort",timeout:5)
            }
            return
        }
        do {
            guard current(),let asset=AssetDiscovery.asset(localIdentifier:local) else {throw Failure.inactive}
            var (source,cloud)=await MediaAccess.localVideoRepresentation(asset)
            if source == nil, current() {
                source=await MediaAccess.localUnadjustedOriginalVideo(asset)
            }
            guard current() else {throw Failure.inactive}
            guard let source else {
                if cloud {
                    _=try await client.post("api/media/agent/durable/"+token+"/abort",["reason":"cloud_only"],timeout:5)
                    return
                }
                throw Failure.sourceLocalityUnverified
            }
            if retainOriginal {
                let original=try await ManagedAcquisition.acquire(asset,maximumBytes:1024*1024*1024,
                    unmeteredOnly:false,renderLease:token,networkAllowed:false,originalResource:true)
                defer {_ = ManagedAcquisition.removeRenderCopy(token)}
                let ready=try await stageOriginal(original.url,token:token,client:client,current:current)
                if !ready {try await durable(source:AVURLAsset(url:original.url),duration:duration,token:token,client:client,current:current)}
                releaseOriginal(token)
            } else {
                try await durable(source:source,duration:duration,token:token,client:client,current:current)
            }
        } catch {
            _=try? await client.post("api/media/agent/durable/"+token+"/abort",timeout:5)
        }
    }

    static func process(_ job:[String:Any], client:CompanionClient) async throws {
        if job["probe_only"] as? Bool == true {
            guard let key=job["session_id"] as? String,key.count==48,
                  key.allSatisfy({ "0123456789abcdef".contains($0) }),
                  let local=job["local_identifier"] as? String,
                  let revision=job["revision"] as? String,
                  let asset=AssetDiscovery.asset(localIdentifier:local),asset.mediaType == .video,
                  AssetDiscovery.revision(asset)==revision else {return}
            // A current local representation is evidence of fast access, not original residency.
            // PhotoKit network access stays disabled for this check.
            let (source,cloud)=await MediaAccess.localVideoRepresentation(asset)
            let state=source != nil ? "local" : cloud ? "cloud" : "unknown"
            _=try? await client.post("api/media/agent/browser-previews/"+key+"/availability",["state":state],timeout:5)
            return
        }
        guard let key=job["session_id"] as? String, key.count==48,
              key.allSatisfy({ "0123456789abcdef".contains($0) }),
              let local=job["local_identifier"] as? String,
              let revision=job["revision"] as? String,
              let start=job["start"] as? Double, let end=job["end"] as? Double,
              start.isFinite,end.isFinite,start>=0,end>start,end-start<=30.001,
              let maxBytes=(job["preview_limit"] as? Int) ?? (job["max_bytes"] as? Int),[8*1024*1024,24*1024*1024].contains(maxBytes),
              let networkAllowed=job["network_allowed"] as? Bool else {throw Failure.invalid}
        let route="api/media/agent/browser-previews/"+key
        let clock=ProcessInfo.processInfo
        func elapsed(_ start:Double)->Double {max(0,(clock.systemUptime-start)*1000)}
        func report(_ phase:String,bytes:Int=0,size:Int=0,timings:[String:Double]=[:]) async {
            let body:[String:Any]=["phase":phase,"source_bytes":bytes,"preview_size":size,"timings_ms":timings]
            _=try? await client.post(route+"/phase",body,timeout:3)
        }
        func current() -> PHAsset? {
            guard let a=AssetDiscovery.asset(localIdentifier:local), a.mediaType == .video,
                  AssetDiscovery.revision(a)==revision,end<=a.duration+0.001 else{return nil}
            return a
        }
        func active() async throws {
            try Task.checkCancellation()
            guard current() != nil,
                  try await client.post(route+"/active",timeout:5)["active"] as? Bool == true
            else {throw Failure.inactive}
        }
        try await active()
        await report("resolving_source")
        guard let asset=current() else {throw Failure.unavailable}
        var acquired:ManagedAcquisition.Source?
        defer {acquired?.cleanup()}
        let source:AVAsset
        if networkAllowed,let grant=job["acquisition"] as? [String:Any],let acquisitionID=grant["id"] as? String,
           let maximum=grant["max_source_bytes"] as? Int,let unmetered=grant["unmetered_only"] as? Bool {
            await report("retrieving_cloud")
            let acquisitionStart=clock.systemUptime
            let meter=ManagedAcquisition.Meter()
            let worker=Task {
                try await ManagedAcquisition.acquire(asset,maximumBytes:maximum,unmeteredOnly:unmetered,progress:{ bytes in
                    Task { _=try? await client.post(route+"/phase",["phase":"retrieving_cloud","source_bytes":bytes],timeout:3) }
                },meter:meter)
            }
            let watchdog=Task {
                while !Task.isCancelled {
                    try? await Task.sleep(nanoseconds:1_000_000_000)
                    if Task.isCancelled {return}
                    let allowed=try? await client.post("api/media/agent/acquisition/"+acquisitionID+"/active",timeout:3)
                    if allowed?["active"] as? Bool != true {worker.cancel();return}
                }
            }
            defer {watchdog.cancel()}
            do {
                acquired=try await withTaskCancellationHandler(operation:{try await worker.value},onCancel:{worker.cancel()})
            } catch {
                _=try? await client.post("api/media/agent/acquisition/"+acquisitionID+"/receipt",
                                         meter.receipt(state:Task.isCancelled || ManagedAcquisition.wasCancelled(error) ? "cancelled":"failed"),timeout:5)
                throw error
            }
            guard let acquired else {throw Failure.unavailable}
            source=AVURLAsset(url:acquired.url)
            await report("preparing_preview",bytes:acquired.bytes,timings:["cloud_acquisition_ms":elapsed(acquisitionStart)])
            _=try await client.post("api/media/agent/acquisition/"+acquisitionID+"/receipt",["actual_bytes":acquired.bytes,"state":"active"],timeout:5)
        } else {
        if networkAllowed {
            guard job["representation_profile"] as? String == nil else {throw Failure.inactive}
            let (item,_)=await MediaAccess.requestVideo(asset,network:true,original:false,highQuality:true)
            guard let item,await MediaAccess.verifiedLocalRepresentation(item.asset) else {throw Failure.unavailable}
            source=item.asset
        } else {
            let sourceStart=clock.systemUptime
            var timings=[String:Double]()
            let (localSource,cloud)=await MediaAccess.localVideoRepresentation(asset,timing:{stage,ms in timings[stage]=ms})
            timings["native_source_ms"]=elapsed(sourceStart)
            await report("resolving_source",timings:timings)
            if localSource == nil && cloud {
                try await active()
                let result=try await client.post(route+"/network-required",timeout:5)
                guard let state=result["state"] as? String,["network_required","queued","policy_deferred"].contains(state) else {throw Failure.inactive}
                return
            }
            guard let localSource else {throw Failure.sourceLocalityUnverified}
            source=localSource
        }
        await report("preparing_preview")
        }
        try await active()
        let dir=FileManager.default.temporaryDirectory.appendingPathComponent("CompanionBrowserPreview-"+UUID().uuidString,isDirectory:true)
        try FileManager.default.createDirectory(at:dir,withIntermediateDirectories:false,attributes:[.posixPermissions:0o700])
        defer {try? FileManager.default.removeItem(at:dir)}
        let output=dir.appendingPathComponent("preview.mp4")
        let profile=job["representation_profile"] as? String
        guard profile == nil || ["economy","standard","expanded"].contains(profile!) else {throw Failure.invalid}
        let exportStart=clock.systemUptime
        try await export(source,to:output,start:start,end:end,profile:profile,maxBytes:maxBytes,active:active)
        try await active()
        let size=try output.resourceValues(forKeys:[.fileSizeKey]).fileSize ?? 0
        guard size>24,size<=maxBytes else {throw Failure.export}
        await report("uploading_preview",size:size,timings:["native_export_ms":elapsed(exportStart)])
        let file=try FileHandle(forReadingFrom:output);defer {try? file.close()}
        var offset=0
        while offset<size {
            try await active()
            guard let bytes=try file.read(upToCount:min(512*1024,size-offset)),!bytes.isEmpty else {throw Failure.export}
            let reply=try await client.post(route+"/chunk",["offset":offset,"data":bytes.base64EncodedString(),"final":offset+bytes.count==size],timeout:15)
            offset+=bytes.count
            guard reply["offset"] as? Int == offset else {throw Failure.inactive}
        }
    }
}
