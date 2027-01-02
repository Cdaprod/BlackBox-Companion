import Foundation
import Photos
import AVFoundation
import Network

/// A bounded local processing copy. Never modifies the Photos resource.
public enum ManagedAcquisition {
    /// Remove only the exact private processing directory for this lease.
    public static func removeRenderCopy(_ id:String) -> Bool {
        guard id.count==48,id.allSatisfy({"0123456789abcdef".contains($0)}) else {return false}
        let fm=FileManager.default
        let root=fm.temporaryDirectory.appendingPathComponent("CompanionAcquisition",isDirectory:true)
        let dir=root.appendingPathComponent("render-"+id,isDirectory:true)
        guard fm.fileExists(atPath:dir.path) else {return true}
        guard let rootInfo=try? root.resourceValues(forKeys:[.isSymbolicLinkKey]),rootInfo.isSymbolicLink != true,
              let info=try? dir.resourceValues(forKeys:[.isDirectoryKey,.isSymbolicLinkKey]),
              info.isDirectory==true,info.isSymbolicLink != true,
              let attrs=try? fm.attributesOfItem(atPath:dir.path),
              attrs[.ownerAccountID] as? Int==Int(getuid()),attrs[.posixPermissions] as? Int==0o700,
              let children=try? fm.contentsOfDirectory(at:dir,includingPropertiesForKeys:[.isRegularFileKey,.isSymbolicLinkKey]),
              children.allSatisfy({ item in
                  item.lastPathComponent=="source.mov" &&
                  (try? item.resourceValues(forKeys:[.isRegularFileKey,.isSymbolicLinkKey])).map{$0.isRegularFile==true && $0.isSymbolicLink != true}==true
              }) else {return false}
        do {for child in children {try fm.removeItem(at:child)};try fm.removeItem(at:dir);return true}
        catch {return false}
    }
    public struct Source: Sendable {
        public let url: URL
        public let bytes: Int
        public func cleanup() { try? FileManager.default.removeItem(at: url.deletingLastPathComponent()) }
    }
    public enum Failure: Error { case networkPolicy, unavailable, budget, timeout, sourceByteLimit(maximum:Int,observed:Int), diskReserve(available:Int64,required:Int64), cancelled, write }
    public static func wasCancelled(_ error:Error)->Bool {
        if error is CancellationError {return true}
        if let failure=error as? Failure,case .cancelled=failure {return true}
        return false
    }
    public static func failureCode(_ error:Error)->String {
        if let own=error as? Failure {
            switch own {
            case .sourceByteLimit:return "source_size_limit"
            case .diskReserve:return "filesystem_reserve"
            default:return String(describing:own).lowercased()
            }
        }
        let value=error as NSError
        if ["PHPhotosErrorDomain","AVFoundationErrorDomain","NSOSStatusErrorDomain","NSCocoaErrorDomain"].contains(value.domain) {return "photos_error_"+String(value.code)}
        return error is CancellationError ? "cancelled":"unavailable"
    }
    public static func pilotOutcome(_ error:Error)->String {
        if let failure=error as? Failure {
            switch failure {
            case .timeout:return "timeout"
            case .cancelled:return "cancelled"
            case .sourceByteLimit:return "source_size_limit"
            case .diskReserve:return "filesystem_reserve"
            case .networkPolicy:return "networkpolicy"
            case .budget:return "budget"
            case .write:return "write"
            case .unavailable:return "unavailable"
            }
        }
        return error is CancellationError ? "cancelled":"photos_error"
    }
    public static func failureDetails(_ error:Error)->[String:Int64] {
        guard let failure=error as? Failure else {return [:]}
        switch failure {
        case .sourceByteLimit(let maximum,let observed):return ["source_limit_bytes":Int64(maximum),"observed_source_bytes":Int64(observed)]
        case .diskReserve(let available,let required):return ["available_disk_bytes":available,"required_disk_bytes":required]
        default:return [:]
        }
    }
    /// App-received source bytes only; PhotoKit cache and wire traffic are not observable.
    public final class Meter: @unchecked Sendable {
        private let lock=NSLock()
        private var started=false,settled=false,received=0,observed=0
        private var startNS:UInt64=0,endNS:UInt64=0,firstNS:UInt64=0
        private var samples:[[String:Double]]=[]
        public init() {}
        fileprivate func start() {lock.lock();if endNS==0 {started=true;startNS=DispatchTime.now().uptimeNanoseconds};lock.unlock()}
        fileprivate func end() {lock.lock();if endNS==0 {endNS=DispatchTime.now().uptimeNanoseconds};lock.unlock()}
        fileprivate func add(_ n:Int) {lock.lock();received+=n;lock.unlock()}
        fileprivate func observe(_ n:Int) {
            lock.lock();if firstNS==0 {firstNS=DispatchTime.now().uptimeNanoseconds}
            observed+=n;lock.unlock()
        }
        fileprivate func progress(_ fraction:Double) {
            guard fraction.isFinite, fraction>=0, fraction<=1 else {return}
            lock.lock();defer {lock.unlock()}
            guard startNS>0,endNS==0 else {return}
            let ms=Double(DispatchTime.now().uptimeNanoseconds-startNS)/1_000_000
            if let last=samples.last, fraction<last["fraction",default:0] {return}
            let point=["elapsed_ms":ms,"fraction":fraction]
            if samples.count<16 {samples.append(point)} else {samples[15]=point}
        }
        public func observation(outcome:String)->[String:Any] {
            lock.lock();defer {lock.unlock()}
            let end=endNS==0 ? DispatchTime.now().uptimeNanoseconds:endNS
            let elapsed=startNS==0 || end<startNS ? 0:Double(end-startNS)/1_000_000
            let first:Any=firstNS==0 || startNS==0 ? NSNull():Double(firstNS-startNS)/1_000_000
            return ["elapsed_ms":elapsed,"first_byte_ms":first,"delivered_bytes":observed,
                    "progress":samples,"outcome":outcome]
        }
        public func observedReceipt(state:String)->[String:Any] {
            lock.lock();defer {lock.unlock()}
            return ["actual_bytes":observed,"state":state,"measurement":started ? "unknown":"pre_transfer"]
        }
        fileprivate func settle() {lock.lock();settled=true;lock.unlock()}
        public func receipt(state:String)->[String:Any] {
            lock.lock();defer {lock.unlock()}
            let kind = !started ? "pre_transfer" : settled ? "partial" : "unknown"
            return ["actual_bytes":received,"state":state,"measurement":kind]
        }
    }
    private final class Gate: @unchecked Sendable {
        let lock=NSLock()
        var done=false
        var count=0
        var request:PHAssetResourceDataRequestID?
        let file:FileHandle
        let maximum:Int
        let completion:CheckedContinuation<Int,Error>
        let progress:((Int)->Void)?
        let meter:Meter?
        let stopAtLimit:Bool
        var lastReport=0
        var lastReportTime=DispatchTime.now().uptimeNanoseconds
        init(_ file:FileHandle,_ maximum:Int,_ completion:CheckedContinuation<Int,Error>,_ progress:((Int)->Void)?,_ meter:Meter?,_ stopAtLimit:Bool) {
            self.file=file;self.maximum=maximum;self.completion=completion;self.progress=progress;self.meter=meter;self.stopAtLimit=stopAtLimit
        }
        func set(_ request:PHAssetResourceDataRequestID) {
            lock.lock();self.request=request;let cancel=done;lock.unlock()
            if cancel {PHAssetResourceManager.default().cancelDataRequest(request)}
        }
        func append(_ data:Data) {
            lock.lock();guard !done else {lock.unlock();return}
            meter?.observe(data.count)
            if data.count>maximum-count || (stopAtLimit && data.count==maximum-count) {let observed=count+data.count;lock.unlock();finish(Failure.sourceByteLimit(maximum:maximum,observed:observed));return}
            do {
                try file.write(contentsOf:data);count+=data.count;meter?.add(data.count)
                let now=DispatchTime.now().uptimeNanoseconds
                let report=count-lastReport>=4*1024*1024 && now-lastReportTime>=1_000_000_000
                let bytes=count
                if report {lastReport=count;lastReportTime=now}
                lock.unlock()
                if report {progress?(bytes)}
            }
            catch {lock.unlock();finish(Failure.write)}
        }
        func finish(_ error:Error?=nil,fromPhotos:Bool=false) {
            lock.lock();guard !done else {lock.unlock();return};done=true
            meter?.end()
            if fromPhotos {meter?.settle()}
            let request=self.request;let count=self.count
            try? file.close();lock.unlock()
            if let error {if let request {PHAssetResourceManager.default().cancelDataRequest(request)};completion.resume(throwing:error)}
            else {completion.resume(returning:count)}
        }
    }
    private final class GateBox: @unchecked Sendable {
        let lock=NSLock();var gate:Gate?;var cancelled=false
        func set(_ gate:Gate) {lock.lock();self.gate=gate;let stop=cancelled;lock.unlock();if stop {gate.finish(Failure.cancelled)}}
        func cancel() {lock.lock();cancelled=true;let gate=self.gate;lock.unlock();gate?.finish(Failure.cancelled)}
    }
    private final class NetworkGate: @unchecked Sendable {
        let lock=NSLock();var done=false
        let monitor:NWPathMonitor
        let continuation:CheckedContinuation<Bool,Never>
        init(_ monitor:NWPathMonitor,_ continuation:CheckedContinuation<Bool,Never>) {self.monitor=monitor;self.continuation=continuation}
        func finish(_ allowed:Bool) {
            lock.lock();guard !done else {lock.unlock();return};done=true;lock.unlock()
            monitor.cancel();continuation.resume(returning:allowed)
        }
    }
    public static func unmeteredNetwork() async -> Bool {
        await withCheckedContinuation { completion in
            let monitor=NWPathMonitor();let queue=DispatchQueue(label:"Companion.Acquisition.Network")
            let gate=NetworkGate(monitor,completion)
            monitor.pathUpdateHandler={path in gate.finish(path.status == .satisfied && !path.isExpensive && !path.isConstrained)}
            monitor.start(queue:queue)
            queue.asyncAfter(deadline:.now()+3) {gate.finish(false)}
        }
    }
    public static func cleanupAbandoned() {
        let root=FileManager.default.temporaryDirectory.appendingPathComponent("CompanionAcquisition",isDirectory:true)
        for old in (try? FileManager.default.contentsOfDirectory(at:root,includingPropertiesForKeys:[.contentModificationDateKey,.isSymbolicLinkKey])) ?? [] {
            if UUID(uuidString:old.lastPathComponent) != nil,let value=try? old.resourceValues(forKeys:[.contentModificationDateKey,.isSymbolicLinkKey]),value.isSymbolicLink != true,
               let date=value.contentModificationDate,Date().timeIntervalSince(date)>300 {try? FileManager.default.removeItem(at:old)}
        }
    }
    public static func acquire(_ asset:PHAsset,maximumBytes:Int,unmeteredOnly:Bool,renderLease:String?=nil,progress:((Int)->Void)?=nil,meter:Meter?=nil,stopAtLimit:Bool=false,networkAllowed:Bool=true,originalResource:Bool=false) async throws -> Source {
        guard maximumBytes>=8*1024*1024,maximumBytes<=1024*1024*1024 else {throw Failure.budget}
        if let renderLease {
            guard renderLease.count==48,renderLease.allSatisfy({"0123456789abcdef".contains($0)}) else {throw Failure.budget}
        }
        if networkAllowed && unmeteredOnly,!(await unmeteredNetwork()) {throw Failure.networkPolicy}
        try Task.checkCancellation()
        let resources=PHAssetResource.assetResources(for:asset)
        // Apple: fullSizeVideo is the modified version; never silently analyze
        // an original against timestamps belonging to a current adjusted asset.
        let modified=resources.first(where:{$0.type == .fullSizeVideo})
        if originalResource && resources.contains(where:{$0.type == .adjustmentData}) {throw Failure.unavailable}
        if modified == nil,resources.contains(where:{$0.type == .adjustmentData}) {throw Failure.unavailable}
        guard let resource=(originalResource ? nil : modified) ?? resources.first(where:{$0.type == .video}) else {throw Failure.unavailable}
        let root=FileManager.default.temporaryDirectory.appendingPathComponent("CompanionAcquisition",isDirectory:true)
        try FileManager.default.createDirectory(at:root,withIntermediateDirectories:true,attributes:[.posixPermissions:0o700])
        // Recover only our owned, stale processing directories after a process restart.
        for old in (try? FileManager.default.contentsOfDirectory(at:root,includingPropertiesForKeys:[.contentModificationDateKey,.isSymbolicLinkKey])) ?? [] {
            if UUID(uuidString:old.lastPathComponent) != nil,let value=try? old.resourceValues(forKeys:[.contentModificationDateKey,.isSymbolicLinkKey]),value.isSymbolicLink != true,
               let date=value.contentModificationDate,Date().timeIntervalSince(date)>3600 {try? FileManager.default.removeItem(at:old)}
        }
        let capacity=try root.resourceValues(forKeys:[.volumeAvailableCapacityForImportantUsageKey]).volumeAvailableCapacityForImportantUsage ?? 0
        let required=Int64(maximumBytes)+512*1024*1024
        guard capacity>required else {throw Failure.diskReserve(available:capacity,required:required)}
        let directory=root.appendingPathComponent(renderLease.map{"render-"+$0} ?? UUID().uuidString,isDirectory:true)
        try FileManager.default.createDirectory(at:directory,withIntermediateDirectories:false,attributes:[.posixPermissions:0o700])
        let output=directory.appendingPathComponent("source.mov")
        guard FileManager.default.createFile(atPath:output.path,contents:nil,attributes:[.posixPermissions:0o600]) else {throw Failure.write}
        do {
            let file=try FileHandle(forWritingTo:output);let box=GateBox()
            let monitor=NWPathMonitor()
            monitor.pathUpdateHandler={path in if unmeteredOnly && (path.status != .satisfied || path.isExpensive || path.isConstrained) {box.cancel()}}
            monitor.start(queue:DispatchQueue(label:"Companion.Acquisition.ActiveNetwork"))
            let pressure=DispatchSource.makeMemoryPressureSource(eventMask:[.warning,.critical],queue:DispatchQueue.global())
            pressure.setEventHandler {box.cancel()};pressure.resume()
            defer {monitor.cancel();pressure.cancel()}
            let bytes=try await withTaskCancellationHandler(operation:{
                try await withCheckedThrowingContinuation { (completion:CheckedContinuation<Int,Error>) in
                    let gate=Gate(file,maximumBytes,completion,progress,meter,stopAtLimit);box.set(gate)
                    let options=PHAssetResourceRequestOptions();options.isNetworkAccessAllowed=networkAllowed
                    if stopAtLimit {options.progressHandler={value in meter?.progress(value)}}
                    meter?.start()
                    let request=PHAssetResourceManager.default().requestData(for:resource,options:options,dataReceivedHandler:{gate.append($0)},completionHandler:{gate.finish($0,fromPhotos:true)})
                    gate.set(request)
                    // Unknown sizes may require PhotoKit to buffer before delivering bytes.
                    // The bridge lease allows 360 seconds; retain the usual limit for known sizes.
                    DispatchQueue.global().asyncAfter(deadline:.now()+(stopAtLimit ? 300:90)) {gate.finish(stopAtLimit ? Failure.timeout : Failure.cancelled)}
                }
            },onCancel:{box.cancel()})
            try Task.checkCancellation()
            guard bytes>0 else {throw Failure.unavailable}
            let duration=try await AVURLAsset(url:output).load(.duration).seconds
            guard duration.isFinite,abs(duration-asset.duration)<=0.1 else {throw Failure.unavailable}
            return Source(url:output,bytes:bytes)
        } catch {
            if renderLease != nil {try? FileManager.default.removeItem(at:output)}
            else {try? FileManager.default.removeItem(at:directory)}
            throw error
        }
    }
}
