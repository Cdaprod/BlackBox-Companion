import Foundation
import Photos
import AVFoundation
import CoreGraphics

/// Assemble a transient AVPlayerItem from local Photos originals. No export session,
/// file creation, encoding or network-enabled fallback.
public enum CompositionPlayback {
    public static func currentSources(_ job: PlaybackJob) -> Bool {
        let auth = PHPhotoLibrary.authorizationStatus(for: .readWrite)
        guard auth == .authorized || auth == .limited else { return false }
        return job.sources.allSatisfy { source in
            guard let asset = AssetDiscovery.asset(localIdentifier: source.localIdentifier),
                  asset.mediaType == .video, AssetDiscovery.revision(asset) == source.revision else { return false }
            return true
        }
    }

    private static func time(_ us: Int64) -> CMTime { CMTime(value: us, timescale: 1_000_000) }
    private static func covers(_ outer: CMTimeRange, _ inner: CMTimeRange) -> Bool {
        outer.isValid && !outer.isEmpty && CMTimeCompare(outer.start, inner.start) <= 0 &&
        CMTimeCompare(CMTimeRangeGetEnd(outer), CMTimeRangeGetEnd(inner)) >= 0
    }

    public static func prepare(_ job: PlaybackJob, seconds: Double) async throws -> AVPlayerItem {
        guard job.dialogueSegments==nil,currentSources(job), seconds.isFinite, (2...30).contains(seconds) else { throw PlaybackError.unavailable }
        let gate = InspectionGate<AVPlayerItem>()
        return try await gate.wait(seconds: seconds) {
            let task = Task {
                do {
                    let prepared = try await assemble(job, seconds: seconds, resolveOriginal: { source, remaining in
                        guard let photo = AssetDiscovery.asset(localIdentifier: source.localIdentifier) else { throw PlaybackError.unavailable }
                        let (original, access) = try await MediaAccess.localOriginal(photo, seconds: min(12, remaining))
                        guard access == .originalItemResolved, let original else { throw PlaybackError.unavailable }
                        return original
                    }, sourcesCurrent: { currentSources(job) })
                    let item = try await MainActor.run {
                        try Task.checkCancellation()
                        let item = AVPlayerItem(asset: prepared.composition)
                        item.videoComposition = prepared.framing
                        return item
                    }
                    gate.finish(.success(item))
                }
                catch { gate.finish(.failure(error)) }
            }
            return { task.cancel() }
        }
    }

    // Source assembly is complete before crossing to the UI actor. This
    // exclusive handoff owns the AVFoundation objects; no other task mutates
    // them after creation or while AVPlayerItem binds them on MainActor.
    struct PreparedComposition: @unchecked Sendable {
        let job: PlaybackJob
        let composition: AVComposition
        let framing: AVVideoComposition
    }

    private struct Loaded {
        let asset: AVAsset
        let video: AVAssetTrack
        let videoRange: CMTimeRange
        let audio: AVAssetTrack?
        let audioRange: CMTimeRange?
        let transform: CGAffineTransform
    }

    private static func load(_ asset: AVAsset, job: PlaybackJob) async throws -> Loaded {
        try await withTaskCancellationHandler(operation: {
            try Task.checkCancellation()
            let videos = try await asset.loadTracks(withMediaType: .video)
            // Do not silently select among multiple video or audio tracks.
            guard videos.count == 1, let video = videos.first else { throw PlaybackError.unsupported }
            let range = try await video.load(.timeRange)
            let natural = try await video.load(.naturalSize)
            let orientation = try await video.load(.preferredTransform)
            let bounds = CGRect(origin: .zero, size: natural).applying(orientation).standardized
            guard bounds.minX.isFinite, bounds.minY.isFinite,
                  let fit = PlaybackJob.contain(sourceWidth: Double(bounds.width), sourceHeight: Double(bounds.height),
                                                width: Double(job.width), height: Double(job.height)) else { throw PlaybackError.unsupported }
            let scale = CGFloat(fit.scale)
            let transform = orientation.concatenating(CGAffineTransform(translationX: -bounds.minX, y: -bounds.minY))
                .concatenating(CGAffineTransform(scaleX: scale, y: scale))
                .concatenating(CGAffineTransform(translationX: CGFloat(fit.x), y: CGFloat(fit.y)))
            guard [transform.a, transform.b, transform.c, transform.d, transform.tx, transform.ty].allSatisfy({ $0.isFinite }) else { throw PlaybackError.unsupported }
            let audio = job.preserveAudio ? try await asset.loadTracks(withMediaType: .audio) : []
            guard audio.count <= 1 else { throw PlaybackError.unsupported }
            var audioRange: CMTimeRange?
            if let track = audio.first { audioRange = try await track.load(.timeRange) }
            try Task.checkCancellation()
            return Loaded(asset: asset, video: video, videoRange: range, audio: audio.first, audioRange: audioRange, transform: transform)
        }, onCancel: { asset.cancelLoading() })
    }

    // Internal source injection is used only by deterministic local fixture tests
    // and the PhotoKit resolver above. Never accept locators from an HTTP request.
    static func assemble(_ job: PlaybackJob, seconds: Double,
                         resolveOriginal: (PlaybackJob.Source, Double) async throws -> AVAsset,
                         sourcesCurrent: () -> Bool) async throws -> PreparedComposition {
        let began = ContinuousClock.now
        var loaded: [String: Loaded] = [:]
        for source in job.sources {
            try Task.checkCancellation()
            guard sourcesCurrent() else { throw PlaybackError.unavailable }
            let elapsed = began.duration(to: ContinuousClock.now).components
            let remaining = seconds - Double(elapsed.seconds) - Double(elapsed.attoseconds)/1e18
            guard remaining > 0 else { throw PlaybackError.deadline }
            let original = try await resolveOriginal(source, remaining)
            loaded[source.assetID] = try await load(original, job: job)
        }
        try Task.checkCancellation()
        let composition = AVMutableComposition()
        guard let video = composition.addMutableTrack(withMediaType: .video, preferredTrackID: kCMPersistentTrackID_Invalid) else { throw PlaybackError.failed }
        let audio = job.preserveAudio ? composition.addMutableTrack(withMediaType: .audio, preferredTrackID: kCMPersistentTrackID_Invalid) : nil
        if job.preserveAudio && audio == nil { throw PlaybackError.failed }
        var instructions: [AVVideoCompositionInstructionProtocol] = []
        for segment in job.segments {
            try Task.checkCancellation()
            guard let source = loaded[segment.assetID] else { throw PlaybackError.unavailable }
            let sourceRange = CMTimeRange(start: time(segment.start), duration: time(segment.duration))
            let targetRange = CMTimeRange(start: time(segment.offset), duration: time(segment.duration))
            guard covers(source.videoRange, sourceRange) else { throw PlaybackError.unsupported }
            try video.insertTimeRange(sourceRange, of: source.video, at: targetRange.start)
            if let audio,job.dialogueSegments==nil {
                if let sourceAudio = source.audio {
                    guard let range = source.audioRange, covers(range, sourceRange) else { throw PlaybackError.unsupported }
                    try audio.insertTimeRange(sourceRange, of: sourceAudio, at: targetRange.start)
                } else {
                    audio.insertEmptyTimeRange(targetRange)
                }
            }
            let layer = AVMutableVideoCompositionLayerInstruction(assetTrack: video)
            layer.setTransform(source.transform, at: targetRange.start)
            let instruction = AVMutableVideoCompositionInstruction()
            instruction.timeRange = targetRange
            instruction.backgroundColor = CGColor(gray: 0, alpha: 1)
            instruction.layerInstructions = [layer]
            instructions.append(instruction)
        }
        // Render-only independent dialogue: no sound from B-roll picture.
        if let dialogue=job.dialogueSegments,!dialogue.isEmpty {
            guard let audio else {throw PlaybackError.unsupported}
            for segment in dialogue {
                try Task.checkCancellation()
                guard let source=loaded[segment.assetID],let track=source.audio,let range=source.audioRange else {throw PlaybackError.unsupported}
                let interval=CMTimeRange(start:time(segment.start),duration:time(segment.duration))
                guard covers(range,interval) else {throw PlaybackError.unsupported}
                try audio.insertTimeRange(interval,of:track,at:time(segment.offset))
            }
        }
        guard CMTimeCompare(composition.duration, time(job.duration)) == 0, sourcesCurrent() else { throw PlaybackError.unavailable }
        let framing = AVMutableVideoComposition()
        framing.renderSize = CGSize(width: CGFloat(job.width), height: CGFloat(job.height))
        framing.frameDuration = CMTime(value: 1, timescale: 30)
        framing.instructions = instructions
        // Freeze the timeline before either playback binding or encoding.
        guard let frozen = composition.copy() as? AVComposition,
              let video = framing.copy() as? AVVideoComposition else { throw PlaybackError.failed }
        return PreparedComposition(job: job, composition: frozen, framing: video)
    }
}
