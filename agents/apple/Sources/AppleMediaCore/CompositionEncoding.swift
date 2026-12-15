import Foundation
import AVFoundation
import CoreMedia
import AudioToolbox

/// Internal encoding primitive. A playback manifest is timeline data, not
/// execution authority. Only a separately authorized render worker may call
/// this with an exact, continuously revalidated render grant.
@MainActor enum CompositionEncoding {
    enum Failure: Error { case invalid, inactive, capacity, export, format }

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
                        if Task.isCancelled && error is CancellationError { return nil }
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
            guard exporter.status == .completed else { throw Failure.export }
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
              duration.isFinite, abs(duration-Double(job.duration)/1_000_000) <= 0.05 else { throw Failure.format }
        let size = try await video.load(.naturalSize)
        let transform = try await video.load(.preferredTransform)
        let fps = try await video.load(.nominalFrameRate)
        let descriptions = try await video.load(.formatDescriptions)
        guard size.width == CGFloat(job.width), size.height == CGFloat(job.height),
              transform.isIdentity, abs(fps-30) <= 0.1, !descriptions.isEmpty,
              descriptions.allSatisfy({ CMFormatDescriptionGetMediaSubType($0) == kCMVideoCodecType_H264 })
        else { throw Failure.format }
        let audios = try await asset.loadTracks(withMediaType: .audio)
        let inputAudio = try await prepared.composition.loadTracks(withMediaType: .audio)
        let expected = job.preserveAudio && !inputAudio.isEmpty
        guard audios.count == (expected ? 1 : 0) else { throw Failure.format }
        if let audio = audios.first {
            let formats = try await audio.load(.formatDescriptions)
            guard !formats.isEmpty, formats.allSatisfy({
                CMFormatDescriptionGetMediaSubType($0) == kAudioFormatMPEG4AAC &&
                CMAudioFormatDescriptionGetStreamBasicDescription($0)?.pointee.mSampleRate == 48_000
            }) else { throw Failure.format }
        }
    }
}
