import Foundation
import CoreFoundation

// Deliberately disconnected from the agent poller. Approval records are not grants.
public enum MutationContractError: Error { case invalidPlan, unsupported, conflict }
public struct MutationSnapshot: Sendable {
    public let revision: String, caption: String?, keywords: [String]
    public init(revision: String, caption: String?, keywords: [String]) {
        self.revision = revision; self.caption = caption; self.keywords = keywords
    }
    static func exact(_ a: String, _ b: String) -> Bool { a.utf8.elementsEqual(b.utf8) }
    static func sorted(_ values: [String]) -> [[UInt8]] { values.map { Array($0.utf8) }.sorted { $0.lexicographicallyPrecedes($1) } }
    func sameValues(_ other: Self) -> Bool {
        let captions: Bool
        switch (caption, other.caption) {
        case (nil, nil): captions = true
        case (let a?, let b?): captions = Self.exact(a,b)
        default: captions = false
        }
        return captions && Self.sorted(keywords) == Self.sorted(other.keywords)
    }
    func matches(_ other: Self) -> Bool { Self.exact(revision,other.revision) && sameValues(other) }
}

public struct MutationPlan: Sendable {
    public let grantID: String, approvalID: String, localIdentifier: String
    public let baseline: MutationSnapshot, captionAddition: String?, keywordAdditions: [String]
    public let binding: Data, deadlineSeconds: Int
    // Python str.isspace() scalar set; Foundation CharacterSet also treats some
    // format characters as whitespace, and Character splitting can discard marks.
    static func whitespace(_ scalar: Unicode.Scalar) -> Bool {
        switch scalar.value {
        case 9...13, 28...32, 0x85, 0xA0, 0x1680, 0x2000...0x200A, 0x2028, 0x2029, 0x202F, 0x205F, 0x3000: return true
        default: return false
        }
    }
    static func integer(_ number: NSNumber) -> Int? {
        guard CFGetTypeID(number) != CFBooleanGetTypeID(),
              !["f", "d"].contains(String(cString: number.objCType)) else { return nil }
        return Int(exactly: number.doubleValue)
    }
    private static func text(_ s: String, max: Int, multiline: Bool = false) -> Bool {
        s.unicodeScalars.contains { !whitespace($0) } && s.utf8.count <= max &&
        !s.unicodeScalars.contains { ($0.value < 32 && !(multiline && [9,10,13].contains($0.value))) || $0.value == 127 }
    }
    private static func hex(_ v: Any?, _ length: Int) -> Bool {
        guard let s = v as? String else { return false }
        return s.utf8.count == length && s.utf8.allSatisfy { (48...57).contains($0) || (97...102).contains($0) }
    }
    static func key(_ s: String) -> String {
        let folded = s.precomposedStringWithCompatibilityMapping.folding(options: .caseInsensitive, locale: Locale(identifier: "en_US_POSIX"))
        return folded.unicodeScalars.split(whereSeparator: whitespace).map { String(String.UnicodeScalarView($0)) }.joined(separator: " ")
    }
    public static func parse(_ raw: [String:Any]) throws -> Self {
        let pins = ["intent_id","comparison_id","proposal_id","evidence_snapshot_id","native_observation_id","native_metadata_fingerprint","asset_id"]
        let keys = pins + ["grant_id","approval_record_id","local_identifier","source_revision","baseline","additions","deadline_seconds","network_allowed","confirmed"]
        guard Set(raw.keys) == Set(keys), pins.allSatisfy({ hex(raw[$0],64) }), hex(raw["grant_id"],32), hex(raw["approval_record_id"],32),
              let local = raw["local_identifier"] as? String, text(local,max:2000), local.unicodeScalars.count <= 500,
              let rev = raw["source_revision"] as? String, text(rev,max:800), rev.unicodeScalars.count <= 200,
              let n = raw["network_allowed"] as? NSNumber, CFGetTypeID(n) == CFBooleanGetTypeID(), !n.boolValue,
              let c = raw["confirmed"] as? NSNumber, CFGetTypeID(c) == CFBooleanGetTypeID(), c.boolValue,
              let d = raw["deadline_seconds"] as? NSNumber, let seconds = integer(d), (1...60).contains(seconds),
              let b = raw["baseline"] as? [String:Any], Set(b.keys) == Set(["caption","keywords"]),
              let a = raw["additions"] as? [String:Any], Set(a.keys) == Set(["caption","keywords"]),
              let existing = b["keywords"] as? [String], existing.count <= 64, Set(MutationSnapshot.sorted(existing)).count == existing.count,
              existing.allSatisfy({text($0,max:128)}),
              let added = a["keywords"] as? [String], added.count <= 12, existing.count+added.count <= 64,
              added.allSatisfy({text($0,max:128)}) else { throw MutationContractError.invalidPlan }
        func caption(_ v: Any?) throws -> String? {
            if v is NSNull { return nil }
            guard let s = v as? String, text(s,max:4096,multiline:true) else { throw MutationContractError.invalidPlan }
            return s
        }
        let before = try caption(b["caption"]), addition = try caption(a["caption"])
        guard (addition != nil || !added.isEmpty), addition == nil || before == nil else { throw MutationContractError.invalidPlan }
        var seen = Set(existing.map { Data(key($0).utf8) })
        for value in added { let k = Data(key(value).utf8); guard !k.isEmpty, seen.insert(k).inserted else { throw MutationContractError.invalidPlan } }
        let binding = Data(try canonical(raw).utf8)
        guard binding.count <= 32768 else { throw MutationContractError.invalidPlan }
        return Self(grantID:raw["grant_id"] as! String, approvalID:raw["approval_record_id"] as! String, localIdentifier:local,
                    baseline:MutationSnapshot(revision:rev,caption:before,keywords:existing),captionAddition:addition,keywordAdditions:added,binding:binding,deadlineSeconds:seconds)
    }
    // v1 plan binding: restricted canonical JSON, ASCII keys, integer/boolean/null
    // scalars, ASCII escaped strings (UTF-16 surrogate pairs), ordered arrays.
    // Not a general-purpose replacement for existing Python evidence digests.
    private static func quote(_ s: String) -> String {
        var out = "\""
        for unit in s.utf16 {
            switch unit {
            case 34: out += "\\\""
            case 92: out += "\\\\"
            case 8: out += "\\b"
            case 9: out += "\\t"
            case 10: out += "\\n"
            case 12: out += "\\f"
            case 13: out += "\\r"
            case 32...126: out.unicodeScalars.append(Unicode.Scalar(unit)!)
            default: out += String(format: "\\u%04x", Int(unit))
            }
        }
        return out + "\""
    }
    private static func canonical(_ value: Any) throws -> String {
        if value is NSNull { return "null" }
        if let string = value as? String { return quote(string) }
        if let number = value as? NSNumber {
            if CFGetTypeID(number) == CFBooleanGetTypeID() { return number.boolValue ? "true" : "false" }
            guard let n = integer(number), (1...60).contains(n) else { throw MutationContractError.invalidPlan }
            return String(n)
        }
        if let array = value as? [Any] { return "[" + (try array.map(canonical)).joined(separator: ",") + "]" }
        if let object = value as? [String: Any] {
            guard object.keys.allSatisfy({ $0.utf8.allSatisfy { $0 < 128 } }) else { throw MutationContractError.invalidPlan }
            return "{" + (try object.keys.sorted().map { quote($0) + ":" + (try canonical(object[$0]!)) }).joined(separator: ",") + "}"
        }
        throw MutationContractError.invalidPlan
    }
    // Future transport must supply these exact bytes, not a lossy decoded map.
    // Re-encoding equality also rejects duplicate keys and noncanonical numbers.
    public static func parseCanonical(_ bytes: Data) throws -> Self {
        guard bytes.count <= 32768, let raw = try JSONSerialization.jsonObject(with: bytes) as? [String: Any] else { throw MutationContractError.invalidPlan }
        let plan = try parse(raw)
        guard plan.binding == bytes else { throw MutationContractError.invalidPlan }
        return plan
    }
    public func verifies(_ actual: MutationSnapshot) -> Bool {
        // Metadata edits can legitimately alter modificationDate/source revision.
        Self.text(actual.revision,max:800) && actual.revision.unicodeScalars.count <= 200 && actual.sameValues(MutationSnapshot(revision:actual.revision,caption:captionAddition ?? baseline.caption,keywords:baseline.keywords+keywordAdditions))
    }
}

public protocol MetadataMutationProvider {
    // One already authorized asset, no resource bytes; nil caption means confirmed empty.
    func read(localIdentifier: String) throws -> MutationSnapshot
    // Must independently recheck authorization and baseline immediately before requesting changes.
    // A thrown error after entering this method is treated as an uncertain outcome.
    func apply(_ plan: MutationPlan, stillAllowed: @escaping () -> Bool) throws
}

public enum MutationOutcome: String, Equatable { case denied, busy, replay, cancelledBeforeSubmission, conflictBeforeSubmission, unavailableBeforeSubmission, verified, submittedUnverified }
public struct MutationReceipt {
    public let outcome: MutationOutcome
    public let revisionAfter: String?
    public let submissionAttempted: Bool
}

/// Synchronous, single-attempt contract for a future exclusive native worker. No issuer,
/// transport, production caller or durable grant consumption is implemented here.
public final class MetadataMutationExecutor {
    private let lock = NSLock()
    private var busy = false, spent = Set<String>()
    public init() {}
    public func execute(_ plan: MutationPlan, provider: MetadataMutationProvider,
                        executionEnabled: Bool = false, exclusiveWorker: Bool = false,
                        authorized: @escaping (Data) -> Bool = { _ in false },
                        cancelled: @escaping () -> Bool = { false },
                        now: @escaping () -> Double = { ProcessInfo.processInfo.systemUptime }) -> MutationReceipt {
        func receipt(_ outcome: MutationOutcome, _ attempted: Bool = false, _ after: String? = nil) -> MutationReceipt {
            MutationReceipt(outcome:outcome,revisionAfter:after,submissionAttempted:attempted)
        }
        guard executionEnabled, exclusiveWorker else { return receipt(.denied) }
        lock.lock()
        if busy { lock.unlock(); return receipt(.busy) }
        if spent.contains(plan.grantID) || spent.count >= 256 { lock.unlock(); return receipt(.replay) }
        busy = true; lock.unlock()
        defer { lock.lock(); busy = false; lock.unlock() }
        let started = now(), deadline = started+min(15,Double(plan.deadlineSeconds)-5)
        func inTime() -> Bool { let t = now(); return started.isFinite && t.isFinite && t >= started && t < deadline }
        func allowed() -> Bool { !cancelled() && inTime() && authorized(plan.binding) && !cancelled() && inTime() }
        guard !cancelled(), inTime() else { return receipt(.cancelledBeforeSubmission) }
        guard allowed() else { return receipt(.denied) }
        do {
            guard try provider.read(localIdentifier:plan.localIdentifier).matches(plan.baseline) else { return receipt(.conflictBeforeSubmission) }
            guard allowed() else { return receipt(.cancelledBeforeSubmission) }
            // Spend before handing off. No retry even if provider rejects or completion is lost.
            lock.lock(); spent.insert(plan.grantID); lock.unlock()
            try provider.apply(plan,stillAllowed:allowed)
        } catch {
            lock.lock(); let attempted = spent.contains(plan.grantID); lock.unlock()
            return receipt(attempted ? .submittedUnverified : .unavailableBeforeSubmission,attempted)
        }
        // Once submission begins cancellation cannot promise rollback. Read once if
        // budget remains, even if cancellation arrived during provider completion.
        guard inTime() else { return receipt(.submittedUnverified,true) }
        do {
            let after = try provider.read(localIdentifier:plan.localIdentifier)
            guard inTime(), plan.verifies(after) else { return receipt(.submittedUnverified,true) }
            return receipt(.verified,true,after.revision)
        } catch { return receipt(.submittedUnverified,true) }
    }
}
