import Foundation

/// The wire contract is Foundation-only so it can be tested without Photos.
public struct CapabilityJob: Decodable {
    public let inspectionID: String
    public let localIdentifier: String
    public let revision: String
    public let networkAllowed: Bool
    public let deadlineSeconds: Int
    public struct Interval:Decodable {public let start:Int64,end:Int64}
    public let technicalInterval:Interval?
    enum CodingKeys: String, CodingKey {
        case inspectionID = "inspection_id", localIdentifier = "local_identifier", revision
        case networkAllowed = "network_allowed", deadlineSeconds = "deadline_seconds", technicalInterval = "technical_interval"
    }
    public static func parse(_ object: [String: Any]) throws -> Self {
        let base=Set(["inspection_id", "local_identifier", "revision", "network_allowed", "deadline_seconds"])
        guard Set(object.keys)==base || Set(object.keys)==base.union(["technical_interval"]) else {throw CapabilityError.invalidJob}
        if object.keys.contains("technical_interval") {
            guard let i=object["technical_interval"] as? [String:Any],
                  Set(i.keys)==Set(["start","end"]) else {throw CapabilityError.invalidJob}
        }
        let job = try JSONDecoder().decode(Self.self, from: JSONSerialization.data(withJSONObject: object))
        guard job.inspectionID.utf8.count == 32, job.inspectionID.utf8.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) }),
              !job.localIdentifier.isEmpty, job.localIdentifier.count <= 500, !job.revision.isEmpty, job.revision.count <= 200,
              !job.networkAllowed, (1...120).contains(job.deadlineSeconds) else { throw CapabilityError.invalidJob }
        if let i=job.technicalInterval {guard i.start>=0,i.end>i.start,i.end<=86_400_000_000,i.end-i.start>=160_000 else {throw CapabilityError.invalidJob}}
        return job
    }
    /// Reserve time for final server validation and reporting; cap local work at 30 s.
    public func workBudget(elapsed: Double) -> Double? {
        guard elapsed.isFinite, elapsed >= 0 else { return nil }
        let seconds = min(30, Double(deadlineSeconds) - elapsed - 10)
        return seconds >= 2 ? seconds : nil
    }
}

public enum CapabilityError: Error { case invalidJob, timedOut, sourceChanged, inactive }

public enum OriginalAccess: String { case originalItemResolved = "original_item_resolved", networkRequired = "network_required", unavailable, timeout, unsupported }

public struct CapabilityReport {
    public let revision: String
    public var access: OriginalAccess
    public var durationUS: Int64?, width: Int64?, height: Int64?, nominalFPSMilli: Int64?, audioTracks: Int64?, temporaryFreeBytes: Int64?
    public var h264EncoderAdvertised: Bool?
    public var technical:[String:Any]?
    public init(revision: String, access: OriginalAccess = .unavailable) { self.revision = revision; self.access = access }
    public static func measured(_ value: Double, scale: Double = 1, minimum: Int64 = 1, maximum: Int64) -> Int64? {
        let rounded = (value * scale).rounded(.toNearestOrEven)
        guard rounded.isFinite, rounded >= Double(minimum), rounded <= Double(maximum), let result = Int64(exactly: rounded), result >= minimum, result <= maximum else { return nil }
        return result
    }
    public func payload() -> [String: Any] {
        func nullable<T>(_ value: T?) -> Any { value.map { $0 as Any } ?? NSNull() }
        let resolved = access == .originalItemResolved
        var result:[String:Any] = ["revision": revision, "network_allowed": false, "original_access": access.rawValue,
                "duration_us": nullable(resolved ? durationUS : nil), "width": nullable(resolved ? width : nil), "height": nullable(resolved ? height : nil),
                "nominal_fps_milli": nullable(resolved ? nominalFPSMilli : nil), "audio_tracks": nullable(resolved ? audioTracks : nil),
                "h264_encoder_advertised": nullable(h264EncoderAdvertised), "temporary_free_bytes": nullable(temporaryFreeBytes)]
        if resolved,let technical {result["technical"]=technical}
        return result
    }
}

/// One-shot deadline/cancellation gate. Cancels the provider on timeout or task cancellation.
public final class InspectionGate<Value>: @unchecked Sendable {
    private let lock = NSLock()
    private var result: Result<Value, Error>?
    private var continuation: CheckedContinuation<Value, Error>?
    private var stop: (() -> Void)?
    private var aborted = false
    public init() {}
    public func finish(_ result: Result<Value, Error>, abort: Bool = false) {
        lock.lock()
        guard self.result == nil else { lock.unlock(); return }
        self.result = result; aborted = abort
        let saved = continuation; continuation = nil
        let cancel = abort ? stop : nil; stop = nil
        lock.unlock()
        cancel?(); saved?.resume(with: result)
    }
    private func install(_ continuation: CheckedContinuation<Value, Error>) -> Bool {
        lock.lock()
        if let result { lock.unlock(); continuation.resume(with: result); return false }
        self.continuation = continuation; lock.unlock(); return true
    }
    private func register(_ stop: @escaping () -> Void) {
        lock.lock()
        let cancel = aborted
        if result == nil { self.stop = stop }
        lock.unlock()
        if cancel { stop() }
    }
    public func wait(seconds: Double, start: @escaping () -> (() -> Void)) async throws -> Value {
        try await withTaskCancellationHandler(operation: {
            try await withCheckedThrowingContinuation { continuation in
                guard install(continuation) else { return }
                DispatchQueue.global().asyncAfter(deadline: .now() + max(0, seconds)) { self.finish(.failure(CapabilityError.timedOut), abort: true) }
                register(start())
            }
        }, onCancel: { self.finish(.failure(CancellationError()), abort: true) })
    }
}
