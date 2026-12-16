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

    // Byte-identical local replacement is an optimization, never network consent.
    // Reject a URL inside the managed directory: its lifetime ends on release.
    static func replacementURL(_ candidate:URL, managed:URL) -> Bool {
        guard candidate.isFileURL, candidate.host == nil || candidate.host == "" || candidate.host == "localhost" else {return false}
        let local=candidate.standardizedFileURL.resolvingSymlinksInPath().pathComponents
        let leased=managed.deletingLastPathComponent().standardizedFileURL.resolvingSymlinksInPath().pathComponents
        return !local.starts(with:leased)
    }

    static func sourceHash(_ url:URL,check:@MainActor () async throws->Void) async throws -> String {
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

    /// Return the exact acquired hash even when the leased file is released.
    /// A local candidate with different bytes never substitutes for the source.
    static func selectManagedOriginal(_ staged:AVURLAsset,candidate:AVURLAsset?,
                                      check:@MainActor () async throws->Void,
                                      release:@MainActor () async throws->Void) async throws -> (AVURLAsset,String,Bool) {
        try await check()
        let digest=try await sourceHash(staged.url,check:check)
        if let candidate,replacementURL(candidate.url,managed:staged.url),
           let stagedSize=try? staged.url.resourceValues(forKeys:[.fileSizeKey]).fileSize,
           let localSize=try? candidate.url.resourceValues(forKeys:[.fileSizeKey]).fileSize,
           stagedSize==localSize,try await sourceHash(candidate.url,check:check)==digest {
            try await check()
            try await release()
            try await check()
            return (candidate,digest,true)
        }
        try await check()
        return (staged,digest,false)
    }

    /// Local original export requires an independently admitted render lease.
    /// The native worker supplies the server check; a PlaybackJob alone has no authority.
    public static func renderLocal<T>(
        _ job: PlaybackJob, maximumBytes: Int,
        authorize: @escaping @MainActor () async throws -> Void,
        managedOriginal: (@MainActor (PlaybackJob.Source, PHAsset) async throws -> AVURLAsset)? = nil,
        releaseManaged: (@MainActor (PlaybackJob.Source, URL) async throws -> Void)? = nil,
        consume: @MainActor (URL) async throws -> T
    ) async throws -> (T,[String:String],[String:Any]) {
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
        var retained:[String:(PlaybackJob.Source,URL)]=[:]
        func hash(_ url:URL) async throws -> String {try await sourceHash(url,check:check)}
        for source in job.sources {
            try await check()
            guard let photo=AssetDiscovery.asset(localIdentifier:source.localIdentifier),
                  !PHAssetResource.assetResources(for:photo).contains(where:{$0.type == .adjustmentData || $0.type == .fullSizeVideo})
            else { throw Failure.adjusted_source }
            let (asset,access)=try await MediaAccess.localOriginal(photo,seconds:12)
            let original:AVURLAsset
            var acquiredHash:String?
            if access == .originalItemResolved,let local=asset as? AVURLAsset {
                original=local
            } else if access == .networkRequired,let managedOriginal {
                try await check()
                let staged=try await managedOriginal(source,photo)
                try await check()
                // PhotoKit may have independently hydrated a local original.
                // Re-probe with network disabled; never assume hydration.
                if let releaseManaged {
                    var local:AVURLAsset?
                    if let (candidate,availability)=try? await MediaAccess.localOriginal(photo,seconds:5),
                       availability == .originalItemResolved {local=candidate as? AVURLAsset}
                    try await check()
                    let selected=try await selectManagedOriginal(staged,candidate:local,check:check,release:{
                        try await releaseManaged(source,staged.url)
                    })
                    original=selected.0;acquiredHash=selected.1
                    if !selected.2 {retained[source.assetID]=(source,staged.url)}
                } else {original=staged;acquiredHash=try await hash(staged.url)}
                try await check()
            } else {throw Failure.original_unavailable}
            originals[source.assetID]=original
            hashes[source.assetID]=try await hash(original.url)
            if let acquiredHash,hashes[source.assetID] != acquiredHash {throw Failure.source_hash_changed}
        }
        let prepared=try await CompositionPlayback.assemble(job,seconds:20,resolveOriginal:{ source,_ in
            guard let original=originals[source.assetID] else {throw Failure.format}
            return original
        },sourcesCurrent:{CompositionPlayback.currentSources(job)})
        var fidelity:[String:Any]=[:]
        let value=try await withOutput(prepared,maximumBytes:maximumBytes,seconds:120,authorize:check,consume:{url in
            fidelity=try await CompositionFidelity.observe(job,originals:originals,output:url,check:check)
            for (id,original) in originals {
                try await check()
                guard try await hash(original.url)==hashes[id] else {throw Failure.source_hash_changed}
                // Export and independent source fidelity have both finished.
                // Release each remaining original before output transport.
                if let releaseManaged,let (source,leased)=retained[id] {
                    try await releaseManaged(source,leased)
                    try await check()
                }
            }
            return try await consume(url)
        })
        return (value,hashes,fidelity)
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
                  children.allSatisfy({item in ["video.mp4","normalized.mp4"].contains(item.lastPathComponent) &&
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
        guard free>2*Int64(maximumBytes)+128*1024*1024 else {throw Failure.capacity}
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
            var validated=output
            do {try await verify(output,prepared:prepared)}
            catch Failure.output_audio_rate {
                let normalized=directory.appendingPathComponent("normalized.mp4")
                try await normalizeAudio(output,to:normalized,maximumBytes:maximumBytes,check:check)
                try await verify(normalized,prepared:prepared)
                try fm.removeItem(at:output)
                validated=normalized
            }
            try await check()
            let result = try await consume(validated)
            try await check()
            try fm.removeItem(at: directory)
            return result
        } catch {
            // Do not report success if the owned output cannot be removed.
            if fm.fileExists(atPath: directory.path) { try fm.removeItem(at: directory) }
            throw error
        }
    }

    /// AVAssetExportSession may retain a source's 44.1 kHz rate. Remux
    /// compressed video unchanged and explicitly encode only the audio at 48 kHz.
    /// The existing native+bridge reservation covers two simultaneous bounded files;
    /// the intermediate is removed before any upload.
    static func normalizeAudio(_ input:URL,to output:URL,maximumBytes:Int,
                               check:@escaping @MainActor () async throws->Void) async throws {
        try await check()
        let asset=AVURLAsset(url:input)
        let videos=try await asset.loadTracks(withMediaType:.video)
        let audios=try await asset.loadTracks(withMediaType:.audio)
        guard videos.count==1, audios.count==1,let video=videos.first,let audio=audios.first,
              let videoFormat=try await video.load(.formatDescriptions).first,
              let audioFormat=try await audio.load(.formatDescriptions).first,
              let audioInfo=CMAudioFormatDescriptionGetStreamBasicDescription(audioFormat)?.pointee,
              (1...2).contains(audioInfo.mChannelsPerFrame) else {throw Failure.output_audio_count}
        let reader=try AVAssetReader(asset:asset)
        let videoOutput=AVAssetReaderTrackOutput(track:video,outputSettings:nil)
        let audioOutput=AVAssetReaderTrackOutput(track:audio,outputSettings:[
            AVFormatIDKey:kAudioFormatLinearPCM,AVLinearPCMBitDepthKey:16,
            AVLinearPCMIsFloatKey:false,AVLinearPCMIsBigEndianKey:false,
            AVLinearPCMIsNonInterleaved:false])
        videoOutput.alwaysCopiesSampleData=false
        audioOutput.alwaysCopiesSampleData=false
        let writer=try AVAssetWriter(outputURL:output,fileType:.mp4)
        writer.shouldOptimizeForNetworkUse=true
        let videoInput=AVAssetWriterInput(mediaType:.video,outputSettings:nil,sourceFormatHint:videoFormat)
        let audioInput=AVAssetWriterInput(mediaType:.audio,outputSettings:[
            AVFormatIDKey:kAudioFormatMPEG4AAC,AVSampleRateKey:48_000,
            AVNumberOfChannelsKey:Int(audioInfo.mChannelsPerFrame),
            AVEncoderBitRateKey:128_000*Int(audioInfo.mChannelsPerFrame)])
        guard reader.canAdd(videoOutput),reader.canAdd(audioOutput),
              writer.canAdd(videoInput),writer.canAdd(audioInput) else {throw Failure.output_audio_rate}
        reader.add(videoOutput);reader.add(audioOutput)
        writer.add(videoInput);writer.add(audioInput)
        try await check()
        guard reader.startReading(),writer.startWriting() else {throw reader.error ?? writer.error ?? Failure.export}
        writer.startSession(atSourceTime:.zero)
        var complete=false
        defer {if !complete {reader.cancelReading();writer.cancelWriting()}}
        let streams=[(videoOutput,videoInput),(audioOutput,audioInput)]
        var finished=[false,false]
        var nextCheck=ContinuousClock.now
        while finished.contains(false) {
            try Task.checkCancellation()
            if ContinuousClock.now>=nextCheck {
                try await check()
                nextCheck=ContinuousClock.now.advanced(by:.milliseconds(500))
                if let size=try? output.resourceValues(forKeys:[.fileSizeKey]).fileSize,size>maximumBytes {
                    throw Failure.capacity
                }
            }
            guard writer.status == .writing,reader.status == .reading || reader.status == .completed
            else {throw writer.error ?? reader.error ?? Failure.export}
            var progressed=false
            for i in streams.indices where !finished[i] && streams[i].1.isReadyForMoreMediaData {
                if let sample=streams[i].0.copyNextSampleBuffer() {
                    guard streams[i].1.append(sample) else {throw writer.error ?? Failure.export}
                } else {
                    streams[i].1.markAsFinished();finished[i]=true
                }
                progressed=true
            }
            if !progressed {try await Task.sleep(nanoseconds:10_000_000)}
        }
        guard reader.status == .completed else {throw reader.error ?? Failure.export}
        try await check()
        let watchdog=Task { @MainActor ()->Error? in
            while !Task.isCancelled {
                do {try await Task.sleep(nanoseconds:250_000_000)} catch {return nil}
                do {try await check()} catch {
                    if monitorCancelled(error,taskCancelled:Task.isCancelled){return nil}
                    writer.cancelWriting();return error
                }
            }
            return nil
        }
        await withTaskCancellationHandler(operation:{
            await withCheckedContinuation{(done:CheckedContinuation<Void,Never>) in writer.finishWriting{done.resume()}}
        },onCancel:{writer.cancelWriting()})
        watchdog.cancel()
        if let error=await watchdog.value {throw error}
        try await check()
        let bytes=try output.resourceValues(forKeys:[.fileSizeKey]).fileSize ?? 0
        guard writer.status == .completed else {throw writer.error ?? Failure.export}
        guard bytes>0,bytes<=maximumBytes else {throw Failure.capacity}
        complete=true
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
