import Foundation
import CoreFoundation

@main struct MetadataInteropTests {
    static func main() throws {
        let fixture = try JSONSerialization.jsonObject(with: Data(contentsOf: URL(fileURLWithPath: CommandLine.arguments[1]))) as! [String: Any]
        let base = fixture["base_plan"] as! [String: Any]
        let golden = Data((fixture["canonical_binding"] as! String).utf8)
        let plan = try MutationPlan.parse(base)
        precondition(plan.binding == golden, "Canonical plan bytes differ")
        let decoded = try MutationPlan.parseCanonical(golden)
        precondition(decoded.binding == golden)
        func reject(_ data: Data) {
            do { _ = try MutationPlan.parseCanonical(data); fatalError("Accepted noncanonical bytes") } catch {}
        }
        let raw = String(decoding: golden, as: UTF8.self)
        for bad in [" " + raw, raw.replacingOccurrences(of: "\"deadline_seconds\":60", with: "\"deadline_seconds\":60.0"), raw.replacingOccurrences(of: "\"confirmed\":true", with: "\"confirmed\":false,\"confirmed\":true")] { reject(Data(bad.utf8)) }
        for row in fixture["normalization"] as! [[String]] {
            precondition(MutationPlan.key(row[0]).utf8.elementsEqual(row[1].utf8), "Normalization mismatch: \(Array(row[0].utf8))")
        }
        for row in fixture["plan_cases"] as! [[Any]] {
            var changed = base; changed[row[1] as! String] = row[2]
            let ok = row[3] as! Bool
            do {
                let p = try MutationPlan.parse(changed)
                precondition(ok, "Accepted invalid plan: \(row[0])")
                _ = try MutationPlan.parseCanonical(p.binding)
            } catch { precondition(!ok, "Rejected valid plan: \(row[0]): \(error)") }
        }
        var reordered = base; var baseline = base["baseline"] as! [String: Any]
        baseline["keywords"] = Array((baseline["keywords"] as! [String]).reversed()); reordered["baseline"] = baseline
        let reversed = try MutationPlan.parse(reordered); precondition(reversed.binding != golden)
        var changed = base; changed["grant_id"] = String(repeating:"d",count:32)
        let rebound = try MutationPlan.parse(changed); precondition(rebound.binding != golden)
        func report(_ field: MetadataField, _ observation: MetadataObservation, before: String = "r", after: String = "r") throws -> [String: Any] {
            let job = try MetadataJob.parse(["request_id":String(repeating:"a",count:32),"local_identifier":"local","revision":before,"fields":[field.rawValue],"network_allowed":false,"deadline_seconds":120])
            let result = try MetadataReport.payload(job:job,before:before,after:after,observations:[field:observation])
            return (result["fields"] as! [String:[String:Any]])[field.rawValue]!
        }
        func observation(_ field: MetadataField, _ value: Any) -> MetadataObservation {
            if field == .keywords { return .keywords(value as! [String]) }
            return .text(value as? String, for:field)
        }
        for row in fixture["observations"] as! [[Any]] {
            let field = MetadataField(rawValue:row[0] as! String)!
            let result = try report(field, observation(field,row[1]))
            precondition(result["state"] as! String == row[2] as! String, "Observation mismatch: \(row)")
            if result["state"] as! String == "observed" {
                if field == .keywords {
                    precondition(MutationSnapshot.sorted(result["value"] as! [String]) == MutationSnapshot.sorted(row[1] as! [String]))
                } else { precondition((result["value"] as! String).utf8.elementsEqual((row[1] as! String).utf8)) }
            } else { precondition(result["value"] is NSNull) }
        }
        for row in fixture["limits"] as! [[Any]] {
            let field = MetadataField(rawValue:row[0] as! String)!
            let text = String(repeating:row[1] as! String,count:row[2] as! Int)
            let value: Any = field == .keywords ? [text] : text
            let result = try report(field,observation(field,value))
            precondition((result["state"] as! String == "observed") == (row[3] as! Bool))
        }
        for row in fixture["revision_cases"] as! [[Any]] {
            do {
                _ = try report(.caption,.empty,before:row[0] as! String,after:row[1] as! String)
                precondition(row[2] as! Bool)
            } catch { precondition(!(row[2] as! Bool)) }
        }
        let flag = try report(.favorite,.flag(false)); precondition(CFGetTypeID(flag["value"] as! NSNumber) == CFBooleanGetTypeID())
        let date = try report(.creationDate,.dateMilliseconds(0)); precondition(CFGetTypeID(date["value"] as! NSNumber) != CFBooleanGetTypeID())
        let a = MutationSnapshot(revision:"r",caption:"é",keywords:["é","e\u{301}"])
        let b = MutationSnapshot(revision:"r",caption:"é",keywords:["e\u{301}","é"])
        precondition(a.matches(b))
        precondition(!a.matches(MutationSnapshot(revision:"r",caption:"e\u{301}",keywords:b.keywords)))
        precondition(!a.matches(MutationSnapshot(revision:"r",caption:"é",keywords:["é"])))
        let empty = MutationSnapshot(revision:"r",caption:nil,keywords:[])
        precondition(!empty.matches(MutationSnapshot(revision:"r",caption:"",keywords:[])))
        print("Shared metadata fixture: normalization, exact values, scope, limits, revisions and canonical binding passed")
    }
}
