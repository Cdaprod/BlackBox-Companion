import Foundation
import CoreFoundation

public enum MetadataError: Error { case invalidJob, invalidReport, inactive, deadline, sourceChanged }
public enum MetadataField: String, CaseIterable, Hashable, Sendable {
    case originalFilename = "original_filename", creationDate = "creation_date", modificationDate = "modification_date"
    case favorite, hidden, caption, keywords
}
public struct MetadataJob: Sendable {
    public let requestID: String, localIdentifier: String, revision: String
    public let fields: [MetadataField], deadlineSeconds: Int

    public static func parse(_ raw: [String: Any]) throws -> Self {
        guard Set(raw.keys) == Set(["request_id", "local_identifier", "revision", "fields", "network_allowed", "deadline_seconds"]),
              let id = raw["request_id"] as? String, id.utf8.count == 32,
              id.utf8.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) }),
              let local = raw["local_identifier"] as? String, validText(local, maxBytes: 2000), local.unicodeScalars.count <= 500,
              let revision = raw["revision"] as? String, validText(revision, maxBytes: 800), revision.unicodeScalars.count <= 200,
              let network = raw["network_allowed"] as? NSNumber, CFGetTypeID(network) == CFBooleanGetTypeID(), !network.boolValue,
              let lease = raw["deadline_seconds"] as? NSNumber,
              let seconds = integer(lease), (1...120).contains(seconds),
              let names = raw["fields"] as? [String], (1...MetadataField.allCases.count).contains(names.count), Set(names).count == names.count
        else { throw MetadataError.invalidJob }
        let fields = names.compactMap(MetadataField.init(rawValue:))
        guard fields.count == names.count else { throw MetadataError.invalidJob }
        return Self(requestID: id, localIdentifier: local, revision: revision, fields: fields, deadlineSeconds: seconds)
    }
    public func workBudget(elapsed: Double) -> Double? {
        guard elapsed.isFinite, elapsed >= 0 else { return nil }
        let remaining = min(15, Double(deadlineSeconds) - elapsed - 10)
        return remaining >= 2 ? remaining : nil
    }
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
    fileprivate static func validText(_ value: String, maxBytes: Int, multiline: Bool = false) -> Bool {
        value.unicodeScalars.contains { !whitespace($0) } && value.utf8.count <= maxBytes &&
        !value.unicodeScalars.contains { ($0.value < 32 && !(multiline && [9,10,13].contains($0.value))) || $0.value == 127 }
    }
}

public enum MetadataObservation: Sendable {
    case empty, unsupported, denied, unavailable
    case text(String), dateMilliseconds(Int64), flag(Bool), words([String])

    public static func text(_ value: String?, for field: MetadataField) -> Self {
        guard field == .caption || field == .originalFilename else { return .unavailable }
        guard let value, !value.isEmpty else { return .empty }
        guard MetadataJob.validText(value, maxBytes: field == .caption ? 4096 : 512, multiline: field == .caption) else { return .unavailable }
        if field == .originalFilename && (value.contains("/") || value.contains("\\") || value == "." || value == "..") { return .unavailable }
        return .text(value)
    }
    public static func date(_ value: Date?) -> Self {
        guard let value else { return .empty }
        let ms = (value.timeIntervalSince1970 * 1000).rounded(.toNearestOrEven)
        guard let result = Int64(exactly: ms), (-62135596800000...253402300799999).contains(result) else { return .unavailable }
        return .dateMilliseconds(result)
    }
    public static func keywords(_ values: [String]) -> Self {
        if values.isEmpty { return .empty }
        guard values.count <= 64, Set(values.map { Data($0.utf8) }).count == values.count,
              values.allSatisfy({ MetadataJob.validText($0, maxBytes: 128) }) else { return .unavailable }
        return .words(values)
    }
    fileprivate func wire(for field: MetadataField) throws -> [String: Any] {
        func absent(_ state: String) -> [String: Any] { ["state": state, "value": NSNull()] }
        switch self {
        case .unsupported: return absent("unsupported")
        case .denied: return absent("denied")
        case .unavailable: return absent("unavailable")
        case .empty:
            guard field != .favorite && field != .hidden else { throw MetadataError.invalidReport }
            return absent("empty")
        case .flag(let value):
            guard field == .favorite || field == .hidden else { throw MetadataError.invalidReport }
            return ["state": "observed", "value": value]
        case .dateMilliseconds(let value):
            guard (field == .creationDate || field == .modificationDate), (-62135596800000...253402300799999).contains(value) else { throw MetadataError.invalidReport }
            return ["state": "observed", "value": value]
        case .text(let value):
            guard case .text = Self.text(value, for: field) else { throw MetadataError.invalidReport }
            return ["state": "observed", "value": value]
        case .words(let values):
            guard field == .keywords, case .words = Self.keywords(values) else { throw MetadataError.invalidReport }
            return ["state": "observed", "value": values.sorted { $0.utf8.lexicographicallyPrecedes($1.utf8) }]
        }
    }
}

public enum MetadataReport {
    public static func payload(job: MetadataJob, before: String, after: String, observations: [MetadataField: MetadataObservation]) throws -> [String: Any] {
        guard before.utf8.elementsEqual(job.revision.utf8), after.utf8.elementsEqual(job.revision.utf8), Set(observations.keys) == Set(job.fields) else { throw MetadataError.invalidReport }
        var fields: [String: Any] = [:]
        for (key, value) in observations { fields[key.rawValue] = try value.wire(for: key) }
        let payload: [String: Any] = ["revision_before": before, "revision_after": after, "network_allowed": false, "fields": fields]
        guard try JSONSerialization.data(withJSONObject: payload).count <= 32768 else { throw MetadataError.invalidReport }
        return payload
    }
}
