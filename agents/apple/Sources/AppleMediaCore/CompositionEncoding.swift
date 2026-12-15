import Foundation
import AVFoundation
import CoreMedia
import AudioToolbox
import Photos
import CryptoKit

/// Internal encoding primitive. A playback manifest is timeline data, not
/// execution authority. Only a separately authorized render worker may call
/// this with an exact, continuously revalidated render grant.
@MainActor public enum CompositionEncoding {
    enum Failure: String, Error {
        case invalid, inactive, capacity, export, format, adjusted_source, original_unavailable,
             source_hash_changed, output_duration, output_geometry, output_frame_rate, output_video_codec,
             output_audio_count, output_audio_codec, output_audio_rate
    }
    public static func failureCode(_ error:Error)->String {
        if let own=error as? Failure{return own.rawValue}
        if let playback=error as? PlaybackError{return "playback_"+String(describing:playback)}
        if error is CancellationError{return "cancelled"}
        let value=error as NSError
        if value.domain==NSURLErrorDomain{return "transport_error_"+String(value.code)}
        if ["AVFoundationErrorDomain","NSOSStatusErrorDomain","NSCocoaErrorDomain","PHPhotosErrorDomain"].contains(value.domain) {
            return "native_error_"+String(value.code)
        }
        return "native_unavailable"
    }

    // URLSession translates task cancellation into URLError.cancelled. Do not
    // discard a genuine denial or timeout racing normal exporter completion.
    static func monitorCancelled(_ error:Error,taskCancelled:Bool)->Bool {
        taskCancelled && (error is CancellationError || (error as? URLError)?.code == .cancelled)
    }

    /// Local original export requires an independently admitted render lease.
    /// The native worker supplies the server check; a PlaybackJob alone has no authority.
    public static func renderLocal<T>(
        _ job: PlaybackJob, maximumBytes: Int,
        authorize: @escaping @MainActor () async throws -> Void,
        consume: @MainActor (URL) async throws -> T
    ) async throws -> (T,[String:String]) {
        guard CompositionPlayback.currentSources(job) else { throw Failure.inactive }
        cleanupAbandoned()
        let began=ContinuousClock.now
        func check() async throws {
            try Task.checkCancellation()
            guard began.duration(to:.now) < .seconds(175), CompositionPlayback.currentSources(job)
            else { throw Failure.inactive }
            try await authorize()
        }
        var originals:[String:AVURLAsset]=[:], hashes:[String:String]=[:]
        func hash(_ url:URL) async throws -> String {
            let file=try FileHandle(forReadingFrom:url);defer {try? file.close()}
            var digest=SHA256(),total=0
            while let data=try file.read(upToCount:1024*1024),!data.isEmpty {
                try Task.checkCancellation()
                total+=data.count;digest.update(data:data)
                if total%(16*1024*1024)==0 {try await check()}
            }
            guard total>0 else {throw Failure.format}
            return digest.finalize().map{String(format:"%02x",$0)}.joined()
        }
        for source in job.sources {
            try await check()
            guard let photo=AssetDiscovery.asset(localIdentifier:source.localIdentifier),
                  !PHAssetResource.assetResources(for:photo).contains(where:{$0.type == .adjustmentData || $0.type == .fullSizeVideo})
            else { throw Failure.adjusted_source }
            let (asset,access)=try await MediaAccess.localOriginal(photo,seconds:12)
            guard access == .originalItemResolved,let original=asset as? AVURLAsset
            else {throw Failure.original_unavailable}
            originals[source.assetID]=original
            hashes[source.assetID]=try await hash(original.url)
        }
        let prepared=try await CompositionPlayback.assemble(job,seconds:20,resolveOriginal:{ source,_ in
            guard let original=originals[source.assetID] else {throw Failure.format}
            return original
        },sourcesCurrent:{CompositionPlayback.currentSources(job)})
        let value=try await withOutput(prepared,maximumBytes:maximumBytes,seconds:120,authorize:check,consume:{url in
            for (id,original) in originals {
                try await check()
                guard try await hash(original.url)==hashes[id] else {throw Failure.source_hash_changed}
            }
            return try await consume(url)
        })
        return (value,hashes)
    }

    /// Recover only stale, exact, owned export directories. Never traverse
    /// arbitrary temporary paths or follow symbolic links.
    public static func cleanupAbandoned() {
        let fm=FileManager.default
        let prefix="CompanionCompositionEncoding-"
        for dir in (try? fm.contentsOfDirectory(at:fm.temporaryDirectory,includingPropertiesForKeys:[.isDirectoryKey,.isSymbolicLinkKey,.contentModificationDateKey])) ?? [] {
            let name=dir.lastPathComponent
            guard name.hasPrefix(prefix),UUID(uuidString:String(name.dropFirst(prefix.count))) != nil,
                  let info=try? dir.resourceValues(forKeys:[.isDirectoryKey,.isSymbolicLinkKey,.contentModificationDateKey]),
                  info.isDirectory==true,info.isSymbolicLink==false,
                  let modified=info.contentModificationDate,Date().timeIntervalSince(modified)>300,
                  let attrs=try? fm.attributesOfItem(atPath:dir.path),attrs[.posixPermissions] as? Int == 0o700,
                  attrs[.ownerAccountID] as? Int == Int(getuid()),
                  let children=try? fm.contentsOfDirectory(at:dir,includingPropertiesForKeys:[.isRegularFileKey,.isSymbolicLinkKey]),
                  children.allSatisfy({item in item.lastPathComponent=="video.mp4" &&
                      (try? item.resourceValues(forKeys:[.isRegularFileKey,.isSymbolicLinkKey])).map{$0.isRegularFile==true && $0.isSymbolicLink==false}==true})
            else {continue}
            try? fm.removeItem(at:dir)
        }
    }

    static func withOutput<T>(
        _ prepared: CompositionPlayback.PreparedComposition,
        maximumBytes: Int, seconds: Double,
        authorize: @escaping @MainActor () async throws -> Void,
        consume: @MainActor (URL) async throws -> T
    ) async throws -> T {
        let job = prepared.job
        guard (1024...256*1024*1024).contains(maximumBytes),
              seconds.isFinite, (2...120).contains(seconds),
              job.width % 2 == 0, job.height % 2 == 0 else { throw Failure.invalid }
        let deadline = ContinuousClock.now.advanced(by: .seconds(seconds))
        func check() async throws {
            try Task.checkCancellation()
            guard ContinuousClock.now < deadline else { throw Failure.inactive }
            try await authorize()
            try Task.checkCancellation()
            guard ContinuousClock.now < deadline else { throw Failure.inactive }
        }
        try await check()
        let fm = FileManager.default
        let free=try fm.temporaryDirectory.resourceValues(forKeys:[.volumeAvailableCapacityForImportantUsageKey]).volumeAvailableCapacityForImportantUsage ?? 0
        guard free>Int64(maximumBytes)+128*1024*1024 else {throw Failure.capacity}
        let directory = fm.temporaryDirectory.appendingPathComponent(
            "CompanionCompositionEncoding-"+UUID().uuidString, isDirectory: true)
        try fm.createDirectory(at: directory, withIntermediateDirectories: false,
                               attributes: [.posixPermissions: 0o700])
        let output = directory.appendingPathComponent("video.mp4")
        do {
            guard let exporter = AVAssetExportSession(asset: prepared.composition,
                    presetName: AVAssetExportPresetHighestQuality),
                  exporter.supportedFileTypes.contains(.mp4) else { throw Failure.export }
            exporter.outputURL = output
            exporter.outputFileType = .mp4
            exporter.videoComposition = prepared.framing
            exporter.timeRange = CMTimeRange(start: .zero,
                duration: CMTime(value: job.duration, timescale: 1_000_000))
            exporter.fileLengthLimit = Int64(maximumBytes)
            exporter.shouldOptimizeForNetworkUse = true
            try await check()
            let monitor = Task { @MainActor () -> Error? in
                while !Task.isCancelled {
                    do { try await Task.sleep(nanoseconds: 250_000_000) }
                    catch { return nil }
                    do {
                        try await check()
                        if let size = try? output.resourceValues(forKeys: [.fileSizeKey]).fileSize,
                           size > maximumBytes { throw Failure.capacity }
                    } catch {
                        if monitorCancelled(error,taskCancelled:Task.isCancelled) { return nil }
                        exporter.cancelExport()
                        return error
                    }
                }
                return nil
            }
            await withTaskCancellationHandler(operation: {
                await withCheckedContinuation { (done: CheckedContinuation<Void,Never>) in
                    exporter.exportAsynchronously { done.resume() }
                }
            }, onCancel: { exporter.cancelExport() })
            monitor.cancel()
            if let failure = await monitor.value { throw failure }
            try await check()
            guard exporter.status == .completed else { throw exporter.error ?? Failure.export }
            let size = try output.resourceValues(forKeys: [.fileSizeKey]).fileSize ?? 0
            guard size > 0, size <= maximumBytes else { throw Failure.capacity }
            try await verify(output, prepared: prepared)
            try await check()
            let result = try await consume(output)
            try await check()
            try fm.removeItem(at: directory)
            return result
        } catch {
            // Do not report success if the owned output cannot be removed.
            if fm.fileExists(atPath: directory.path) { try fm.removeItem(at: directory) }
            throw error
        }
    }

    private static func verify(_ output: URL, prepared: CompositionPlayback.PreparedComposition) async throws {
        let job = prepared.job
        let asset = AVURLAsset(url: output)
        let duration = try await asset.load(.duration).seconds
        let videos = try await asset.loadTracks(withMediaType: .video)
        guard videos.count == 1, let video = videos.first,
              duration.isFinite, abs(duration-Double(job.duration)/1_000_000) <= 0.05 else { throw Failure.output_duration }
        let size = try await video.load(.naturalSize)
        let transform = try await video.load(.preferredTransform)
        let fps = try await video.load(.nominalFrameRate)
        let descriptions = try await video.load(.formatDescriptions)
        guard size.width == CGFloat(job.width), size.height == CGFloat(job.height),transform.isIdentity
        else {throw Failure.output_geometry}
        guard abs(fps-30)<=0.1 else {throw Failure.output_frame_rate}
        guard !descriptions.isEmpty,descriptions.allSatisfy({CMFormatDescriptionGetMediaSubType($0)==kCMVideoCodecType_H264})
        else {throw Failure.output_video_codec}
        let audios = try await asset.loadTracks(withMediaType: .audio)
        let inputAudio = try await prepared.composition.loadTracks(withMediaType: .audio)
        let expected = job.preserveAudio && !inputAudio.isEmpty
        guard audios.count == (expected ? 1 : 0) else { throw Failure.output_audio_count }
        if let audio = audios.first {
            let formats = try await audio.load(.formatDescriptions)
            guard !formats.isEmpty,formats.allSatisfy({CMFormatDescriptionGetMediaSubType($0)==kAudioFormatMPEG4AAC})
            else {throw Failure.output_audio_codec}
            guard formats.allSatisfy({CMAudioFormatDescriptionGetStreamBasicDescription($0)?.pointee.mSampleRate==48_000})
            else {throw Failure.output_audio_rate}
        }
    }
}
