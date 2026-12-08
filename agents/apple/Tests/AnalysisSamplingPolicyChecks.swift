// Run with AnalysisSamplingPolicy.swift as a concatenated Swift script.
// No PhotoKit, network, or production media access.
import Foundation

func samplingFixture(_ json: String) throws -> AnalysisSamplingPolicy {
    let raw = try JSONSerialization.jsonObject(with: Data(json.utf8)) as! [String: Any]
    return try AnalysisSamplingPolicy.parse(raw)
}
let base = #""max_edge":768,"max_frames":3,"fractions":[0.14,0.5,0.84]"#
let local = try samplingFixture("{" + base + "}")
precondition(!local.networkAllowed && local.maxEdge == 768 && local.fractions == [0.14,0.5,0.84])
let explicitLocal = try samplingFixture("{" + base + #","network_access":false}"#)
precondition(!explicitLocal.networkAllowed)
let explicitNetwork = try samplingFixture("{" + base + #","network_access":true}"#)
precondition(explicitNetwork.networkAllowed)
for raw in [
    "{" + base + #","network_access":1}"#,
    "{" + base + #","network_access":"true"}"#,
    #"{"max_edge":769,"max_frames":3,"fractions":[0.14,0.5,0.84]}"#,
    #"{"max_edge":768,"max_frames":3,"fractions":[0.5,0.14,0.84]}"#,
    #"{"max_edge":768,"max_frames":3,"fractions":[0.14,0.5,1.84]}"#,
    #"{"max_edge":true,"max_frames":3,"fractions":[0.14,0.5,0.84]}"#,
    #"{"max_edge":768,"max_frames":3,"fractions":[false,0.5,0.84]}"#
] {
    do { _ = try samplingFixture(raw); fatalError("Invalid sampling accepted") }
    catch AnalysisSamplingPolicy.Invalid.sampling { }
}
print("10 sampling policy checks passed")
