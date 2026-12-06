import Foundation

@main struct MetadataContractTests {
    static func main() throws {
        let raw: [String: Any] = ["request_id": String(repeating: "a", count: 32), "local_identifier": "local/asset", "revision": "r1", "fields": ["caption", "keywords", "favorite", "creation_date", "original_filename"], "network_allowed": false, "deadline_seconds": 120]
        let job = try MetadataJob.parse(raw)
        precondition(job.fields.count == 5 && job.workBudget(elapsed: 0) == 15 && job.workBudget(elapsed: 108) == 2 && job.workBudget(elapsed: 109) == nil && job.workBudget(elapsed: .nan) == nil)
        for (key, value) in [("fields", [] as [String] as Any), ("fields", ["caption", "caption"]), ("fields", ["location"]), ("network_allowed", true), ("network_allowed", 0), ("deadline_seconds", 121), ("deadline_seconds", true), ("deadline_seconds", 1.5), ("request_id", "../path"), ("extra", "x")] {
            var bad = raw; bad[key] = value
            do { _ = try MetadataJob.parse(bad); fatalError("Accepted invalid job") } catch {}
        }
        let fields: [MetadataField: MetadataObservation] = [.caption: .text("Line one\nLine two", for: .caption), .keywords: .keywords(["fabrication", "workshop"]), .favorite: .flag(false), .creationDate: .date(Date(timeIntervalSince1970: 0)), .originalFilename: .unsupported]
        let payload = try MetadataReport.payload(job: job, before: "r1", after: "r1", observations: fields)
        let values = payload["fields"] as! [String: [String: Any]]
        precondition(values["favorite"]?["value"] as? Bool == false && values["creation_date"]?["value"] as? Int64 == 0)
        precondition(values["original_filename"]?["state"] as? String == "unsupported" && values["original_filename"]?["value"] is NSNull)
        precondition(values["caption"]?["value"] as? String == "Line one\nLine two" && payload.count == 4)
        for (value, expected) in [(MetadataObservation.text(nil, for: .caption), "empty"), (.text("", for: .caption), "empty"), (.text("  ", for: .caption), "unavailable"), (.text(String(repeating: "é", count: 2049), for: .caption), "unavailable"), (.denied, "denied"), (.unsupported, "unsupported")] {
            var copy = fields; copy[.caption] = value
            let result = try MetadataReport.payload(job: job, before: "r1", after: "r1", observations: copy)
            let row = (result["fields"] as! [String: [String: Any]])["caption"]!
            precondition(row["state"] as? String == expected && row["value"] is NSNull)
        }
        for (field, value) in [(MetadataField.originalFilename, MetadataObservation.text("../clip.mov", for: .originalFilename)), (.keywords, .keywords(["x", "x"])), (.creationDate, .date(Date(timeIntervalSince1970: .infinity)))] {
            var copy = fields; copy[field] = value
            let result = try MetadataReport.payload(job: job, before: "r1", after: "r1", observations: copy)
            precondition((result["fields"] as! [String: [String: Any]])[field.rawValue]?["state"] as? String == "unavailable")
        }
        func reject(_ observations: [MetadataField: MetadataObservation], after: String = "r1") {
            do { _ = try MetadataReport.payload(job: job, before: "r1", after: after, observations: observations); fatalError("Accepted invalid report") } catch {}
        }
        reject(fields, after: "r2"); var bad = fields; bad[.hidden] = .flag(false); reject(bad)
        bad = fields; bad.removeValue(forKey: .caption); reject(bad)
        bad = fields; bad[.favorite] = .empty; reject(bad)
        bad = fields; bad[.keywords] = .text("not a list"); reject(bad)
        print("Metadata scope, deadlines, typed values, compatibility states and revision checks passed")
    }
}
