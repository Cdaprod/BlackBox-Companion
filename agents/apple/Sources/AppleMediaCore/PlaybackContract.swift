import Foundation
import CoreFoundation

public enum PlaybackError: Error { case invalidJob, unavailable, unsupported, inactive, deadline, failed }

/// Strict, bounded wire parser shared by the native executor and standalone tests.
public struct PlaybackJob: Sendable {
    /// A retained paused preview is idle; waiting or playing media is not.
    public static func localReviewAvailable(hasPlayer: Bool, paused: Bool, rate: Float, compositionActive: Bool) -> Bool {
        !compositionActive && (!hasPlayer || (paused && rate == 0))
    }

    public struct Source: Equatable, Sendable { public let assetID: String; public let revision: String; public let localIdentifier: String }
    public struct Segment: Sendable { public let assetID: String; public let revision: String; public let start: Int64; public let end: Int64; public let offset: Int64; public let duration: Int64 }
    public struct Cue: Sendable { public let start: Int64; public let end: Int64; public let text: String }
    public let sessionID: String, manifestID: String, compositionRevision: String, planID: String
    public let deadlineSeconds: Int64, duration: Int64, width: Int64, height: Int64
    public let preserveAudio: Bool
    public let sources: [Source], segments: [Segment], captions: [Cue]
    /// Non-nil only for an independently admitted render-only timeline.
    public let dialogueSegments: [Segment]?

    private static func object(_ value: Any?, _ keys: String...) throws -> [String: Any] {
        guard let result = value as? [String: Any], Set(result.keys) == Set(keys) else { throw PlaybackError.invalidJob }
        return result
    }
    private static func integer(_ value: Any?, _ range: ClosedRange<Int64>) throws -> Int64 {
        guard let n = value as? NSNumber, CFGetTypeID(n) != CFBooleanGetTypeID(),
              let i = Int64(exactly: n.doubleValue), range.contains(i) else { throw PlaybackError.invalidJob }
        return i
    }
    private static func string(_ value: Any?, max: Int) throws -> String {
        guard let s = value as? String, !s.isEmpty, s.utf8.count <= max,
              !s.unicodeScalars.contains(where: { $0.value < 32 || $0.value == 127 }) else { throw PlaybackError.invalidJob }
        return s
    }
    private static func hex(_ value: Any?, count: Int = 64) throws -> String {
        let s = try string(value, max: count)
        guard s.utf8.count == count, s.utf8.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) }) else { throw PlaybackError.invalidJob }
        return s
    }
    public static func parse(_ raw: [String: Any]) throws -> Self {
        try parseWire(raw,renderOnly:false)
    }
    public static func parseRender(_ raw: [String: Any]) throws -> Self {
        try parseWire(raw,renderOnly:true)
    }
    private static func parseWire(_ raw:[String:Any],renderOnly:Bool) throws -> Self {
        let job = try object(raw, "session_id", "manifest_id", "manifest", "sources", "deadline_seconds")
        let wire = job["manifest"] as? [String:Any]
        let version = try integer(wire?["schema_version"],1...(renderOnly ? 2:1))
        let independent = version==2
        let m = independent
            ? try object(wire,"schema_version","composition_revision","plan_id","duration_us","rate","surface","network_allowed","canvas","audio","segments","dialogue_segments","captions")
            : try object(wire,"schema_version","composition_revision","plan_id","duration_us","rate","surface","network_allowed","canvas","audio","segments","captions")
        _ = try integer(m["rate"], 1_000_000...1_000_000); _ = try hex(m["plan_id"])
        guard m["surface"] as? String == (independent ? "native_apple_render":"native_apple_agent"), let network = m["network_allowed"] as? NSNumber,
              CFGetTypeID(network) == CFBooleanGetTypeID(), !network.boolValue else { throw PlaybackError.invalidJob }
        let duration = try integer(m["duration_us"], 1...120_000_000)
        let canvas = try object(m["canvas"], "width", "height", "fit")
        let w = try integer(canvas["width"], 2...1920), h = try integer(canvas["height"], 2...1920)
        guard min(w,h) <= 1080, canvas["fit"] as? String == "contain",
              let audio = m["audio"] as? String, ["preserve","remove"].contains(audio),
              let sourceRows = job["sources"] as? [[String:Any]], (independent ? 1...12:2...12).contains(sourceRows.count),
              let rows = m["segments"] as? [[String:Any]], (independent ? 1...32:2...12).contains(rows.count),
              let cueRows = m["captions"] as? [[String:Any]], cueRows.count <= 100 else { throw PlaybackError.invalidJob }
        var sources: [Source] = [], ids = Set<String>(), locals = Set<String>()
        for rawSource in sourceRows {
            let s = try object(rawSource, "asset_id", "revision", "local_identifier")
            let source = Source(assetID: try hex(s["asset_id"]), revision: try string(s["revision"], max: 200), localIdentifier: try string(s["local_identifier"], max: 500))
            guard ids.insert(source.assetID).inserted, locals.insert(source.localIdentifier).inserted else { throw PlaybackError.invalidJob }
            sources.append(source)
        }
        var used = Set<String>()
        func parseTrack(_ rows:[[String:Any]]) throws -> [Segment] {
        var segments:[Segment]=[],offset:Int64=0
        for row in rows {
            let s = try object(row, "source", "source_start_us", "source_end_us", "timeline_start_us", "duration_us")
            let source = try object(s["source"], "asset_id", "revision")
            let id = try hex(source["asset_id"]), revision = try string(source["revision"], max: 200)
            let start = try integer(s["source_start_us"], 0...86_400_000_000), end = try integer(s["source_end_us"], 1...86_400_000_000)
            let position = try integer(s["timeline_start_us"], 0...duration), length = try integer(s["duration_us"], 1...duration)
            guard sources.contains(where: { $0.assetID == id && $0.revision == revision }), end > start,
                  end-start == length, position == offset, length <= duration-offset else { throw PlaybackError.invalidJob }
            used.insert(id); offset += length
            segments.append(Segment(assetID: id, revision: revision, start: start, end: end, offset: position, duration: length))
        }
        guard offset == duration else { throw PlaybackError.invalidJob }
        return segments
        }
        let segments=try parseTrack(rows)
        var dialogue:[Segment]?=nil
        if independent {
            guard let audioRows=m["dialogue_segments"] as? [[String:Any]],audioRows.count+rows.count<=32,
                  (audio == "preserve") == !audioRows.isEmpty else {throw PlaybackError.invalidJob}
            dialogue=audioRows.isEmpty ? []:try parseTrack(audioRows)
        }
        guard used == ids else {throw PlaybackError.invalidJob}
        var captions: [Cue] = [], previous: Int64 = 0
        for row in cueRows {
            let c = try object(row, "start_us", "end_us", "text", "provenance")
            let start = try integer(c["start_us"], 0...duration), end = try integer(c["end_us"], 1...duration)
            let text = try string(c["text"], max: 2000)
            guard start >= previous, end > start, start % 1000 == 0, end % 1000 == 0,
                  !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
                  c["provenance"] as? String == "operator_authored" else { throw PlaybackError.invalidJob }
            captions.append(Cue(start: start, end: end, text: text)); previous = end
        }
        return Self(sessionID: try hex(job["session_id"], count: 32), manifestID: try hex(job["manifest_id"]), compositionRevision: try hex(m["composition_revision"]), planID: try hex(m["plan_id"]), deadlineSeconds: try integer(job["deadline_seconds"], 1...180), duration: duration, width: w, height: h, preserveAudio: audio == "preserve", sources: sources, segments: segments, captions: captions, dialogueSegments:dialogue)
    }
    public func caption(at microseconds: Int64) -> String {
        captions.first { $0.start <= microseconds && microseconds < $0.end }?.text ?? ""
    }
    public func preparationBudget(elapsed: Double) -> Double? {
        guard elapsed.isFinite, elapsed >= 0 else { return nil }
        let remaining = min(30, Double(deadlineSeconds) - elapsed - Double(duration)/1_000_000 - 15)
        return remaining >= 2 ? remaining : nil
    }
    public static func contain(sourceWidth: Double, sourceHeight: Double, width: Double, height: Double) -> (scale: Double, x: Double, y: Double)? {
        guard [sourceWidth,sourceHeight,width,height].allSatisfy({ $0.isFinite && $0 > 0 }) else { return nil }
        let scale = min(width/sourceWidth,height/sourceHeight)
        return (scale,(width-sourceWidth*scale)/2,(height-sourceHeight*scale)/2)
    }
}
