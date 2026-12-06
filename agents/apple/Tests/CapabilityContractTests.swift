import Foundation

@main struct CapabilityContractTests {
    static func main() async throws {
        let valid: [String: Any] = ["inspection_id": String(repeating: "a", count: 32), "local_identifier": "local/private", "revision": "r1", "network_allowed": false, "deadline_seconds": 120]
        let job = try CapabilityJob.parse(valid)
        precondition(job.workBudget(elapsed: 0) == 30)
        precondition(job.workBudget(elapsed: 108) == 2)
        precondition(job.workBudget(elapsed: 109) == nil)
        precondition(job.workBudget(elapsed: .nan) == nil)
        for (key, value) in [("network_allowed", true as Any), ("deadline_seconds", 121), ("inspection_id", "../other"), ("extra", "url"), ("network_allowed", 0)] {
            var bad = valid; bad[key] = value
            do { _ = try CapabilityJob.parse(bad); fatalError("accepted invalid job") } catch {}
        }
        var report = CapabilityReport(revision: "r1", access: .originalItemResolved)
        report.durationUS = CapabilityReport.measured(2.5, scale: 1_000_000, maximum: 86_400_000_000)
        report.width = CapabilityReport.measured(.nan, maximum: 32768)
        report.audioTracks = 0
        precondition(report.payload().count == 10 && report.payload()["duration_us"] as? Int64 == 2_500_000)
        precondition(report.payload()["width"] is NSNull && report.payload()["audio_tracks"] as? Int64 == 0)
        precondition(CapabilityReport.measured(2.5, maximum: 100) == 2)
        precondition(CapabilityReport.measured(Double.infinity, maximum: 100) == nil)
        report.access = .networkRequired
        precondition(report.payload()["duration_us"] is NSNull && report.payload()["audio_tracks"] is NSNull)
        let success = InspectionGate<Int>()
        let value = try await success.wait(seconds: 1) { success.finish(.success(42)); return {} }
        precondition(value == 42)
        let timed = InspectionGate<Int>()
        let cancelled = Flag()
        do { _ = try await timed.wait(seconds: 0.01) { return { cancelled.set() } }; fatalError("timeout not enforced") }
        catch CapabilityError.timedOut { precondition(cancelled.value) }
        let gate = InspectionGate<Int>()
        let stop = Flag()
        let task = Task { try await gate.wait(seconds: 3) { return { stop.set() } } }
        try await Task.sleep(nanoseconds: 50_000_000); task.cancel()
        do { _ = try await task.value; fatalError("cancel not enforced") } catch is CancellationError { precondition(stop.value) }
        print("Capability wire contract, nullable measurements, deadline and cancellation checks passed")
    }
}
private final class Flag: @unchecked Sendable {
    private let lock = NSLock(); private var stored = false
    func set() { lock.lock(); stored = true; lock.unlock() }
    var value: Bool { lock.lock(); defer { lock.unlock() }; return stored }
}
